"""Calendar requests and backup children at their external boundaries."""
from __future__ import annotations

import subprocess
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import httpx
import pytest
from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.backup import restic_repo, universal
from kazma_skills.native.calendar import router, tools
from kazma_skills.native.calendar.backends import base
from kazma_skills.native.calendar.backends.google_calendar import GoogleCalendarBackend
from kazma_skills.native.calendar.backends.outlook_calendar import OutlookCalendarBackend


@pytest.fixture(params=[GoogleCalendarBackend, OutlookCalendarBackend])
def requests(request, monkeypatch):
    seen = []
    backend = request.param("fake")
    keys = ("timeMin", "timeMax") if request.param is GoogleCalendarBackend else ("startDateTime", "endDateTime")

    def answer(req):
        seen.append(tuple(req.url.params.get(key) for key in keys))
        return httpx.Response(200, json={"items": [], "value": [], "id": "fake"})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(router, "get_backend", lambda *args: backend)
    monkeypatch.setattr(base, "operator_zone", lambda: tools.operator_zone())
    monkeypatch.setattr(tools, "operator_zone", lambda: ZoneInfo("Europe/London"))
    return seen


@pytest.mark.parametrize("zone,lo,hi,start,end", [
    ("Asia/Kuwait", "2027-01-05T09:00", "2027-01-05T10:00", "2027-01-05T06:00:00Z", "2027-01-05T07:00:00Z"),
    ("Europe/London", "2027-03-28T00:30", "2027-03-28T02:30", "2027-03-28T00:30:00Z", "2027-03-28T01:30:00Z"),
    ("Europe/London", "2027-10-31T00:30", "2027-10-31T02:30", "2027-10-30T23:30:00Z", "2027-10-31T02:30:00Z"),
    ("Europe/London", "2027-03-28", "2027-03-28", "2027-03-28T00:00:00Z", "2027-03-28T23:00:00Z"),
    ("Asia/Kuwait", "2027-01-05", "2027-01-05", "2027-01-04T21:00:00Z", "2027-01-05T21:00:00Z"),
    ("Asia/Kuwait", "2027-01-05", "", "2027-01-04T21:00:00Z", "2027-01-11T21:00:00Z"),
    ("Asia/Kuwait", "2099-01-05T09:00", "", "2099-01-05T06:00:00Z", "2099-01-12T06:00:00Z"),
    ("Asia/Kuwait", "2099-01-05T09:00Z", "", "2099-01-05T09:00:00Z", "2099-01-12T09:00:00Z"),
    # An end Kazma works out may fall in an hour the clocks skip.
    ("Europe/London", "2027-03-21T01:30", "", "2027-03-21T01:30:00Z", "2027-03-28T01:30:00Z"),
    ("Africa/Cairo", "2027-04-23T00:00:00", "", "2027-04-22T22:00:00Z", "2027-04-29T22:00:00Z"),
    # Cairo's clocks skip midnight: the day begins at 01:00, one hour shorter.
    ("Africa/Cairo", "2027-04-30", "2027-04-30", "2027-04-29T22:00:00Z", "2027-04-30T21:00:00Z"),
    ("Asia/Kuwait", "2027-01-05T09:00:00+05:00", "2027-01-05T15:00", "2027-01-05T04:00:00Z", "2027-01-05T12:00:00Z"),
])
async def test_list_bounds(requests, monkeypatch, zone, lo, hi, start, end):
    monkeypatch.setattr(tools, "operator_zone", lambda: ZoneInfo(zone))
    await tools.list_events(lo, hi)
    assert requests == [(start, end)]


async def test_free_slots_local_even_near_midnight(requests, monkeypatch):
    monkeypatch.setattr(tools, "operator_zone", lambda: ZoneInfo("Asia/Kuwait"))
    await tools.find_free_slots("2027-01-05T23:30")
    assert requests == [("2027-01-05T09:00:00+03:00", "2027-01-05T17:00:00+03:00")]


@pytest.mark.parametrize("value,operation", [
    ("invalid", "list"), *((value, operation) for value in ("invalid", "2027-03-28T01:30")
                           for operation in ("slots", "create", "update"))])
async def test_refuse_before_http(requests, value, operation):
    end = "2027-03-28T02:30"
    with pytest.raises(RefusedBeforeEffect, match="2027-01-05T15:00"):
        if operation == "list":
            await tools.list_events("2027-03-28T00:30", value)
        elif operation == "slots":
            await tools.find_free_slots(value)
        elif operation == "create":
            await tools.create_event("test", value, end)
        else:
            await tools.update_event("fake", {"start": value})
    assert not requests


async def test_a_skipped_hour_is_named(requests):
    with pytest.raises(RefusedBeforeEffect, match="clocks skip that hour"):
        await tools.create_event("test", "2027-03-28T01:30", "2027-03-28T02:30")
    await tools.create_event("a moment", "2027-03-28T02:30", "2027-03-28T02:30")
    assert len(requests) == 1


SIGN_IN = {
    "s3:https://x": {"AWS_SECRET_ACCESS_KEY"}, "b2:x": {"B2_ACCOUNT_KEY"}, "azure:x:/": {"AZURE_ACCOUNT_KEY", "AZURE_FORCE_CLI_CREDENTIAL"},
    "gs:x:/": {"GOOGLE_APPLICATION_CREDENTIALS"}, "swift:x:/": {"OS_PASSWORD", "ST_KEY"},
    "rest:https://x": {"RESTIC_REST_PASSWORD"}, "sftp:x:/r": set(), "local": set(),
}


@pytest.mark.parametrize("repo", [*SIGN_IN, "rclone:x:y"])
def test_each_remote_keeps_its_own_sign_in(monkeypatch, repo):
    """The cleaning takes out every name that ends like a secret; a copy that
    worked with its keys in the environment must go on working."""
    from kazma_core.backup.rclone_policy import remote_env

    others = {"AZURE_OPENAI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "KAZMA_VAULT_KEY"}
    every = set().union(*SIGN_IN.values())
    for name in others | every:
        monkeypatch.setenv(name, "fake")
    monkeypatch.setenv("HTTPS_PROXY", "http://me:hidden@proxy.example:3128")
    env = remote_env(repo)
    kept = SIGN_IN.get(repo, every - {"RESTIC_REST_PASSWORD"})
    assert kept == (others | every) & set(env)
    assert env["HTTPS_PROXY"].endswith("proxy.example:3128") and "hidden" in env["HTTPS_PROXY"]


@pytest.fixture
def children(monkeypatch):
    seen = {}
    for key in ("EXAMPLE_API_KEY", "KAZMA_VAULT_KEY", "RCLONE_CONFIG", "RCLONE_CONFIG_PASS", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "fake")

    def run(cmd, **kwargs):
        seen[cmd[1]] = kwargs.get("env")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(restic_repo, "_write_probe_cache", {})
    return seen


def check_env(env):
    assert env is not None
    leaked = {"EXAMPLE_API_KEY", "KAZMA_VAULT_KEY"}.intersection(env)
    assert not leaked
    assert env["RCLONE_CONFIG"] == env["RCLONE_CONFIG_PASS"] == "fake"


def test_write_probe(children):
    assert restic_repo.remote_writable("rclone:demo:path", force=True)[0]
    assert set(children) == {"rcat", "deletefile"}
    for env in children.values():
        check_env(env)


def test_restic_remote(children, monkeypatch):
    from kazma_core.backup import encrypted_cloud

    monkeypatch.setattr(encrypted_cloud, "restic_env", lambda repo: None)
    env = restic_repo.child_env("rclone:demo:path", "demo")
    check_env(env)
    assert env["RESTIC_PASSWORD"] == "demo"
    assert restic_repo.child_env("s3:demo", "demo")["AWS_SECRET_ACCESS_KEY"] == "fake"
    assert "AWS_SECRET_ACCESS_KEY" not in restic_repo.child_env("local", "demo")


def test_copy_and_retention(children, monkeypatch, tmp_path):
    import asyncio

    monkeypatch.setattr(universal, "_rclone_exe", lambda: "rclone")
    cfg = {"enabled": True, "provider": "", "rclone_remote": "demo:path", "keep": 1}
    monkeypatch.setattr(universal, "_offsite_config", lambda: cfg)
    dest = tmp_path / "1790000000"
    dest.mkdir()
    (dest / "manifest.json").write_text("{}", encoding="utf-8")
    universal._offsite_sync(dest)
    asyncio.run(universal._rclone_delete_copy("demo:path", "1780000000/"))
    assert set(children) == {"copy", "lsf", "purge"}
    for env in children.values():
        check_env(env)


def test_connection_button(children, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_core import host_programs
    from kazma_ui.settings import create_settings_router

    monkeypatch.setattr(host_programs, "find", lambda name: "rclone")
    app = FastAPI()
    app.include_router(create_settings_router(MagicMock(), MagicMock(), MagicMock()))
    with TestClient(app) as client:
        client.post("/api/settings/backup/offsite/test", json={"rclone_remote": "demo:path"})
    check_env(children["lsd"])
