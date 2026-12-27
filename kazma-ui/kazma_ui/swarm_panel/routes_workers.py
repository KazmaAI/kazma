"""Worker routes for the swarm panel.

Extracted from the original god module for single-responsibility.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from kazma_ui.services import get_swarm_service
from kazma_ui.i18n import current_language
from kazma_core.swarm.registry import worker_refusal
from kazma_core.db.pg_helpers import store_errors
from kazma_core.errors import safe_error, validation_error

logger = logging.getLogger(__name__)

__all__ = ["register_workers_routes"]


def _serialize_worker(worker: Any) -> dict[str, Any]:
    """Delegate to service or minimal serialize."""
    svc = get_swarm_service()
    if hasattr(svc, "_serialize_worker"):
        return svc._serialize_worker(worker)
    # fallback
    if worker is None:
        return {}
    if hasattr(worker, "to_dict"):
        try:
            return worker.to_dict()
        except Exception as exc:
            import logging
            logging.getLogger(__name__).debug("worker.to_dict failed: %s", exc)
    name = getattr(worker, "name", str(worker))
    status = "offline"
    if getattr(worker, "_running", False):
        status = "busy" if getattr(worker, "busy", False) else "online"
    return {"name": name, "status": status, "model": getattr(worker, "model", "?")}


def _worker_status(worker: Any) -> str:
    if not getattr(worker, "_running", False):
        return "offline"
    if getattr(worker, "busy", False):
        return "busy"
    return "online"


def _has_swarm_core() -> bool:
    try:
        from kazma_core.swarm import get_swarm_engine
        return get_swarm_engine() is not None
    except Exception:
        return False


def _sync_external_manager_add(swarm_manager: Any, worker_config: Any, engine: Any) -> None:
    if swarm_manager is None:
        return
    try:
        if hasattr(swarm_manager, "add_worker"):
            swarm_manager.add_worker(worker_config)
    except Exception as exc:
        logger.debug("external manager add failed: %s", exc)


def _sync_external_manager_remove(swarm_manager: Any, name: str, engine: Any) -> None:
    if swarm_manager is None:
        return
    try:
        if hasattr(swarm_manager, "remove_worker"):
            swarm_manager.remove_worker(name)
    except Exception as exc:
        logger.debug("external manager remove failed: %s", exc)


async def _not_saved(change: Callable[[Any], Any]) -> JSONResponse | None:
    """Make *change* in the saved list of workers, a JSON file the next start
    reads (off the event loop). None once it is written, else the answer that
    says so: it was only logged, and the page said "ok" to a worker, an edit
    or a removal that a restart undid."""
    from kazma_core.swarm.registry import get_worker_registry

    try:
        await asyncio.to_thread(lambda: change(get_worker_registry()))
    except store_errors() as exc:
        broken = isinstance(exc, UnicodeError)  # half of a character, as a cut emoji leaves
        why = "a text holds a broken character" if broken else safe_error(exc)
        return JSONResponse(
            {"status": "error", "message": f"This was not saved, so nothing was changed: {why}"},
            status_code=400 if broken else 500,
        )
    return None


def _entry_of(worker: Any, worker_type: str, system_prompt: str) -> Any:
    """What the next start makes *worker* from. The tools it is limited to
    were left out: after a restart it had every tool."""
    from kazma_core.swarm.registry import WorkerEntry

    limits = worker.capabilities
    return WorkerEntry(
        name=worker.name,
        expertise=limits.expertise or [worker.role or "general"],
        roles=[worker.role or "leaf"],
        model=worker.model,
        provider=worker.provider,
        worker_type=worker_type,
        system_prompt=system_prompt,
        tools=limits.tools,
    )


def _refusal(fields: Any) -> JSONResponse | None:
    """The answer to an edit, or to a new worker's capabilities, that no
    worker can run on; None when it can."""
    said = None if isinstance(fields, dict) else "capabilities must be an object"
    for name in () if said else ("model", "provider", "role", "system_prompt"):
        if not isinstance(fields.get(name, ""), str):
            said = f"{name} must be text"
    for name in () if said else ("expertise", "tools"):
        words = fields.get(name, [])
        if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
            said = f"{name} must be a list of words"
    return JSONResponse({"status": "error", "message": said}, status_code=400) if said else None


def register_workers_routes(
    router: APIRouter,
    templates: Any,
    swarm_manager: Any = None,
    config_store: Any = None,
) -> None:
    """Register all worker-related routes on the given router."""

    @router.get("/api/swarm/workers/{name}/metrics")
    def swarm_worker_metrics(name: str) -> JSONResponse:
        """Return daily metrics for a specific worker."""
        svc = get_swarm_service()
        engine = svc._get_engine() if hasattr(svc, "_get_engine") else None
        if not _has_swarm_core() or engine is None:
            return JSONResponse({"metrics": [], "worker": name})

        store = getattr(engine, "task_store", None)
        if store is None:
            return JSONResponse({"metrics": [], "worker": name})

        metrics = store.get_worker_metrics(name)
        return JSONResponse({"metrics": metrics, "worker": name})

    @router.get("/api/swarm/workers/metrics/all")
    def swarm_all_worker_metrics() -> JSONResponse:
        """Return aggregated metrics for all workers."""
        svc = get_swarm_service()
        engine = svc._get_engine() if hasattr(svc, "_get_engine") else None
        if not _has_swarm_core() or engine is None:
            return JSONResponse({"metrics": []})

        store = getattr(engine, "task_store", None)
        if store is None:
            return JSONResponse({"metrics": []})

        metrics = store.get_all_worker_metrics()
        return JSONResponse({"metrics": metrics})

    @router.post("/api/swarm/workers/spawn", status_code=201)
    async def swarm_spawn_worker(payload: dict[str, Any]) -> JSONResponse:
        """Dynamically spawn a worker at runtime."""
        name = (payload.get("name") or "").strip()
        if not name:
            return JSONResponse(
                {"status": "error", "message": "Worker name is required"},
                status_code=400,
            )

        svc = get_swarm_service()
        engine = svc._get_engine() if hasattr(svc, "_get_engine") else None
        if not _has_swarm_core() or engine is None:
            return JSONResponse(
                {"status": "error", "message": "Swarm core is not available"},
                status_code=503,
            )

        if reason := worker_refusal(name, engine=engine, lang=current_language()):
            return JSONResponse({"status": "error", "message": reason}, status_code=409)
        if engine.get_worker(name) is not None:
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' already exists"},
                status_code=409,
            )

        role = (payload.get("role") or "").strip()
        capabilities_data = payload.get("capabilities") or {"role": role}
        if refused := _refusal(capabilities_data):
            return refused
        model = payload.get("model", "")
        provider = payload.get("provider", "")
        worker_type = payload.get("worker_type", "in_process")

        try:
            worker = await engine.spawn_worker(
                name=name,
                role=role,
                capabilities=capabilities_data,
                model=model,
                provider=provider,
                worker_type=worker_type,
            )
        except ValueError as exc:
            return JSONResponse(
                {"status": "error", "message": validation_error(exc)},
                status_code=409,
            )

        logger.info(
            "[Swarm] Worker spawned: %s (role=%s, model=%s/%s)",
            name, role, model, provider,
        )

        entry = _entry_of(worker, worker_type, payload.get("system_prompt", ""))
        if unsaved := await _not_saved(lambda registry: registry.register(entry)):
            engine.remove_worker(name)
            return unsaved

        return JSONResponse(
            {"status": "ok", "worker": _serialize_worker(worker)},
            status_code=201,
        )

    @router.post("/api/swarm/workers", status_code=201)
    async def swarm_add_worker(payload: dict[str, Any]) -> JSONResponse:
        """Add a worker to the shared engine registry."""
        name = (payload.get("name") or "").strip()
        if not name:
            return JSONResponse(
                {"status": "error", "message": "Worker name is required"},
                status_code=400,
            )

        svc = get_swarm_service()
        engine = svc._get_engine() if hasattr(svc, "_get_engine") else None
        if not _has_swarm_core() or engine is None:
            return JSONResponse(
                {
                    "status": "error",
                    "message": "Swarm core is not available",
                },
                status_code=503,
            )

        if reason := worker_refusal(name, engine=engine, lang=current_language()):
            return JSONResponse({"status": "error", "message": reason}, status_code=409)
        if engine.get_worker(name) is not None:
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' already exists"},
                status_code=409,
            )

        if refused := _refusal(payload.get("capabilities") or {}):
            return refused
        # Use service or build config
        worker_config = await asyncio.to_thread(_build_worker_config, payload)  # reads the provider's row
        worker = engine.add_worker(worker_config) if hasattr(engine, 'add_worker') else None
        if worker:
            setattr(worker, "bot_token", payload.get("bot_token"))
            setattr(worker, "endpoint", payload.get("endpoint"))
            setattr(worker, "api_key", payload.get("api_key"))

        entry = _entry_of(worker, worker_config.type, worker_config.system_prompt)
        if unsaved := await _not_saved(lambda registry: registry.register(entry)):
            engine.remove_worker(name)
            return unsaved
        _sync_external_manager_add(swarm_manager, worker_config, engine)

        logger.info("[Swarm] Worker added: %s (%s/%s)", name, getattr(worker, 'model', ''), getattr(worker, 'provider', ''))
        return JSONResponse({"status": "ok", "worker": _serialize_worker(worker)}, status_code=201)

    @router.delete("/api/swarm/workers/{name}")
    async def swarm_remove_worker(name: str) -> JSONResponse:
        """Remove a worker from the shared engine registry."""
        svc = get_swarm_service()
        engine = svc._get_engine() if hasattr(svc, "_get_engine") else None
        gone = JSONResponse({"status": "error", "message": f"Worker '{name}' not found"}, status_code=404)
        off = worker_refusal(name, engine=engine)
        if engine is None or (not off and engine.get_worker(name) is None):
            return gone

        if unsaved := await _not_saved(lambda registry: registry.delete(name)):
            return unsaved
        if engine.get_worker(name) is None:  # pressed twice: the other press removed it meanwhile
            return JSONResponse({"status": "ok"}) if off else gone
        if hasattr(engine, 'remove_worker'):
            engine.remove_worker(name)
        _sync_external_manager_remove(swarm_manager, name, engine)

        logger.info("[Swarm] Worker removed: %s", name)
        return JSONResponse({"status": "ok", "message": f"Worker '{name}' removed"})

    @router.put("/api/swarm/workers/{name}")
    async def swarm_update_worker(name: str, payload: dict[str, Any]) -> JSONResponse:
        """Update worker configuration (model, provider, expertise, etc.)."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        worker = engine.get_worker(name) if engine is not None else None
        if worker is None:
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' not found"},
                status_code=404,
            )

        if refused := _refusal(payload):
            return refused
        fields = ("model", "provider", "system_prompt", "expertise", "tools")
        changes = {key: payload[key] for key in fields if key in payload}
        if "role" in payload:
            changes["roles"] = [payload["role"]]
        yaml_worker = engine.config.get_worker(name)
        initial = None  # a worker started for one task isn't kept by an edit
        if yaml_worker:
            initial = _entry_of(worker, yaml_worker.type, worker.system_prompt)
            initial.roles = [worker.role or worker.capabilities.role]
            initial.expertise = list(worker.capabilities.expertise)
        saved: list[Any] = []
        if unsaved := await _not_saved(lambda registry: saved.append(registry.update(name, initial=initial, **changes))):
            return unsaved
        if yaml_worker and saved[0] is None:  # its list couldn't be read at the start, so it ran again
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' was removed earlier, so nothing was changed"},
                status_code=404,
            )

        # The running worker: also what it is told it is and is chosen by
        # (its capabilities), which kept the old role until a restart.
        for key in ("model", "provider", "role", "system_prompt"):
            if key in payload:
                setattr(worker, key, payload[key])
        for key in ("role", "expertise", "tools"):
            if key in payload:
                setattr(worker.capabilities, key, payload[key])

        logger.info("[Swarm] Worker updated: %s", name)
        return JSONResponse({"status": "ok", "worker": _serialize_worker(worker)})

    @router.get("/api/swarm/workers/{name}/logs")
    async def swarm_worker_logs(name: str) -> JSONResponse:
        """Return log lines for a worker."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        worker = None if engine is None else engine.get_worker(name)
        if worker is None:
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' not found"},
                status_code=404,
            )

        from kazma_core.spaces.scope import require_space_id, spaces_enforced

        # A worker serves every space: once Spaces is enforced its log shows
        # the lines of this request's space and those of none (S1-15).
        here = require_space_id() if spaces_enforced() else None
        logs = list(worker.logs) if here is None else worker.logs_for(here)
        shown_last = here is None or getattr(worker, "last_task_space", "") == here
        if not logs:
            logs = [
                f"[{getattr(worker, 'added_at', '')}] Worker '{name}' registered "
                f"(model={worker.model or '?'}, provider={worker.provider or '?'})",
            ]
            last_task = getattr(worker, 'last_task', None) if shown_last else None
            if last_task:
                logs.append(
                    f"[{getattr(worker, 'last_heartbeat', None) or getattr(worker, 'added_at', '')}] Last task: {last_task}"
                )
            logs.append(f"Current status: {_worker_status(worker)}")

        return JSONResponse({"logs": logs, "count": len(logs)})

    @router.post("/api/swarm/start")
    async def swarm_start() -> JSONResponse:
        """Start all workers."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        workers = [] if engine is None else engine.list_workers() if hasattr(engine, "list_workers") else list(getattr(engine, "_workers", {}).values())
        if not workers:
            return JSONResponse(
                {"status": "error", "message": "No workers registered — add workers first"},
                status_code=400,
            )
        if svc.is_started(enabled_only=True):
            return JSONResponse({"status": "ok", "message": "Swarm already started"})

        await engine.start_all()
        logger.info("[Swarm] Started, %d workers online", len(workers))
        return JSONResponse(
            {
                "status": "ok",
                "message": f"Swarm started — {len(workers)} worker(s) online",
                "worker_count": len(workers),
            }
        )

    @router.post("/api/swarm/stop")
    async def swarm_stop() -> JSONResponse:
        """Stop all workers."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        workers = [] if engine is None else engine.list_workers() if hasattr(engine, "list_workers") else list(getattr(engine, "_workers", {}).values())
        if not svc.is_started():
            return JSONResponse({"status": "ok", "message": "Swarm already stopped"})

        await engine.stop_all()
        logger.info("[Swarm] Stopped, %d workers offline", len(workers))
        return JSONResponse(
            {
                "status": "ok",
                "message": f"Swarm stopped — {len(workers)} worker(s) offline",
                "worker_count": len(workers),
            }
        )

    @router.post("/api/swarm/workers/{name}/start")
    async def worker_start(name: str) -> JSONResponse:
        """Start a single worker by name."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        if engine is not None and (reason := worker_refusal(name, engine=engine, lang=current_language())):
            return JSONResponse({"status": "error", "message": reason}, status_code=409)
        if engine is None or engine.get_worker(name) is None:
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' not found"},
                status_code=404,
            )
        ok = await engine.start_worker(name)
        if ok:
            return JSONResponse({"status": "ok", "message": f"Worker '{name}' started"})
        return JSONResponse(
            {"status": "error", "message": f"Failed to start worker '{name}'"},
            status_code=500,
        )

    @router.post("/api/swarm/workers/{name}/stop")
    async def worker_stop(name: str) -> JSONResponse:
        """Stop a single worker by name."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        if engine is None or engine.get_worker(name) is None:
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' not found"},
                status_code=404,
            )
        ok = await engine.stop_worker(name)
        if ok:
            return JSONResponse({"status": "ok", "message": f"Worker '{name}' stopped"})
        return JSONResponse(
            {"status": "error", "message": f"Failed to stop worker '{name}'"},
            status_code=500,
        )

    @router.get("/api/swarm/circuit-breakers")
    async def swarm_circuit_breakers() -> JSONResponse:
        """Return circuit breaker status for all workers."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        if not svc.has_swarm_core() or engine is None:
            return JSONResponse({"breakers": {}, "count": 0})
        breakers = engine.get_all_circuit_breaker_status()
        return JSONResponse({"breakers": breakers, "count": len(breakers)})

    @router.get("/api/swarm/workers/{name}/circuit-breaker")
    async def swarm_worker_circuit_breaker(name: str) -> JSONResponse:
        """Return circuit breaker status for a single worker."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        if not svc.has_swarm_core() or engine is None:
            return JSONResponse(
                {"status": "error", "message": "Swarm core is not available"},
                status_code=503,
            )
        if engine.get_worker(name) is None:
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' not found"},
                status_code=404,
            )
        breaker_status = engine.get_circuit_breaker_status(name)
        return JSONResponse({"worker": name, "circuit_breaker": breaker_status})

    @router.post("/api/swarm/workers/{name}/circuit-breaker/reset")
    async def swarm_reset_circuit_breaker(name: str) -> JSONResponse:
        """Manually reset a worker's circuit breaker to closed state."""
        svc = get_swarm_service()
        engine = svc._get_engine()
        if not svc.has_swarm_core() or engine is None:
            return JSONResponse(
                {"status": "error", "message": "Swarm core is not available"},
                status_code=503,
            )
        if engine.get_worker(name) is None:
            return JSONResponse(
                {"status": "error", "message": f"Worker '{name}' not found"},
                status_code=404,
            )
        # A shared breaker is written to the settings store: off the loop.
        breaker = await asyncio.to_thread(engine.reset_circuit_breaker, name)
        logger.info("[Swarm] Circuit breaker reset for worker '%s'", name)
        return JSONResponse({
            "status": "ok",
            "message": f"Circuit breaker reset for worker '{name}'",
            "worker": name,
            "circuit_breaker": breaker.to_dict() if hasattr(breaker, "to_dict") else str(breaker),
        })

#: The provider a worker gets when the payload names none. Unchanged; what
#: changed is that the MODEL is now derived from it instead of being pinned
#: separately, so the two can never disagree.
_DEFAULT_WORKER_PROVIDER = "deepseek"


def _default_model_for_provider(provider: str) -> str:
    """That provider's own default model, or "" when we do not know it: its
    row's (a Google row calls in one region, which serves other models)."""
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.model_registry import get_model_registry
    from kazma_core.providers import default_model_for_row

    try:
        row = get_model_registry().get_provider(provider)
    except store_errors():  # no registry yet: the preset's default
        row = None
    return default_model_for_row(row, provider)


def _build_worker_config(payload: dict[str, Any]) -> Any:
    """Create a WorkerConfig from a UI payload."""
    try:
        from kazma_core.swarm import WorkerConfig
    except ImportError:
        return payload

    worker_type = {"in-process": "in_process", "telegram": "telegram_bot"}.get(
        payload.get("type", "in-process"),
        "in_process",
    )
    # Build capabilities from the payload so workers are routable
    from kazma_core.swarm.config import WorkerCapabilities

    capabilities = WorkerCapabilities.from_dict(
        payload.get("capabilities") or {"role": payload.get("role") or ""})

    _provider = str(payload.get("provider") or _DEFAULT_WORKER_PROVIDER)

    return WorkerConfig(
        name=(payload.get("name") or "").strip(),
        type=worker_type,
        # The model FOLLOWS the provider rather than being pinned to one
        # vendor's. `model="deepseek-chat"` as a flat default beside
        # `provider="deepseek"` happened to agree, but nothing held them
        # together: changing one default left a worker reporting a model its
        # provider does not serve.
        model=(payload.get("model") or _default_model_for_provider(_provider)),
        provider=_provider,
        role=payload.get("role", ""),
        system_prompt=payload.get("system_prompt", ""),
        capabilities=capabilities,
    )
