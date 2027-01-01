"""Research stack readiness probe (industry preflight).

Call before a deep run (or from ``GET /api/research/ready``) so operators
see *why* search/fetch may fail instead of a multi-minute opaque hang.
"""

from __future__ import annotations

import logging
import os
from typing import Any

__all__ = ["research_readiness", "format_readiness_message"]

logger = logging.getLogger(__name__)


def _worker_checks(capacity):
    from kazma_core.web_acquire import dns_worker, parser, search_http

    def admission(pool):
        limits = capacity[pool]
        return (f"{limits['capacity']} owned workers / {limits['queue_limit']} queued / "
                f"{limits['wait_seconds']:g}s admission")

    definitions = (
        ('dns', 'acquisition_dns',
         f"DNS validation: {admission('dns')}; {dns_worker._TIMEOUT:g}s deadline / "
         f"{dns_worker._MEMORY / 1024**2:g}MiB memory / {dns_worker._OUTPUT / 1024:g}KiB output."),
        ('parsers', 'acquisition_parsers',
         f"HTML parsing: {admission('parsers')}; {parser._TIMEOUT:g}s deadline / "
         f"{parser._MEMORY / 1024**2:g}MiB memory / {parser._INPUT / 1024**2:g}MiB input / "
         f"{parser._OUTPUT / 1024**2:g}MiB output."),
        ('acquisitions', 'acquisition_search',
         f"Owned search: 90s backend chain / at most {search_http._TIMEOUT:g}s per child; "
         f"HTTP workers {search_http._MEMORY / 1024**2:g}MiB memory / {search_http._BODY / 1024**2:g}MiB response / "
         f"{search_http._OUTPUT / 1024:g}KiB receipt; no ambient proxy."),
    )
    return [{'id': ident, 'ok': not capacity[pool]['quarantined'],
        'level': 'error' if capacity[pool]['quarantined'] else 'info',
        'message': f"{pool} capacity quarantined after uncertain cleanup: {capacity[pool]['quarantined']}; check cleanup logs."
            if capacity[pool]['quarantined'] else message} for pool, ident, message in definitions]


def _accounting_check(policy, job_id, space, within):
    from kazma_core.web_acquire import accounting, credits
    from kazma_core.web_acquire.result import AcquisitionError

    try:
        # An operator switching back to local-only must still be able to inspect
        # an earlier remote job. This reads cached evidence without granting egress.
        evidence = None
        if space:
            evidence = accounting.space_snapshot(space, within, job_id)
        elif policy.mode != 'local_only' or job_id:
            evidence = accounting.snapshot(job_id)
            evidence['provider_balances'] = credits.snapshot()
        return evidence, {'id': 'acquisition_accounting', 'ok': True, 'level': 'warn',
            'message': 'Remote requests require durable job/UTC-day reservations; failures and unknown outcomes consume allowance. '
                       'Provider balances are cached separately; per-request charges are unknown. Reservations are request upper bounds, not financial spend caps.'}
    except AcquisitionError as exc:
        return None, {'id': 'acquisition_accounting', 'ok': False, 'level': 'error', 'message': str(exc)}


def _acquisition_status(policy, allowances, durable_jobs, capacity, space):
    usage = allowances['provider_usage'] if allowances else None
    if space:
        return {"scope": "space", "mode": policy.mode, "allowances": allowances, "crawl_jobs": durable_jobs,
                "remote_providers": sorted(p for p in policy.providers if policy.permits(p)),
                "usage_available": bool(usage), "usage": usage}
    return {"mode": policy.mode, "allowances": allowances, "crawl_jobs": durable_jobs,
            "resources": capacity,
            "remote_providers": sorted(policy.providers) if policy.mode != "local_only" else [],
            "usage_available": bool(usage), "usage": usage,
            "credits_available": bool(allowances and any(row['fresh'] for row in allowances['provider_balances'])),
            "credits": None}


#: What another space's job answers: the words an unknown one is given.
UNKNOWN_JOB = 'Retained acquisition job was not found; check its ID or retention.'


def research_readiness(*, probe_search: bool = False, job_id: str | None = None,
                       within: frozenset[str] | set[str] | None = None) -> dict[str, Any]:
    """Return a structured readiness report for deep research.

    Args:
        probe_search: When explicitly True, run a tiny live search (network).
            Default False keeps status, health and pipeline preflight local.
            Environment variables never override an explicit cached read.
        within: The ids of the crawl-journal jobs the caller may see
            (``crawl_jobs.jobs_here()``): the report lists only those, and
            any other *job_id* is refused as an unknown job before its seed,
            pages, policy or usage is read. None reads every job: the
            install's own work, which its caller declares
            (``tests/test_crawl_jobs_by_space.py``). Until 2026-12 nothing
            was filtered, and a member read another space's jobs here.
    """
    from kazma_core.diagnostic_scope import read_only_diagnostic

    if job_id and within is not None and job_id not in within:
        from kazma_core.web_acquire.result import AcquisitionError, FetchErrorCode

        raise AcquisitionError(FetchErrorCode.INVALID_URL, UNKNOWN_JOB)
    if probe_search is True:
        return _research_readiness(probe_search=True, job_id=job_id, within=within)
    with read_only_diagnostic('cached research readiness'):
        return _research_readiness(probe_search=False, job_id=job_id, within=within)


def _research_readiness(*, probe_search, job_id, within):
    checks: list[dict[str, Any]] = []
    ok = True
    from kazma_core.web_acquire.policy import AcquisitionPolicyError, acquisition_policy

    try:
        policy = acquisition_policy()
    except AcquisitionPolicyError as exc:
        return {"ok": False, "ready": False,
                "checks": [{"id": "acquisition_policy", "ok": False, "level": "error", "message": str(exc)}],
                "hints": [str(exc)]}
    checks.append({"id": "acquisition_policy", "ok": True, "level": "info",
                   "message": f"Page acquisition: {policy.mode}; allowed remote providers: {', '.join(sorted(policy.providers)) if policy.mode != 'local_only' else 'none'}"})
    from kazma_core.web_acquire.origins import origin_scheduler
    from kazma_core.web_acquire.research_runtime import _DEADLINE_SECONDS
    from kazma_core.web_acquire.resources import resource_snapshot

    origins = origin_scheduler().snapshot()
    from kazma_core.web_acquire.browser_isolation import capability
    isolation = capability()
    checks.append({'id': 'browser_network_isolation', 'ok': isolation['mode'] == 'required',
        'level': 'info' if isolation['mode'] == 'required' else 'warning',
        'message': ('Strict OS network isolation is required; unsupported hosts refuse browser launch. HTTP extraction remains available.'
                    if isolation['mode'] == 'required' else isolation['compatibility_warning'])})
    checks.append({'id': 'origin_scheduler', 'ok': True, 'level': 'info',
                   'message': f"HTTP origins: {origins['active']} active origin reservations, {origins['waiting']} waiting, "
                              f"{origins['cooling']} cooling; at most {origins['per_origin_active_limit']} requests "
                              f"and {origins['per_origin_queue_limit']} waiters per origin ({origins['scope']})."})
    capacity = resource_snapshot()
    checks.append({'id': 'research_capacity', 'ok': True, 'level': 'info',
        'message': f"Research admission in this process: {capacity['research']['active']}/"
                   f"{capacity['research']['capacity']} active pipelines, {capacity['research_sessions']['active']}/"
                   f"{capacity['research_sessions']['capacity']} background sessions; no waiting queue. "
                   f"Pipeline scope is frozen; the cooperative execution deadline is {_DEADLINE_SECONDS / 60:g} minutes. "
                   "This does not establish durable pipeline recovery or native filesystem deadlines."})
    quarantined = capacity["browsers"]["quarantined"]
    checks.append({"id": "acquisition_capacity", "ok": not quarantined,
                   "level": "error" if quarantined else "info",
                   "message": (f"Local browser capacity quarantined after incomplete cleanup: {quarantined}. Check cleanup logs."
                               if quarantined else
                               f"Local admission limits active: {capacity['browsers']['capacity']} browser jobs, "
                               f"{capacity['acquisitions']['capacity']} acquisitions plus "
                               f"{capacity['browser_owner_acquisitions']['capacity']} reserved for browser owners; "
                               "queues and admission waits are bounded.")})
    if quarantined:
        ok = False
    worker_checks = _worker_checks(capacity)
    checks.extend(worker_checks)
    if any(not check['ok'] for check in worker_checks):
        ok = False
    from kazma_core.web_acquire.crawl_jobs import _MAX_ACTIVE, _MAX_BYTES, _MAX_JOBS, inspect_jobs, projection
    from kazma_core.web_acquire.result import AcquisitionError

    durable_jobs = None
    try:
        durable_jobs = projection(job_id, within=within) if job_id else inspect_jobs(within=within)
        checks.append({'id': 'durable_crawls', 'ok': True, 'level': 'info',
            'message': (
                f'KB and crawl_site frontiers/outcomes persist before acquisition; {_MAX_ACTIVE} active jobs, '
                f'{_MAX_JOBS} retained, {_MAX_BYTES // 1024**2}MiB registry cap. '
                'Interrupted work resumes explicitly; uncertain effects are not replayed. '
                'Research pipelines remain separate.'
            )})
    except AcquisitionError as exc:
        checks.append({'id': 'durable_crawls', 'ok': False, 'level': 'error', 'message': str(exc)})
        ok = False

    # ── Search backends ─────────────────────────────────────────────
    searx_url = (os.environ.get("KAZMA_SEARXNG_URL") or "").strip()
    try:
        from kazma_core.config_store import get_config_store

        cfg = get_config_store().get("search.searxng_url")
        if cfg and str(cfg).strip():
            searx_url = searx_url or str(cfg).strip()
    except Exception:
        pass

    checks.append(
        {
            "id": "searxng_configured",
            "ok": bool(searx_url),
            "level": "info" if searx_url else "warn",
            "message": (
                "SearXNG URL configured"
                if searx_url
                else "No SearXNG URL configured. Search also tries local SearXNG addresses, Bing and Wikipedia."
            ),
        }
    )

    # Every backend that can run uses the same HTTP worker. This is a
    # local check only. The optional live probe tests whether search answers.
    from kazma_core.web_acquire import search_http

    search_path = callable(getattr(search_http, "run_http_search", None))
    checks.append(
        {
            "id": "search_path",
            "ok": search_path,
            "level": "info" if search_path else "error",
            "message": (
                "Built-in HTTP search is installed"
                if search_path
                else "Built-in HTTP search is unavailable. Check the Kazma installation."
            ),
        }
    )
    if not search_path:
        ok = False

    # ── Proxy ───────────────────────────────────────────────────────
    from kazma_core.proxy.client import get_active_proxy_url
    from kazma_core.proxy.config import proxy_config_scope, proxy_value
    from kazma_core.web_acquire.result import AcquisitionError

    try:
        proxy_name, proxy_on = 'none', False
        if policy.permits('proxy'):
            with proxy_config_scope():
                proxy_on = bool(get_active_proxy_url())
                proxy_name = proxy_value('provider', 'none')
    except AcquisitionError as exc:
        ok = False
        checks.append({'id': 'proxy', 'ok': False, 'level': 'error', 'message': str(exc)})
    else:
        checks.append({'id': 'proxy', 'ok': True, 'level': 'info',
                       'message': f'Proxy Provider active: {proxy_name}' if proxy_on
                       else 'Proxy Provider off (direct scrape)'})

    # ── Optional hard-page backends ─────────────────────────────────
    firecrawl = policy.permits("firecrawl") and bool((os.environ.get("KAZMA_FIRECRAWL_API_KEY") or "").strip())
    jina = policy.permits("jina") and (os.environ.get("KAZMA_JINA_READER") or "").strip().lower() not in (
        "0",
        "false",
        "off",
        "no",
    )
    from kazma_core.tools.web_search import tavily_key

    tavily = policy.permits("tavily") and bool(tavily_key())
    checks.append({"id": "second_search", "ok": True, "level": "info",
                   "message": "Tavily search after SearXNG: " + ("on" if tavily else "off")})
    checks.append(
        {
            "id": "hard_page_backends",
            "ok": True,
            "level": "info",
            "message": (
                f"Firecrawl={'on' if firecrawl else 'off'}; "
                f"Jina recovery={'allowed' if jina else 'disabled'}"
            ),
        }
    )

    from kazma_core.web_acquire.accounting import status_space

    space = status_space(within)
    allowances, allowance_check = _accounting_check(policy, job_id, space, within)
    checks.append(allowance_check)
    ok = ok and allowance_check['ok']

    # ── Optional live micro-search ──────────────────────────────────
    search_note = "live probe skipped (request probe_search=True explicitly)"
    search_live_ok = None
    if probe_search is True:
        try:
            import asyncio

            from kazma_core.eventloop import run_coroutine_sync
            from kazma_core.web_acquire import search as web_search

            async def _probe() -> Any:
                return await web_search("kazma research readiness", max_results=2)

            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop and loop.is_running():
                # Sync caller inside async — skip to avoid deadlock
                search_note = "live probe skipped (async loop running)"
            else:
                sr = run_coroutine_sync(_probe(), name="kazma-research-probe")
                search_live_ok = bool(sr.ok and (sr.urls or sr.markdown))
                search_note = (
                    f"live search ok ({len(sr.urls or [])} urls)"
                    if search_live_ok
                    else f"live search weak: {sr.error or 'empty'}"
                )
                if not search_live_ok:
                    ok = False
        except Exception as exc:
            search_live_ok = False
            search_note = f"live search failed: {type(exc).__name__}: {exc}"[:200]
            ok = False
        checks.append(
            {
                "id": "search_live",
                "ok": bool(search_live_ok),
                "level": "error" if search_live_ok is False else "info",
                "message": search_note,
            }
        )
    else:
        checks.append(
            {
                "id": "search_live",
                "ok": True,
                "level": "info",
                "message": search_note,
            }
        )

    if space:
        # Keep service availability, including quarantine failures, without
        # live process counts or details of the install's configuration.
        for check in checks:
            if check["id"] not in {"searxng_configured", "search_path", "second_search", "hard_page_backends"}:
                check["message"] = check["id"] + (" OK" if check["ok"] else " unavailable")

    return {
        "ok": ok,
        "ready": ok,
        "checks": checks,
        "hints": _hints(checks),
        "acquisition": _acquisition_status(policy, allowances, durable_jobs, capacity, space),
    }


def _hints(checks: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    by_id = {c["id"]: c for c in checks}
    if not by_id.get("searxng_configured", {}).get("ok"):
        out.append(
            "For production research, run SearXNG "
            "(docker compose --profile search) and set KAZMA_SEARXNG_URL"
        )
    live = by_id.get("search_live")
    if live and live.get("ok") is False:
        out.append(
            "Search returned no results — check network, proxy, or SearXNG JSON format"
        )
    if not by_id.get("search_path", {}).get("ok", True):
        out.append("Check the Kazma installation for the built-in HTTP search worker")
    return out


def format_readiness_message(report: dict[str, Any]) -> str:
    """One-line status for progress logs / Telegram."""
    if report.get("ready"):
        return "Research stack ready"
    hints = report.get("hints") or []
    errs = [
        c.get("message")
        for c in (report.get("checks") or [])
        if c.get("level") == "error"
    ]
    parts = errs or hints or ["Research stack not fully ready"]
    return str(parts[0])[:200]
