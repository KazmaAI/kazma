"""``DELETE /api/settings/account/tokens/{id}``: the owner revokes a key, and from then on it opens nothing.

A key is given to another program or agent, and revoked when it leaks or is no longer trusted. Were it to go on
working, or a second revoke or a new key to bring it back, the owner would believe a door is shut that is open.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from kazma_core.config_store import get_config_store
from kazma_core.security import platform_rbac
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.settings_manager import SettingsManager

from tests._secured_app import SECRET, call, secured_app

TOKENS = "/api/settings/account/tokens"
JSON = {"content-type": "application/json"}
OWNER = {**JSON, "x-kazma-secret": SECRET}


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(platform_rbac, "multi_user_enabled", lambda: False)
    store = get_config_store()
    store.delete("account.tokens")
    yield secured_app(monkeypatch)
    store.delete("account.tokens")


def _key(app, name: str, role: str = "operator") -> dict:
    answer = call(app, "POST", TOKENS, body=json.dumps({"name": name, "role": role}).encode(), headers=OWNER)
    assert answer.status == 200, answer.body
    return answer.json()


def _revoke(app, key_id: str, headers=None):
    return call(app, "DELETE", f"{TOKENS}/{key_id}", headers=headers or OWNER)


def _opens(app, key: dict, header: str = "x-api-token") -> int:
    value = f"Bearer {key['token']}" if header == "authorization" else key["token"]
    return call(app, "GET", "/api/chat/sessions", headers={header: value}).status


def _listed(app) -> set[str]:
    return {row["id"] for row in call(app, "GET", TOKENS, headers=OWNER).json()}


@pytest.mark.parametrize("role, name", [("operator", "leaked"), ("admin", "ci-secret")])
def test_a_revoked_key_opens_nothing_and_the_other_key_goes_on(app, role, name) -> None:
    """A key named like a secret has its fields in the vault: the list holds only where they are."""
    leaked = _key(app, name, role)
    if name == "leaked":  # the list as an older Kazma kept it: text in text
        get_config_store().set("account.tokens", json.dumps(get_config_store().get("account.tokens")))
    kept = _key(app, "kept", role)
    ways = ("x-api-token", "x-kazma-secret", "authorization")
    assert [_opens(app, leaked, way) for way in ways] == [200, 200, 200]
    answer = _revoke(app, leaked["id"])
    assert answer.status == 200 and answer.json() == {"status": "ok", "removed": True, "id": leaked["id"]}
    assert [_opens(app, leaked, way) for way in ways] == [401, 401, 401]
    assert _opens(app, kept) == 200 and _listed(app) == {kept["id"]}


def test_an_id_no_key_has_is_said_and_every_key_stays(app) -> None:
    """The page shows the answer: "revoked" for an id that is not there would leave the real key open."""
    key = _key(app, "agent")
    assert _revoke(app, key["id"]).status == 200
    again = _revoke(app, key["id"])
    assert again.status == 404 and "not found" in again.json()["detail"]
    other = _key(app, "other")
    # The name and the visible start of the key are on the page beside the id: neither is one.
    for not_an_id in ("no-such-key", "other", other["token"][:16], other["id"][:-1]):
        assert _revoke(app, not_an_id).status == 404, not_an_id
    assert _opens(app, other) == 200


def test_only_the_owner_revokes_a_key(app) -> None:
    """Another key, a person signed in below admin and a caller with nothing: the owner's key goes on."""
    owners, agent = _key(app, "owner's own", "admin"), _key(app, "agent")
    signed_in = create_session(actor="test", role="operator", username="someone@example.com")
    for who, status in (({"x-api-token": agent["token"]}, 403),
                        ({"cookie": f"{SESSION_COOKIE}={signed_in}"}, 403),
                        ({"accept": "application/json"}, 401)):
        assert _revoke(app, owners["id"], headers=who).status == status, who
    assert _opens(app, owners) == 200
    assert _listed(app) == {owners["id"], agent["id"]}


def test_keys_revoked_at_the_same_moment_all_stay_revoked(app) -> None:
    """Two tabs, or a script that rotates its keys: each revoke rewrote the list it had read, and the last one
    brought back the keys the others had taken out. A key made in that moment did the same, or was lost."""
    old = [_key(app, f"old-{n}") for n in range(8)]
    manager, together = SettingsManager(get_config_store()), threading.Barrier(16)
    def at_once(work):
        together.wait(timeout=30)
        return work()
    jobs = [lambda key=key: manager.revoke_api_token(key["id"]) for key in old]
    jobs += [lambda n=n: manager.create_api_token(f"new-{n}") for n in range(8)]
    with ThreadPoolExecutor(16) as pool:
        done = list(pool.map(at_once, jobs))
    assert done[:8] == [True] * 8
    assert [_opens(app, key) for key in old] == [401] * 8
    assert [_opens(app, key) for key in done[8:]] == [200] * 8
