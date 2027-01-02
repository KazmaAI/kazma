"""A malformed JSON body is a 400, the same on every route (2026-11, FA-274).

Twenty routes parsed their body with ``await request.json()`` and answered a
malformed one each their own way: 400, 422, a 200 with an error inside, a
503 from the chat session bind's catch-all, and in five an empty body -- the
request ran as if the client had sent nothing. Every route now reads through
``kazma_ui.json_body.read_json`` and answers ``InvalidJsonBody`` with the
400 envelope.

The gate finds every other ``request.json()`` in the web packages (a planted
one is its negative control); the behaviour is measured on two real routes,
the chat session bind (it was the 503) and the sign-in, whose empty body
still reads as empty.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("kazma-ui/kazma_ui", "kazma-gateway/kazma_gateway")

#: Reads of ``request.json()`` that are not a route reading its own body.
DECLARED = {
    "kazma-ui/kazma_ui/json_body.py": "the reader itself (it parses request.body())",
    "kazma-ui/kazma_ui/ide_effects.py": "the effect receipt reads the body to key it; the route parses it",
    "kazma-ui/kazma_ui/memory_api.py": "a caller that passes a plain object, not a Request (the bounded "
                                       "reader handles every Request)",
    "kazma-gateway/kazma_gateway/adapters/telegram.py": "the webhook answers 400 itself; the gateway "
                                                        "package does not import kazma_ui",
}


def _raw_reads(source: str) -> list[int]:
    """Lines that call ``<something>.json()`` on a name called ``request``."""
    return [node.lineno for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "json" and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "request"]


def test_no_route_reads_a_json_body_another_way():
    found: dict[str, list[int]] = {}
    for pkg in PACKAGES:
        for file in sorted((ROOT / pkg).rglob("*.py")):
            rel = file.relative_to(ROOT).as_posix()
            lines = _raw_reads(file.read_text(encoding="utf-8"))
            if lines and rel not in DECLARED:
                found[rel] = lines
    assert not found, f"read the body with kazma_ui.json_body.read_json: {found}"


def test_every_declaration_still_matches_a_read():
    stale = [rel for rel in DECLARED if rel != "kazma-ui/kazma_ui/json_body.py"
             and not _raw_reads((ROOT / rel).read_text(encoding="utf-8"))]
    assert not stale, stale


def test_negative_control_a_planted_read_is_found():
    planted = "async def route(request):\n    body = await request.json()\n"
    assert _raw_reads(planted) == [2]


@pytest.fixture
def bind_client(monkeypatch):
    import kazma_ui.session_manager as sm_mod
    from kazma_ui.sse_chat import create_sse_chat_router

    sm_mod.reset_session_manager()
    app = FastAPI()
    app.include_router(create_sse_chat_router(graph=None, checkpointer=None))
    try:
        yield TestClient(app)
    finally:
        sm_mod.reset_session_manager()


def test_the_session_bind_answers_a_malformed_body_400(bind_client):
    r = bind_client.post("/api/chat/sessions", content=b"{nope", headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json() == {"ok": False, "error": "The request body is not valid JSON", "code": "invalid_json"}


def test_the_session_bind_still_binds(bind_client):
    r = bind_client.post("/api/chat/sessions", json={"session_id": "s-json-reader"})
    assert r.status_code == 200 and r.json()["session_id"] == "s-json-reader"


@pytest.fixture
def login(monkeypatch):
    from kazma_ui.routes_direct.auth import register_auth_routes

    monkeypatch.setenv("KAZMA_SECRET", "s" * 40)
    monkeypatch.setenv("KAZMA_TRUST_LAN", "0")
    app = FastAPI()
    register_auth_routes(SimpleNamespace(app=app))
    return TestClient(app)


def test_a_malformed_sign_in_is_a_400_not_a_failed_sign_in(login):
    r = login.post("/api/auth/login", content=b"secret=abc", headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_json"


def test_an_empty_sign_in_still_reads_as_empty(login):
    r = login.post("/api/auth/login", content=b"")
    assert r.status_code == 401


BAD_SWITCHES = ("false", "0", "off", "لا", "true", 0, 1, None, [1], [], {}, "private-input")


def test_chat_switches_before_store(monkeypatch):
    from unittest.mock import Mock

    from kazma_core.memory import forget, speakers
    from kazma_ui import memory_api, thread_ownership

    store = Mock()
    store.owner.return_value = store.allowed.return_value = True
    store.remember.return_value = {"ok": True}
    store.forget.return_value = {}
    monkeypatch.setattr(thread_ownership, "caller_chat", store.owner)
    monkeypatch.setattr(speakers, "may_keep_chat_out", store.allowed)
    monkeypatch.setattr(forget, "set_chat_remembered", store.remember)
    monkeypatch.setattr(forget, "forget_chat", store.forget)
    monkeypatch.setattr(memory_api, "_memory_tenant_id", lambda: "tenant")
    app = FastAPI()
    app.include_router(memory_api.router)
    url = "/api/memory/v2/chats/demo/memory"
    with TestClient(app) as client:
        assert client.put(url, json=[]).status_code == 400
        for field in ("remember", "forget_past"):
            for value in BAD_SWITCHES:
                r = client.put(url, json={"remember": False, field: value})
                assert r.status_code == 400, (field, value, r.text)
                assert field in r.json()["error"] and "private-input" not in r.text
                assert not store.mock_calls
        assert not client.put(url, json={}).json()["ok"]
        store.remember.assert_not_called()
        for body in ({"remember": True}, {"remember": True, "forget_past": False},
                     {"remember": False, "forget_past": True}):
            assert client.put(url, json=body).json()["ok"]
            assert store.remember.call_args.args[1] is body["remember"]
            assert store.forget.called is body.get("forget_past", False)


def test_memory_card_settings(monkeypatch):
    from kazma_core import config_store
    from kazma_ui.routes_direct.settings import register_settings_routes

    store = config_store._InMemoryStore(writable=True)
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    monkeypatch.setattr("kazma_ui.auth.admin_decision", lambda request: "ok")
    app = FastAPI()
    register_settings_routes(SimpleNamespace(app=app))
    url = "/api/settings/memory/merge-kb"
    with TestClient(app) as client:
        store.set("memory.v2.merge_knowledge_into_chat", 2)  # read as the chat reads it: on
        assert client.get(url).json()["merge_knowledge_into_chat"] is True
        store.set("memory.v2.merge_knowledge_into_chat", "false")
        current = client.get(url).json()
        assert current["merge_knowledge_into_chat"] is False
        for field in ("merge_knowledge_into_chat", "smart_search", "explain_recall"):
            for value in ("false", " On ", "0", "YES", "no", "1", "off", "true", "", True, False):
                response = client.put(url, json={field: value})
                assert response.status_code == 200, response.text
                current[field] = value in (" On ", "YES", "1", "true", True)
                assert response.json() == {"ok": True, **current}
                assert client.get(url).json() == current
        current["max_pages"] = 42
        assert client.put(url, json={"max_pages": 42}).json() == {"ok": True, **current}
        for field, bad in (("unknown_switch", True), ("smart_search", "maybe"), ("max_pages", False)):
            response = client.put(url, json={"explain_recall": True, field: bad})
            assert response.status_code in (400, 422) and field in response.json()["error"]
            assert client.get(url).json() == current
        # A read can fail independently of a successful write.
        monkeypatch.setattr(store, "snapshot", config_store._InMemoryStore().snapshot)
        assert client.get(url).status_code == 503
        response = client.put(url, json={"smart_search": True})
        assert response.status_code == 503 and response.json()["saved"] is True
        assert store.get("knowledge.smart_search") is True


def test_switch_routes(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from fastapi import APIRouter
    from fastapi.responses import JSONResponse
    from kazma_core import config_store, settings_validation
    from kazma_core.agent import effect_journal
    from kazma_core.council import engine
    from kazma_core.memory import eval_golden, federated_search
    from kazma_core.observability import outside_watch
    from kazma_core.security import platform_rbac, web_sessions
    from kazma_core.tools import research_session
    from kazma_ui import (
        a2a_api, auth, council_api, ide_api, memory_api, memory_tidy_api, saas_api,
        services, settings_alerts, sign_in_api, sse_chat,
    )
    from kazma_ui.research_panel.routes import create_research_router
    from kazma_ui.routes_direct.memory import register_memory_routes
    from kazma_ui.routes_direct.settings import register_settings_routes
    from kazma_ui.swarm_panel import routes_general, routes_tasks

    store = Mock()
    store.snapshot.return_value = {}
    store.get.return_value = None
    store.batch_set.side_effect = len
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(settings_validation, "validate_setting", lambda k, v: (v, "knowledge"))
    monkeypatch.setattr(memory_api, "_conn", store.connection)
    monkeypatch.setattr(memory_api, "_entity_owner", lambda *a: "tenant")
    monkeypatch.setattr(memory_api, "_protection", lambda *a: "")
    store.purge.return_value = {}
    monkeypatch.setattr(memory_api, "_purge_empty_entities_sync", store.purge)
    monkeypatch.setattr(memory_api, "_archive_invalidated_sync", lambda: {})
    monkeypatch.setattr(memory_api, "hygiene_preview", lambda: {})
    monkeypatch.setattr(memory_api, "_invalidate_owned", lambda ids: 0)
    monkeypatch.setattr(memory_tidy_api, "_refusal", lambda: "test")
    monkeypatch.setattr(federated_search, "federated_search", lambda q, **kw: kw)
    monkeypatch.setattr("kazma_core.tenant_isolation.require_tenant_id", lambda: "tenant")
    monkeypatch.setattr(eval_golden, "run_golden_eval", lambda **kw: kw)
    store.close = AsyncMock()
    monkeypatch.setattr(engine, "close", store.close)
    store.start = AsyncMock(return_value=SimpleNamespace(to_dict=dict))
    monkeypatch.setattr(research_session, "start_deep_research", store.start)
    monkeypatch.setattr(auth, "admin_decision", lambda r: "ok")
    store.update_users.side_effect = lambda fn: fn([{"username": "demo"}])
    monkeypatch.setattr(platform_rbac, "_update_users", store.update_users)
    monkeypatch.setattr(web_sessions, "revoke_user_sessions", lambda **kw: 0)
    monkeypatch.setattr(services.SwarmService, "get_config_store", lambda self: store)
    store.admin_refused.side_effect = lambda r: JSONResponse({"stop": True})
    monkeypatch.setattr(sign_in_api, "_admin_refused", store.admin_refused)
    store.leave_observer.side_effect = lambda **kw: {"ok": True, **kw}
    monkeypatch.setattr(outside_watch, "leave_observer", store.leave_observer)
    monkeypatch.setattr(a2a_api, "_enabled", lambda: True)
    monkeypatch.setattr(a2a_api, "_STORE", SimpleNamespace(running=lambda: a2a_api.MAX_RUNNING))
    monkeypatch.setattr("kazma_core.workspace.binding.resolve_active_root", lambda: ROOT)
    store.receipt = AsyncMock(return_value={"body": {"stop": True}, "status_code": 200})
    monkeypatch.setattr(effect_journal, "execute_operation", store.receipt)

    app = FastAPI()
    app.include_router(ide_api.create_ide_router())
    direct = APIRouter()
    register_memory_routes(SimpleNamespace(app=direct))
    register_settings_routes(SimpleNamespace(app=direct))
    routes_general.register_general_routes(direct, None)
    routes_tasks.register_tasks_routes(direct, None)
    settings_alerts.register_alert_routes(direct, store)
    # Exercise the handlers without rate-limit or login dependencies.
    for router in (direct, memory_api.router, memory_tidy_api.router, create_research_router(),
                   council_api.create_council_router(None), saas_api.create_saas_router(),
                   sign_in_api.create_sign_in_router(), a2a_api.create_a2a_router(lambda: None),
                   sse_chat.create_sse_chat_router(graph=None, checkpointer=None)):
        for route in router.routes:
            if route.name in SWITCH_ROUTES:
                app.add_api_route(route.path, route.endpoint, methods=list(route.methods))

    with TestClient(app) as client:
        extras = {"chat_stream": {"message": "x" * 512001}, "_memory_v2_federated_search": {"query": "demo"},
                  "start_research_session": {"topic": "demo"}, "set_output_target": {"chat_id": 1}}
        for name, (method, path, fields) in SWITCH_ROUTES.items():
            for field in fields.split():
                for value in (*BAD_SWITCHES, True, False, ...):
                    body = {} if value is ... else {field: value}
                    if name == "a2a":
                        body = {"jsonrpc": "2.0", "id": 1, "method": "message/send",
                                "params": {"configuration": body, "message": {
                                    "parts": [{"kind": "text", "text": "hello"}]}}}
                    elif name == "apply_patch_set":
                        body = {"patches": [{"path": "first"}, body]}
                    elif value is not ... and name in ("_settings_memory_merge_kb_put", "hygiene_run"):
                        body = dict.fromkeys(fields.split(), True) | body
                    body.update(extras.get(name, {}))
                    store.reset_mock()
                    r = client.request(method, "/api/" + path, json=body)
                    if (name == "_settings_memory_merge_kb_put" and field != "share_local_and_cloud"
                            and value in ("false", "0", "off", "true")):
                        # Only this route also takes the settings reader's written switches.
                        body[field] = value = value == "true"
                    if name == "a2a" and value is None:
                        assert r.json()["error"]["code"] == -32010
                        body["params"]["configuration"] = None
                        assert client.post("/api/a2a", json=body).json()["error"]["code"] == -32010
                        body["params"]["configuration"] = []
                        assert "configuration" in client.post("/api/a2a", json=body).json()["error"]["message"]
                        continue
                    if value is not ... and not isinstance(value, bool):
                        # JSON-RPC says it in the answer, as for its other errors.
                        assert r.status_code == (200 if name == "a2a" else 400), (name, value, r.text)
                        assert "error" in r.json() and field in r.text and "busy" not in r.text
                        assert "private-input" not in r.text
                        if path.startswith("swarm/"):
                            assert r.json()["message"] == r.json()["error"]
                        assert not store.mock_calls
                        continue
                    if name == "swarm_dispatch":
                        assert r.json()["message"] == "No workers specified"
                        continue
                    assert r.status_code == 200, (name, value, r.text)
                    if name == "patch_platform_user":
                        assert r.json()["user"]["enabled"] is body.get("enabled", True)
                    if name == "set_output_target":
                        assert store.delete.called is body.get("clear", False)
                        assert store.set.called is not body.get("clear", False)
                        if store.set.called:
                            assert store.set.call_args.args[1]["enabled"] is body.get("enabled", True)
                    if name == "api_watch_unpair":
                        assert r.json()["forget"] is body.get("forget", False)
                    if name == "_settings_memory_merge_kb_put" and body:
                        store.batch_set.assert_called_once()
                        assert {k.split(".")[-1]: v for k, v, _ in store.batch_set.call_args.args[0]} == body
                    if name == "close":
                        assert engine.close.call_args.kwargs[field] is body.get(field, True)
                    if name == "start_research_session":
                        assert research_session.start_deep_research.call_args.kwargs[field] is body.get(field, False)
                    if name == "hygiene_run":
                        assert (field in r.json()["actions"]) is (value is True)
                    if name in ("protect_entity", "set_major_entity", "_memory_v2_eval_golden",
                                "_memory_v2_federated_search"):
                        assert r.json()[field] is body.get(field, field in ("include_memory", "include_knowledge"))


SWITCH_ROUTES = {
    "protect_entity": ("POST", "memory/v2/entities/demo/protect", "protected"),
    "set_major_entity": ("POST", "memory/v2/entities/demo/major", "major"),
    "hygiene_run": ("POST", "memory/v2/hygiene/run", "purge_empty_entities invalidate_near_dup_noted archive_invalidated"),
    "tidy_apply": ("POST", "memory/v2/tidy/apply", "irreversible_ok"),
    "_memory_v2_federated_search": ("POST", "memory/v2/federated-search", "include_memory include_knowledge"),
    "_memory_v2_eval_golden": ("POST", "memory/v2/eval/golden", "include_optional"),
    "_settings_memory_merge_kb_put": ("PUT", "settings/memory/merge-kb",
                                      "merge_knowledge_into_chat explain_recall smart_search share_local_and_cloud"),
    "close": ("POST", "council/demo/close", "final_views"),
    "apply_patch": ("POST", "ide/apply_patch", "replace_all"),
    "apply_patch_set": ("POST", "ide/apply_patch_set", "replace_all"),
    "start_research_session": ("POST", "research/sessions", "export_docx"),
    "patch_platform_user": ("PATCH", "saas/users/demo", "enabled"),
    "set_output_target": ("PUT", "swarm/output-target", "clear enabled"),
    "swarm_dispatch": ("POST", "swarm/dispatch", "background"),
    "a2a": ("POST", "a2a", "blocking"),
    "set_access_check": ("POST", "people/access-check", "on"),
    "reset_second_factor": ("POST", "people/demo/second-factor/reset", "chat_apps"),
    "api_watch_unpair": ("POST", "settings/alerts/watch/unpair", "forget"),
    "chat_stream": ("POST", "chat/stream", "read_only live_yolo"),
}


def _coerced_switches(source):
    tree = ast.parse(source)
    bodies = {"body", "payload"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Await):
            call = node.value.value
            if isinstance(call, ast.Call) and ast.unparse(call.func) in {"read_json", "_read_json", "_body", "_json_object"}:
                bodies.update(t.id for t in node.targets if isinstance(t, ast.Name))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.decorator_list:
            bodies.update(a.arg for a in node.args.args if a.annotation and ast.unparse(a.annotation).startswith("dict"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "bool" and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.BoolOp):
                arg = arg.values[0]
            access = arg if isinstance(arg, ast.Subscript) else None
            if isinstance(arg, ast.Call) and getattr(arg.func, "attr", "") == "get":
                access = arg.func
            if isinstance(access, (ast.Subscript, ast.Attribute)) and getattr(access.value, "id", None) in bodies:
                yield node.lineno, ast.unparse(arg)


def test_no_coerced_request_switch():
    """Find bool(name.get(...)) and bool(name[key]) on candidate body names in kazma_ui."""
    assert list(_coerced_switches("bool(body['x'])")) == [(1, "body['x']")]
    planted = "async def route(request):\n    data = await read_json(request)\n    return bool(data.get('on'))"
    assert list(_coerced_switches(planted)) == [(3, "data.get('on')")]
    internal = {("x_reply_api.py", "payload.get('can_draft')"),  # saved settings response
                ("ide_effects.py", "body.get('effect_uncertain')"),  # response
                ("_streaming.py", "payload.get('always_ask', False)"),  # gate event
                ("hitl_gate_bridge.py", "payload.get('always_ask', False)")}  # gate event
    found = [f"{file.relative_to(ROOT)}:{line} {expr}" for file in (ROOT / PACKAGES[0]).rglob("*.py")
             for line, expr in _coerced_switches(file.read_text(encoding="utf-8"))
             if (file.name, expr) not in internal]
    assert not found, f"Use kazma_ui.json_body.check_switches before reading request switches: {found}"


def test_settings_enabled_switches(monkeypatch):
    from unittest.mock import Mock

    from kazma_ui.settings import SettingsRouterBuilder

    store = Mock()
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: store)
    builder = SettingsRouterBuilder(Mock(), store, Mock())
    builder._sm = store
    app = FastAPI()
    app.include_router(builder.build())
    with TestClient(app) as client:
        for path, field in (("tools/demo/toggle", "enabled"), ("backup/offsite", "enabled"),
                            ("backup/offsite/test", "enabled"), ("proxy", "session_sticky"),
                            *(("agent/safety", key) for key in ("hitl_enabled", "auto_deny_on_timeout", "soul_requires_confirm"))):
            saved = {field: True}
            store.save_proxy_settings.side_effect = store.save_safety_settings.side_effect = saved.update
            send = client.post if path.endswith("/test") else client.put
            for value in (*BAD_SWITCHES, True, False, ...):
                store.reset_mock()
                body = {} if value is ... else {field: value}
                r = send("/api/settings/" + path, json=body)
                if value is not ... and not isinstance(value, bool):
                    assert r.status_code == 400 and field in r.text and "private-input" not in r.text
                    assert not store.mock_calls and saved[field] is True
                    continue
                assert r.status_code == 200
                if path.startswith("tools"):
                    store.toggle_tool.assert_called_once_with("demo", body.get("enabled", True))
                elif path == "backup/offsite":
                    items = {k: v for k, v, _ in store.batch_set.call_args.args[0]}
                    assert items.get("backups.offsite.enabled", ...) is value
                elif field != "enabled":
                    assert saved[field] is body.get(field, False)
