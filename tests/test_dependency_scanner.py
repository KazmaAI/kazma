"""The dependency scan asks OSV about what is installed, and never reports
an unasked package as clean.

Live 2026-10-02: the security report said "202 vulnerable dependencies"
because the old scanner asked OSV about each requirement's lowest allowed
version (an unpinned name as ``0``), and a network failure returned "none".
OSV is faked here with ``httpx.MockTransport``; nothing leaves the machine.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from kazma_core.agent_skills import discovery
from kazma_core.config_availability import ConfigStoreUnavailableError
from kazma_core.security import advisory_watch as aw, dependency_scanner as ds


class FakeOSV:
    """api.osv.dev's querybatch and vulns endpoints, from a table."""

    def __init__(self, affected: dict[tuple[str, str], list[str]], records: dict[str, dict[str, Any]],
                 *, page_size: int = 0, fail: str = "", detail_fails: frozenset[str] = frozenset()) -> None:
        self.affected = affected
        self.records = records
        self.page_size = page_size
        self.fail = fail
        self.detail_fails = detail_fails
        self.queries: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.fail == "connect":
            raise httpx.ConnectError("no route to api.osv.dev", request=request)
        if self.fail == "500":
            return httpx.Response(500, text="upstream error")
        if request.url.path == "/v1/querybatch":
            results = []
            for query in json.loads(request.content)["queries"]:
                self.queries.append(query)
                key = (query["package"]["name"], query["version"])
                ids = self.affected.get(key, [])
                start = int(query.get("page_token") or 0)
                if self.page_size:
                    page = ids[start:start + self.page_size]
                    result: dict[str, Any] = {"vulns": [{"id": i} for i in page]}
                    if start + self.page_size < len(ids):
                        result["next_page_token"] = str(start + self.page_size)
                else:
                    result = {"vulns": [{"id": i} for i in ids]} if ids else {}
                results.append(result)
            return httpx.Response(200, json={"results": results})
        vuln_id = request.url.path.rsplit("/", 1)[-1]
        if vuln_id in self.detail_fails or vuln_id not in self.records:
            return httpx.Response(404, json={"message": "not found"})
        return httpx.Response(200, json=self.records[vuln_id])

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def _advisory(vuln_id: str, package: str, fixed: str | None, *, aliases: tuple[str, ...] = ()) -> dict[str, Any]:
    events: list[dict[str, str]] = [{"introduced": "0"}]
    if fixed:
        events.append({"fixed": fixed})
    return {
        "id": vuln_id,
        "summary": f"{package}: something bad",
        "aliases": list(aliases),
        "affected": [{"package": {"name": package, "ecosystem": "PyPI"},
                      "ranges": [{"type": "ECOSYSTEM", "events": events}]}],
    }


def _audit(osv: FakeOSV, packages: list[tuple[str, str]]) -> ds.DependencyReport:
    async def run() -> ds.DependencyReport:
        async with osv.client() as client:
            return await ds._audit_packages(packages, client=client)

    return asyncio.run(run())


# ── what is asked ────────────────────────────────────────────────────────


def test_the_installed_version_is_asked_not_a_requirement_minimum() -> None:
    osv = FakeOSV({("pyjwt", "2.13.0"): ["GHSA-aaaa"]}, {"GHSA-aaaa": _advisory("GHSA-aaaa", "pyjwt", "2.14.0")})
    report = _audit(osv, [("PyJWT", "2.13.0")])
    assert osv.queries == [{"package": {"name": "pyjwt", "ecosystem": "PyPI"}, "version": "2.13.0"}]
    assert [(v.package, v.version, v.vuln_id, v.fixed_version) for v in report.vulnerabilities] == [
        ("pyjwt", "2.13.0", "GHSA-aaaa", "2.14.0"),
    ]
    assert report.total == 1


def test_installed_packages_are_the_environment_s_distributions(monkeypatch: pytest.MonkeyPatch) -> None:
    class Dist:
        def __init__(self, name: str, version: str) -> None:
            self.metadata = {"Name": name}
            self.version = version

    dists = [Dist("PyJWT", "2.13.0"), Dist("torch", "2.5.1+cpu"), Dist("pyjwt", "1.0.0"), Dist("zope.interface", "7.0")]
    monkeypatch.setattr(ds.importlib.metadata, "distributions", lambda: iter(dists))
    # First on sys.path wins, as for import; a local label is dropped; names are PEP 503.
    assert ds._installed_packages() == [("pyjwt", "2.13.0"), ("torch", "2.5.1"), ("zope-interface", "7.0")]


def test_one_advisory_under_two_ids_counts_once() -> None:
    """OSV lists most PyPI advisories twice (a GHSA and a PYSEC id naming
    each other): counted per id, the live install showed 111 for 56."""
    records = {
        "GHSA-bbbb": _advisory("GHSA-bbbb", "urllib3", "2.8.0", aliases=("PYSEC-2026-1",)),
        "PYSEC-2026-1": _advisory("PYSEC-2026-1", "urllib3", "2.8.0", aliases=("GHSA-bbbb",)),
        "GHSA-cccc": _advisory("GHSA-cccc", "urllib3", "2.9.1"),
    }
    osv = FakeOSV({("urllib3", "2.7.0"): ["PYSEC-2026-1", "GHSA-bbbb", "GHSA-cccc"]}, records)
    report = _audit(osv, [("urllib3", "2.7.0")])
    assert sorted((v.vuln_id, v.aliases) for v in report.vulnerabilities) == [
        ("GHSA-bbbb", ("PYSEC-2026-1",)), ("GHSA-cccc", ()),
    ]
    # The upgrade that fixes every fixed advisory is the HIGHEST fix (by
    # release order, not string order: 2.10 is after 2.9).
    records["GHSA-cccc"] = _advisory("GHSA-cccc", "urllib3", "2.10.0")
    report = _audit(FakeOSV({("urllib3", "2.7.0"): ["GHSA-bbbb", "GHSA-cccc"]}, records), [("urllib3", "2.7.0")])
    assert report.upgrades() == {"urllib3 2.7.0": ("2.10.0", 0)}


def test_every_page_of_advisories_is_read() -> None:
    ids = [f"GHSA-{i:04d}" for i in range(5)]
    osv = FakeOSV({("aiohttp", "3.14.1"): ids}, {i: _advisory(i, "aiohttp", "3.14.3") for i in ids}, page_size=2)
    report = _audit(osv, [("aiohttp", "3.14.1")])
    assert sorted(v.vuln_id for v in report.vulnerabilities) == ids
    assert [q.get("page_token") for q in osv.queries] == [None, "2", "4"]


def test_an_advisory_whose_details_cannot_be_read_still_counts() -> None:
    osv = FakeOSV({("pypdf", "6.15.0"): ["GHSA-dddd"]}, {}, detail_fails=frozenset({"GHSA-dddd"}))
    report = _audit(osv, [("pypdf", "6.15.0")])
    assert [(v.vuln_id, v.fixed_version) for v in report.vulnerabilities] == [("GHSA-dddd", None)]
    assert report.upgrades() == {"pypdf 6.15.0": (None, 1)}


# ── a scan that did not run is never clean ──────────────────────────────


@pytest.mark.parametrize("failure", ["connect", "500"])
def test_osv_unreachable_raises(failure: str) -> None:
    with pytest.raises(ds.DependencyQueryError):
        _audit(FakeOSV({}, {}, fail=failure), [("httpx", "0.28.1")])


def test_the_report_says_it_could_not_check(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_core.security.hardening import SecurityHardeningRunner

    monkeypatch.setattr("kazma_core.install_requirements.unmet_requirements", lambda root=None: [])
    async def down() -> ds.DependencyReport:
        raise ds.DependencyQueryError("OSV could not be asked: no route")

    monkeypatch.setattr(ds, "audit_installed", lambda **_: down())
    check = asyncio.run(SecurityHardeningRunner(Path.cwd()).run_check("check_dependency_vulnerabilities"))
    assert check.passed is False and check.ran is False
    assert "could not be checked" in check.message
    assert "OSV was asked about the installed versions." not in check.message

    # Negative control: the old scanner returned [] on any network error,
    # and the same check then passed over a scan that never ran.
    async def silently_clean() -> ds.DependencyReport:
        return ds.DependencyReport(total=258)

    monkeypatch.setattr(ds, "audit_installed", lambda **_: silently_clean())
    check = asyncio.run(SecurityHardeningRunner(Path.cwd()).run_check("check_dependency_vulnerabilities"))
    assert check.passed is True and check.ran is True
    assert "OSV was asked about the installed versions." in check.message


def test_the_report_names_the_upgrades(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_core.security.hardening import SecurityHardeningRunner

    monkeypatch.setattr("kazma_core.install_requirements.unmet_requirements", lambda root=None: [])
    monkeypatch.setattr("kazma_core.security.advisory_watch._brought_by", lambda p: (True, ()))
    async def found() -> ds.DependencyReport:
        return ds.DependencyReport(total=3, vulnerabilities=[
            ds.Vulnerability("pyjwt", "2.13.0", "GHSA-1", fixed_version="2.14.0"),
            ds.Vulnerability("pyjwt", "2.13.0", "GHSA-2", fixed_version="2.15.0"),
            ds.Vulnerability("chromadb", "1.5.9", "GHSA-3"),
        ])

    monkeypatch.setattr(ds, "audit_installed", lambda **_: found())
    check = asyncio.run(SecurityHardeningRunner(Path.cwd()).run_check("check_dependency_vulnerabilities"))
    assert check.passed is False and check.severity == "critical"
    assert check.message == (
        "2 of 3 installed packages have 3 known advisories OSV was asked about the installed versions."
    )
    assert check.recommendation.count("pyjwt 2.13.0 (fixed in 2.15.0)") == 1 and "install the next" in check.recommendation
    assert "chromadb 1.5.9" in check.recommendation and "No fixed version released yet" in check.recommendation


# ── installed skills ────────────────────────────────────────────────────


def _skill(root: Path, name: str, manifest: str, requirements: str | None = None) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "manifest.yaml").write_text(manifest, encoding="utf-8")
    if requirements is not None:
        (folder / "requirements.txt").write_text(requirements, encoding="utf-8")
    return folder


def test_installed_skill_folders_are_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub, native, agents = (tmp_path / name for name in ("hub", "native", "agents"))
    monkeypatch.setattr(ds, "_default_skills_dir", lambda: hub)
    monkeypatch.setattr("kazma_skills.native_loader.NativeSkillLoader", Mock(return_value=Mock(native_dir=native)))
    monkeypatch.setattr(discovery, "skill_base_dirs", lambda **kw: [("user", agents), ("project", hub)])
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: {"agent_skills.enabled.paused": False})
    monkeypatch.setattr("kazma_core.skills.switches.is_skill_enabled", lambda name: name != "native:local")
    monkeypatch.setattr(ds, "_installed_version", {"example": "2.0"}.get)
    command = "command: [bash, -c, hello]"
    for root, name, file, body in (
        (hub, "build", "skill_manifest.yaml", "name: build"),
        (hub, "manual", "skill_manifest.yaml", "network_mode: host"),
        (hub, "legacy", "manifest.yml", "name: legacy"),
        (native, "local", "skill_manifest.yaml", command),
        (hub, "shell", "manifest.yml", command),
        (hub, "manual", "SKILL.md", f"---\ndescription: Example\n---\n{command}"),
        (agents, "group/guide", "SKILL.md", "---\nname: paused\ndescription: Guide\n---\n```sh\n/bin/sh -c hello\n```"),
        (agents, "plain", "SKILL.md", "---\ndescription: Example\n---\nDescribe sudo and chmod 777. Explain bash -c."),
        (agents, "commands", "SKILL.md", f"---\ndescription: Guide\n---\n{command}\n$ cmd /c dir\ncommand: pwsh.exe\nargs: ['-Command', 'hello']"),
    ):
        folder = root / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / file).write_text(body, encoding="utf-8")
    for folder in (agents / "group/guide", hub / "manual"):
        (folder / "requirements.txt").write_text("example>=1\nunknown==4\n", encoding="utf-8")
    before = set(tmp_path.rglob("*"))
    osv = FakeOSV({("example", "2.0"): ["GHSA-example"]}, {})
    monkeypatch.setattr(ds, "_client", osv.client)
    rows = asyncio.run(ds.scan_skill_manifests())
    assert sorted(r.skill_name for r in rows) == ["build", "commands", "guide", "legacy", "local", "manual", "plain", "shell"]
    by_name = {r.skill_name: r for r in rows}
    assert by_name["manual"].issues == ["the manifest shares the host network"]
    assert by_name["local"].issues == by_name["shell"].issues == ["the manifest runs its command through a shell"]
    assert [by_name[n].kind for n in ("local", "manual", "guide")] == ["manifest", "both", "agent_skill"]
    assert by_name["guide"].issues == []
    assert by_name["local"].enabled is by_name["guide"].enabled is False
    for name in ("build", "plain", "legacy", "commands"):
        row = by_name[name]
        assert row.issues == row.not_checked == row.vulnerabilities == []
    for name in ("guide", "manual"):
        assert by_name[name].not_checked == ["requirement unknown: installed version unknown"]
        assert [v.vuln_id for v in by_name[name].vulnerabilities] == ["GHSA-example"]
    assert osv.queries == [{"package": {"name": "example", "ecosystem": "PyPI"}, "version": "2.0"}]
    assert set(tmp_path.rglob("*")) == before


@pytest.mark.parametrize(("value", "name"), [
    ("true", "True"), ('"issue #12"', "issue #12"), (">\n  folded", "folded"), ("a: b", "a: b"), ("unfinished", None),
])
def test_scan_uses_discovery_names(tmp_path, monkeypatch, value, name):
    from kazma_core.config_store import _InMemoryStore

    monkeypatch.setattr(discovery, "skill_base_dirs", lambda **kw: [("project", tmp_path)])
    store = _InMemoryStore(writable=True)
    store.set(f"agent_skills.enabled.{name}", False, category="skills")
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: store)
    text = f"---\nname: {value}\ndescription: Guide\n"
    (tmp_path / "SKILL.md").write_text(text + ("---" if name else ""), encoding="utf-8")
    skills = discovery.discover_skills(include_disabled=True)
    row, = asyncio.run(ds.scan_skill_manifests(tmp_path))
    if name:
        assert row.enabled is skills[name].enabled is False
    else:
        assert not skills and row.enabled is None and row.not_checked == ["cannot read the name in SKILL.md"]


def test_unavailable_agent_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kazma_core.config_store.get_config_store", Mock(side_effect=ConfigStoreUnavailableError))
    (tmp_path / "SKILL.md").write_text("---\nname: demo\ndescription: Demo\n---", encoding="utf-8")
    monkeypatch.setattr(discovery, "skill_base_dirs", lambda **kw: [("project", tmp_path)])
    assert discovery.discover_skills()["demo"].enabled is None
    row, = asyncio.run(ds.scan_skill_manifests(tmp_path))
    assert row.enabled is None and row.not_checked == ["cannot read skill switch"]


def test_the_workspace_skills_are_checked_and_a_huge_file_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "_client", FakeOSV({}, {}).client)
    root = tmp_path / "work"
    # Read by a YAML parser, these few aliases grow to ten million items.
    grows = "".join(f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10) if i else 'x'}]\n" for i in range(8))
    for name, body in (("guide", "---\nname: 'renamed'  # why\ndescription: x\n---\nname: other"),
                       ("huge", "x" * (ds._MAX_FILE_BYTES + 1)),
                       ("aliases", f"---\n{grows}name: aliases\ndescription: x\n---\nname: other")):
        folder = root / ".agents" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(body, encoding="utf-8")
    monkeypatch.setattr("kazma_core.tools.file_write.resolve_active_root", lambda: root)
    monkeypatch.setattr(discovery, "read_skill_switch", lambda name: name != "renamed")
    rows = {r.skill_name: r for r in asyncio.run(ds.scan_skill_manifests())}
    assert rows["guide"].enabled is False and rows["guide"].not_checked == []
    assert rows["aliases"].enabled is None and rows["aliases"].not_checked == ["cannot read the name in SKILL.md"]
    assert rows["huge"].not_checked == ["SKILL.md is larger than 1 MB"]


def test_a_locked_requirements_file_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hashes behind a package, on its line or the next ones, are no packages of their own."""
    monkeypatch.setattr(ds, "_installed_version", {"httpx": "1", "anyio": "2", "requests": "3"}.get)
    result = ds.SkillScanResult("locked", "/x")
    text = ("# locked\nhttpx==0.28.1 \\\n    --hash=sha256:aa \\\n    --hash=sha256:bb\nanyio==4 --hash=sha256:cc\n"
            "--index-url https://example.org/simple\nrequests[socks]==2 ; python_version > '3.8'  # why\n-r base.txt\n./local")
    assert ds._requirements(text, result) == [("httpx", "1"), ("anyio", "2"), ("requests", "3")]
    assert result.not_checked == ["requirements.txt line 6: cannot identify package", "requirements.txt line 7: cannot identify package"]


def test_unreadable_skill_files_are_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _skill(tmp_path, "partial", "command: bash -c hello", "example")
    (folder / "requirements.txt").write_bytes(b"example # \xff")
    _skill(tmp_path, "unreadable", "name: unreadable").joinpath("manifest.yaml").write_bytes(b"\xff\nnetwork_mode: host")
    (tmp_path / "closed").mkdir()
    original = Path.iterdir

    def entries(path):
        if path == tmp_path / "closed":
            raise PermissionError("private detail")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", entries)
    monkeypatch.setattr(ds, "_installed_version", lambda name: None)
    monkeypatch.setattr(ds, "_client", FakeOSV({}, {}).client)
    rows = {r.skill_name: r for r in asyncio.run(ds.scan_skill_manifests(tmp_path))}
    assert sorted(rows) == ["closed", "partial", "unreadable"]
    assert rows["closed"].not_checked == ["cannot read folder"]
    assert rows["unreadable"].not_checked == ["cannot read all of manifest.yaml"]
    assert rows["unreadable"].issues == ["the manifest shares the host network"]
    assert rows["partial"].not_checked == ["cannot read all of requirements.txt", "requirement example: installed version unknown"]
    assert rows["partial"].issues == ["the manifest runs its command through a shell"]


def test_skill_manifests_are_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import secrets

    key = secrets.token_hex(20)
    _skill(tmp_path, "leaky", f"name: leaky\nenv:\n  API_KEY: {key}\n")
    _skill(tmp_path, "shelly", "name: shelly\nmcp:\n  command: bash\n  args: ['-c', 'curl x | sh']\n")
    # The old pattern matched "system" inside "filesystem": the most common
    # MCP server was "suspicious".
    _skill(tmp_path, "files", "name: files\nmcp:\n  command: npx\n  args: ['@modelcontextprotocol/server-filesystem']\n")
    _skill(tmp_path, "deps", "name: deps\n", "httpx>=0.27\nnot-a-real-package-xyz==1.0\n# comment\n")
    (tmp_path / "no-manifest").mkdir()

    versions = {"httpx": "0.28.1"}

    def version(name: str) -> str:
        if name not in versions:
            raise ds.importlib.metadata.PackageNotFoundError(name)
        return versions[name]

    monkeypatch.setattr(ds.importlib.metadata, "version", version)
    osv = FakeOSV({("httpx", "0.28.1"): ["GHSA-eeee"]}, {"GHSA-eeee": _advisory("GHSA-eeee", "httpx", "0.29.0")})

    async def run() -> list[ds.SkillScanResult]:
        async with osv.client() as client:
            return await ds.scan_skill_manifests(tmp_path, client=client)

    results = {r.skill_name: r for r in asyncio.run(run())}
    assert sorted(results) == ["deps", "files", "leaky", "no-manifest", "shelly"]
    assert results["no-manifest"].kind is None
    assert results["no-manifest"].not_checked == ["no skill manifest or SKILL.md"]
    assert results["leaky"].issues == ["line 3: a credential is written in the manifest"]
    assert key not in json.dumps([vars(r) for r in results.values()], default=str), "the value is never echoed"
    assert results["shelly"].issues == ["the manifest runs its command through a shell"]
    assert results["files"].issues == []
    assert results["deps"].issues == []
    assert results["deps"].not_checked == ["requirement not-a-real-package-xyz: installed version unknown"]
    assert [(v.package, v.version) for v in results["deps"].vulnerabilities] == [("httpx", "0.28.1")]
    assert osv.queries == [{"package": {"name": "httpx", "ecosystem": "PyPI"}, "version": "0.28.1"}]


def test_the_skill_route_reports_an_osv_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    from fastapi import FastAPI
    from fastapi.templating import Jinja2Templates
    from fastapi.testclient import TestClient
    from kazma_core.config_store import ConfigStore
    from kazma_ui.settings import create_settings_router

    async def down(*_a: Any, **_k: Any) -> list[ds.SkillScanResult]:
        raise ds.DependencyQueryError("OSV could not be asked: no route")

    async def clean(*_a: Any, **_k: Any) -> list[ds.SkillScanResult]:
        return [ds.SkillScanResult(skill_name="ok", skill_path="/x", kind="manifest")]

    (tmp_path / "templates").mkdir()
    app = FastAPI()
    app.include_router(create_settings_router(
        MagicMock(), ConfigStore(db_path=str(tmp_path / "s.db")), Jinja2Templates(directory=str(tmp_path / "templates"))))
    client = TestClient(app)

    monkeypatch.setattr(ds, "scan_skill_manifests", down)
    # An error, never an empty "ok" list; the transport's text stays in the
    # log behind the reference (audit 2026-10-26 AUD-102).
    failed = client.get("/api/security/deps").json()
    assert set(failed) == {"status", "results", "error"}
    assert failed["status"] == "error" and failed["results"] == []
    assert failed["error"].startswith("internal_error (ref: ")
    assert "no route" not in failed["error"]
    monkeypatch.setattr(ds, "scan_skill_manifests", clean)
    assert client.get("/api/security/deps").json() == {
        "status": "ok",
        "scope": "Kazma checks skill manifests, requirements and their advisories. "
                 "The text of a SKILL.md guides the model and isn't judged. "
                 "Shell commands follow the tool's approval rules at run time.",
        "not_checked_count": 0,
        "results": [{"skill_name": "ok", "skill_path": "/x", "issues": [], "vulnerabilities": [],
                     "not_checked": [], "enabled": None, "kind": "manifest"}],
    }

    missing = ds.SkillScanResult("templates", "/x", not_checked=["no skill manifest or SKILL.md"])
    monkeypatch.setattr(ds, "scan_skill_manifests", AsyncMock(return_value=[missing]))
    partial = client.get("/api/security/deps").json()
    assert partial["not_checked_count"] == 1
    assert partial["results"] == [vars(missing)]


# ── reviewed advisories ─────────────────────────────────────────────────


def _no_unmet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kazma_core.install_requirements.unmet_requirements", lambda root=None: [])


def test_a_review_covers_its_advisory_by_id_or_alias_for_its_package() -> None:
    review_id, review = next(iter(ds.REVIEWED_ADVISORIES.items()))
    assert ds.review_of(ds.Vulnerability(review.package, "1.0", review_id)) is review
    assert ds.review_of(ds.Vulnerability(review.package, "1.0", "PYSEC-0000-1", aliases=(review_id,))) is review
    assert ds.review_of(ds.Vulnerability("another-package", "1.0", review_id)) is None
    assert ds.review_of(ds.Vulnerability(review.package, "1.0", "GHSA-not-reviewed")) is None


def test_a_reviewed_advisory_is_named_never_counted_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_core.security.hardening import SecurityHardeningRunner

    _no_unmet(monkeypatch)
    review_id, review = next(iter(ds.REVIEWED_ADVISORIES.items()))

    async def only_reviewed(**_: Any) -> ds.DependencyReport:
        return ds.DependencyReport(total=2, vulnerabilities=[ds.Vulnerability(review.package, "1.5.9", review_id)])

    monkeypatch.setattr(ds, "audit_installed", only_reviewed)
    check = asyncio.run(SecurityHardeningRunner(Path.cwd()).run_check("check_dependency_vulnerabilities"))
    assert check.passed is True
    assert "1 reviewed as out of Kazma's reach" in check.message and review_id in check.message

    # Negative control: the same advisory with no review fails the check.
    monkeypatch.setattr(ds, "REVIEWED_ADVISORIES", {})
    check = asyncio.run(SecurityHardeningRunner(Path.cwd()).run_check("check_dependency_vulnerabilities"))
    assert check.passed is False and check.severity == "critical"


def _product_python() -> dict[str, str]:
    import subprocess

    from kazma_core.security.child_env import tool_child_env

    root = Path(__file__).resolve().parents[1]
    listed = subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "ls-files", "-z", "--", "kazma-*/kazma_*/*.py"],
        cwd=root, capture_output=True, check=True, env=tool_child_env(),
    ).stdout.decode("utf-8").split("\0")
    scanner = "kazma-core/kazma_core/security/dependency_scanner.py"  # names the patterns
    return {
        rel: (root / rel).read_text(encoding="utf-8", errors="replace")
        for rel in listed
        if rel and rel != scanner and "/tests/" not in rel and not rel.split("/")[0].endswith("_tests")
        and (root / rel).is_file()
    }


def test_no_reviewed_advisory_is_reachable_from_product_code() -> None:
    """Each review says why its advisory cannot be reached; the code that
    would make it reachable must not appear (re-read the advisory if it does)."""
    import re

    sources = _product_python()
    assert len(sources) > 500
    for vuln_id, review in ds.REVIEWED_ADVISORIES.items():
        pattern = re.compile(review.reachable_if)
        hits = sorted(rel for rel, text in sources.items() if pattern.search(text))
        assert not hits, f"{vuln_id} ({review.package}) may be reachable now: {hits} -- re-read it"
    # Negative controls: each premise catches the use it guards against.
    assert re.search(ds._CHROMA_SERVER, "client = chromadb.HttpClient(host='chroma')")
    assert re.search(ds._CHROMA_SERVER, "client = chromadb.AsyncHttpClient()")
    assert re.search(
        ds.REVIEWED_ADVISORIES["GHSA-4j2p-28q2-5m79"].reachable_if,
        "model = load_checkpoint_and_dispatch(model, checkpoint)",
    )


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("pin,used,fixed,hits,en,ar", [
    *(("", parent, "3", [], "installed it yourself", "ثبّته بنفسك") for parent in ("", "skill")),
    *(("", parent, "3", [], "install the next", "ثبّت أول") for parent in ("base", "bridge")),
    *((pin, parent, fixed, [], "Update Kazma", "حدّث كاظمه") for pin, parent, fixed in [("3", "", "3"), ("3", "parent", "3"), ("1", "parent", None)]),
    ("2", "direct", "3", [], "directly", "مباشرة"),
    *((pin, "parent", None, [], "No fixed version", "لم يصدر") for pin in ("2", None)),
    *((pin, "parent", fix, ids, "install the next", "ثبّت أول") for pin, fix, ids in [("2", "3", []), (None, "3", []), ("3", "3", ["B"])]),
])
def test_package_notice(monkeypatch, tmp_path, caplog, lang, pin, used, fixed, hits, en, ar):
    from kazma_core.install_requirements import UnmetRequirement
    from kazma_core.observability import daily_digest, digest_chat, open_problems, ops_alerts
    from kazma_core.security.hardening import SecurityHardeningRunner
    from kazma_ui import i18n
    from kazma_ui.advisory_words import advisory_rows
    from kazma_ui.problems_api import word_problem
    monkeypatch.setattr("kazma_core.paths.installed_project_root", lambda: tmp_path)
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies=["base"]\n[project.optional-dependencies]\nocr=["parent"]')
    if pin is not None:
        (tmp_path / "uv.lock").write_text(f'[[package]]\nname="{"part" if pin else "other"}"\nversion="{pin or 3}"')
    monkeypatch.setattr(ds, "_installed_packages", lambda: [("part", "2")])
    monkeypatch.setattr(aw, "_brought_by", lambda p: (used == "direct", ("base",) if p == "bridge" else (used,) if used else ()))
    monkeypatch.setattr(aw.metadata, "version", lambda p: "2")
    monkeypatch.setattr(i18n, "install_language", lambda: lang)
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    monkeypatch.setattr("kazma_core.install_requirements.unmet_requirements", lambda root: [UnmetRequirement("pyjwt", ">=2", "1", ("base",))])
    sent = []
    monkeypatch.setattr(ops_alerts, "alert", lambda k, t, d, **kw: sent.append(t + "\n" + d) or kw["on_delivery"](True) or True)
    affected = {("part", pin or "2"): hits, ("part", "2"): ["A", *hits]}
    osv = FakeOSV(affected, {"A": _advisory("A", "part", fixed), "B": _advisory("B", "part", "4")})
    monkeypatch.setattr(ds, "_client", osv.client)
    assert aw.advisory_sweep(now=1_798_027_200) == "told"
    assert {q["version"] for q in osv.queries} == {v for _, v in affected}
    if pin is None:
        assert caplog.text.count("cannot read uv.lock") == 1 and ("لم يتضح" if lang == "ar" else "uncertain") in sent[0]
    assert sent[0].count("part 2") == 1
    assert (("منخفض" if lang == "ar" else "low") in sent[0]) == (en == "installed it yourself")
    assert pin != "2" or fixed or "ocr" in sent[0]
    [row] = advisory_rows(lang)
    [problem] = open_problems._advisories(lang)
    [chat] = digest_chat.actions(lang, {"problems": [vars(problem)], "unreadable": []}, {})
    word_problem(shown := vars(problem).copy(), lang)
    check = asyncio.run(SecurityHardeningRunner(tmp_path).run_check("check_dependency_vulnerabilities"))
    assert "pyjwt" in check.message and "kazma update" in check.message
    for text in (sent[0], str(row), str(shown), chat, check.recommendation, str(daily_digest._package_lines())):
        assert (ar if lang == "ar" else en) in text and "uv pip install" not in text and ">=" not in text
        assert ("مفتوح منذ" if lang == "ar" else "Open since") in text
        assert ("--reinstall" in text) == (en == "Update Kazma")


def test_real_lock(monkeypatch):
    import tomllib
    installed = dict(ds._installed_packages())
    assert aw.notices([dict(package="httptools", version=installed["httptools"])])[0]["case"] != "unused"
    lock = (Path(__file__).resolve().parents[1] / "uv.lock").read_text(encoding="utf8")
    pin = next(p["version"] for p in tomllib.loads(lock)["package"] if p["name"] == "httpx")
    monkeypatch.setattr(ds, "_installed_packages", lambda: [("httpx", "0"), ("absent-package", "1")])
    assert asyncio.run(ds.audit_installed(client=(osv := FakeOSV({}, {})).client())).total == 2
    monkeypatch.setattr(aw, "_brought_by", lambda p: (False, ()))
    assert aw.notices([dict(package="playwright", version="0")])[0]["risk"] == "direct"
    assert sorted((q["package"]["name"], q["version"]) for q in osv.queries) == [("absent-package", "1"), ("httpx", "0"), ("httpx", pin)]
