"""Known vulnerabilities in the packages Kazma runs on, from OSV.

The scanner this replaces asked OSV about the lowest version a requirement
allowed (``httpx>=0.27`` was asked as ``0.27``, an unpinned name as ``0``),
so every advisory ever published against a package counted: the live
security report said "202 vulnerable dependencies" across 35 requirements
(2026-10-02). A network failure returned "none", which made a scan that
never ran look clean, and answers were cached forever. Its multi-source
sibling (GitHub advisories asked without a version, NVD, a scan-history
database, a ``gh issue create`` helper) was reached by nothing.

What runs is what is installed. :func:`_installed_packages` reads the
environment's distributions, and :func:`_audit_packages` asks OSV about those
exact versions (``/v1/querybatch``, then each advisory's summary and fixed
version). A failure to ask raises :class:`DependencyQueryError`: a package
that was not asked about is never reported clean.

:func:`scan_skill_manifests` checks installed skills: a
credential written into a manifest, MCP settings that hand a server the
host, and the installed versions of a skill's ``requirements.txt``.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.metadata
import importlib.util
import logging
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from kazma_skills.native_loader import MANIFEST_NAME

from kazma_core.http_tls import shared_ssl_context
from kazma_core.security.secret_scan import find_credentials

__all__ = [
    "DependencyQueryError",
    "DependencyReport",
    "OSV_QUERYBATCH_URL",
    "OSV_VULN_URL",
    "REVIEWED_ADVISORIES",
    "ReviewedAdvisory",
    "SkillScanResult",
    "Vulnerability",
    "audit_installed",
    "review_of",
    "scan_skill_manifests",
]

logger = logging.getLogger(__name__)

OSV_QUERYBATCH_URL = "https://api.osv.dev/v1/querybatch"
OSV_VULN_URL = "https://api.osv.dev/v1/vulns/{id}"

#: Queries per batch request (OSV accepts up to 1,000).
_BATCH_SIZE = 500
#: Advisories whose details (summary, fixed version) are fetched, at most.
_MAX_DETAILS = 200
_DETAIL_CONCURRENCY = 8
_TIMEOUT_S = 30.0


class DependencyQueryError(RuntimeError):
    """OSV could not be asked, so nothing is known about the packages."""


@dataclass(frozen=True)
class Vulnerability:
    """One advisory that affects one installed package version."""

    package: str
    version: str
    vuln_id: str
    summary: str = ""
    fixed_version: str | None = None
    aliases: tuple[str, ...] = ()
    checked_pin: str = ""
    safe: str = ""


@dataclass(frozen=True)
class ReviewedAdvisory:
    """An advisory read against how Kazma uses the package, and found out of reach."""

    package: str
    why: str
    #: What product code would contain if the advisory became reachable;
    #: ``tests/test_dependency_scanner.py`` fails when it appears.
    reachable_if: str
    #: What must hold in this install for the review to count (None: always).
    holds: Callable[[], bool] | None = None


def _meteorjson_answers_orjson() -> bool:
    """Whether ``import orjson`` gives meteorjson here (meteorjson-orjson's
    import hook), whatever orjson an older install or pip left on disk."""
    try:
        spec = importlib.util.find_spec("orjson")
    except (ImportError, ValueError):
        return False
    return spec is not None and (spec.name == "meteorjson" or "_meteorjson_orjson" in (spec.origin or ""))


_CHROMA_SERVER = r"chromadb\.(?:Async)?HttpClient|chromadb\.server|chromadb\.app\b|\bchroma run\b"

#: Advisories with no fixed release yet that cannot be reached through
#: Kazma's use of the package (2026-10-02). Kazma's own report lists them as
#: reviewed, never as clean; a hub skill's scan does not apply them (its
#: code is not Kazma's). Re-read an entry when the package's use changes.
REVIEWED_ADVISORIES: dict[str, ReviewedAdvisory] = {
    "GHSA-36p7-vc44-83pf": ReviewedAdvisory(
        "chromadb",
        "code injection through a Chroma server's collection API; Kazma embeds Chroma "
        "in its own process and runs no Chroma server",
        _CHROMA_SERVER),
    "GHSA-f4j7-r4q5-qw2c": ReviewedAdvisory(
        "chromadb",
        "pre-authentication code injection through a Chroma server's collection API; "
        "no Chroma server runs",
        _CHROMA_SERVER),
    "GHSA-2wm9-hf6c-p5cr": ReviewedAdvisory(
        "chromadb", "a Chroma server's tenant authorization; no Chroma server runs", _CHROMA_SERVER),
    "GHSA-xph7-9rjv-w5fr": ReviewedAdvisory(
        "chromadb", "a Chroma server's SimpleRBACAuthorizationProvider; no Chroma server runs",
        _CHROMA_SERVER),
    "GHSA-4j2p-28q2-5m79": ReviewedAdvisory(
        "accelerate",
        "loading a sharded checkpoint whose index names other paths; Kazma never calls "
        "load_checkpoint_in_model or load_checkpoint_and_dispatch",
        r"load_checkpoint_in_model|load_checkpoint_and_dispatch"),
    # 2026-12-22: 13.0.0 is the newest release and has no fix yet.
    "GHSA-rr9w-vmjp-9cg9": ReviewedAdvisory(
        "pillow",
        "a crash when ImageMath divides a crafted 32-bit picture by -1; Kazma never uses ImageMath",
        r"ImageMath"),
    # 2026-12-22: no orjson release has a fix. An update never removes a
    # package, so an older install keeps orjson on disk, unused.
    **{vuln_id: ReviewedAdvisory(
        "orjson", f"{what}; meteorjson, which fixes it, answers every import of orjson",
        r"(?m)^\s*+(?:import|from)\s++orjson\b", _meteorjson_answers_orjson)
       for vuln_id, what in (
           ("GHSA-x24x-6cph-g679", "a write past the output buffer when nested arrays close"),
           ("GHSA-8w9h-qcf8-jg86", "one object key read as another after a hash collision"),
           ("GHSA-xx49-6mph-j9xm", "a read of freed memory from a released memoryview"),
       )},
}


def review_of(vuln: Vulnerability) -> ReviewedAdvisory | None:
    """The review that covers *vuln* (by its id or an alias), if there is one."""
    for vuln_id in (vuln.vuln_id, *vuln.aliases):
        review = REVIEWED_ADVISORIES.get(vuln_id)
        if review and review.package == vuln.package and (review.holds is None or review.holds()):
            return review
    return None


@dataclass
class DependencyReport:
    """The packages asked about and the advisories that affect them."""

    total: int
    vulnerabilities: list[Vulnerability] = field(default_factory=list)
    #: The version OSV was asked about, per package. One missing here is not known to be clean.
    asked: dict[str, str] = field(default_factory=dict)

    @property
    def open_vulnerabilities(self) -> list[Vulnerability]:
        """The advisories no review covers."""
        return [v for v in self.vulnerabilities if review_of(v) is None]

    @property
    def vulnerable_packages(self) -> list[str]:
        return sorted({f"{v.package} {v.version}" for v in self.open_vulnerabilities})

    def upgrades(self) -> dict[str, tuple[str | None, int]]:
        """Per ``"name version"`` with an open advisory: the release that fixes
        every one with a fix (the highest), and how many have none."""
        out: dict[str, tuple[str | None, int]] = {}
        for v in self.open_vulnerabilities:
            key = f"{v.package} {v.version}"
            best, unfixed = out.get(key, (None, 0))
            if v.fixed_version is None:
                unfixed += 1
            elif best is None or _version_key(v.fixed_version) > _version_key(best):
                best = v.fixed_version
            out[key] = (best, unfixed)
        return out


@dataclass
class SkillScanResult:
    """What a scan found in one installed skill."""

    skill_name: str
    skill_path: str
    issues: list[str] = field(default_factory=list)
    vulnerabilities: list[Vulnerability] = field(default_factory=list)
    not_checked: list[str] = field(default_factory=list)
    enabled: bool | None = None


def _canonical_name(name: str) -> str:
    """A distribution name as PyPI and OSV compare it (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def _installed_packages() -> list[tuple[str, str]]:
    """``(name, version)`` of every distribution in this environment.

    The first distribution of a name on ``sys.path`` wins, as it does for
    ``import``. A local version label (``2.5.1+cpu``) is dropped: OSV knows
    the public release.
    """
    found: dict[str, str] = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata["Name"] if dist.metadata else None
        if not name or not dist.version:
            continue
        found.setdefault(_canonical_name(name), dist.version.split("+", 1)[0])
    return sorted(found.items())


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=_TIMEOUT_S, verify=shared_ssl_context())


async def _post_batch(client: httpx.AsyncClient, queries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        resp = await client.post(OSV_QUERYBATCH_URL, json={"queries": queries})
        resp.raise_for_status()
        results = resp.json().get("results")
    except (httpx.HTTPError, ValueError) as exc:
        raise DependencyQueryError(f"OSV could not be asked: {exc}") from exc
    if not isinstance(results, list) or len(results) != len(queries):
        raise DependencyQueryError("OSV answered a batch with the wrong number of results")
    return results


async def _advisory_ids(
    client: httpx.AsyncClient, packages: list[tuple[str, str]],
) -> dict[tuple[str, str], list[str]]:
    """Every advisory id OSV lists for each ``(name, version)``, all pages."""
    ids: dict[tuple[str, str], list[str]] = {pkg: [] for pkg in packages}
    pending: list[tuple[tuple[str, str], str | None]] = [(pkg, None) for pkg in packages]
    while pending:
        batch, pending = pending[:_BATCH_SIZE], pending[_BATCH_SIZE:]
        queries = []
        for (name, version), token in batch:
            query: dict[str, Any] = {"package": {"name": name, "ecosystem": "PyPI"}, "version": version}
            if token:
                query["page_token"] = token
            queries.append(query)
        for (pkg, _token), result in zip(batch, await _post_batch(client, queries), strict=True):
            for vuln in result.get("vulns") or ():
                if vuln.get("id"):
                    ids[pkg].append(str(vuln["id"]))
            if result.get("next_page_token"):
                pending.append((pkg, str(result["next_page_token"])))
    return ids


def _fixed_version(advisory: dict[str, Any], package: str) -> str | None:
    """The first version that fixes *advisory* for *package*, if OSV says."""
    for affected in advisory.get("affected") or ():
        pkg = affected.get("package") or {}
        if _canonical_name(str(pkg.get("name", ""))) != package:
            continue
        for rng in affected.get("ranges") or ():
            for event in rng.get("events") or ():
                if event.get("fixed"):
                    return str(event["fixed"])
    return None


async def _details(client: httpx.AsyncClient, vuln_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Each advisory's record; one that cannot be fetched is left out (its id still counts)."""
    gate = asyncio.Semaphore(_DETAIL_CONCURRENCY)

    async def fetch(vuln_id: str) -> tuple[str, dict[str, Any] | None]:
        async with gate:
            try:
                resp = await client.get(OSV_VULN_URL.format(id=vuln_id))
                resp.raise_for_status()
                return vuln_id, resp.json()
            except (httpx.HTTPError, ValueError):
                logger.info("[security] OSV advisory %s could not be read; reported by id", vuln_id)
                return vuln_id, None

    pairs = await asyncio.gather(*(fetch(v) for v in vuln_ids[:_MAX_DETAILS]))
    return {vuln_id: record for vuln_id, record in pairs if record}


@functools.lru_cache(maxsize=2)
def _pins(path: Path, mtime: int) -> dict[str, str]:
    from packaging.markers import Marker
    from packaging.version import Version

    return {_canonical_name(row["name"]): str(Version(row["version"]))
            for row in tomllib.loads(path.read_text(encoding="utf8"))["package"]
            if not (markers := row.get("resolution-markers")) or any(Marker(m).evaluate() for m in markers)}


@functools.lru_cache(maxsize=2)
def _warn_lock(root) -> None:
    logger.warning("[advisories] cannot read uv.lock")


def locked_versions() -> dict[str, str] | None:
    from kazma_core.paths import installed_project_root

    root = installed_project_root()
    try:
        if root:
            path = root / "uv.lock"
            return _pins(path, path.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, TypeError):
        logger.debug("[advisories] lock read failed", exc_info=True)
    return _warn_lock(root)


async def _audit_packages(
    packages: list[tuple[str, str]], *, client: httpx.AsyncClient | None = None, pins: dict[str, str] | None = None,
) -> DependencyReport:
    """The OSV advisories affecting exactly these ``(name, version)`` pairs.

    Raises :class:`DependencyQueryError` when OSV cannot be asked.
    """
    packages = sorted({(_canonical_name(n), v) for n, v in packages if n and v})
    if not packages:
        return DependencyReport(total=0)
    own = client is None
    http = client or _client()
    try:
        pins = pins or {}
        candidates = [(n, pins[n]) for n, v in packages if n in pins and pins[n] != v]
        answers = await _advisory_ids(http, packages + candidates)
        ids = {pkg: answers[pkg] for pkg in packages}
        unique = sorted({i for found in ids.values() for i in found})
        records = await _details(http, unique) if unique else {}
    finally:
        if own:
            await http.aclose()
    vulns = []
    for (name, version), found in ids.items():
        for group in _same_advisories(sorted(set(found)), records):
            vuln_id = min(group, key=_id_preference)
            record = records.get(vuln_id) or next((records[i] for i in group if i in records), {})
            fixes = [f for f in (_fixed_version(records.get(i) or {}, name) for i in group) if f]
            pin = pins.get(name, "")
            aliases = {alias for i in group for alias in records.get(i, {}).get("aliases") or ()}
            clear = pin and not (set(group) | aliases).intersection(answers[name, pin])
            vulns.append(Vulnerability(
                checked_pin=pin, safe=pin if clear else "",
                package=name,
                version=version,
                vuln_id=vuln_id,
                summary=str(record.get("summary") or "")[:300],
                fixed_version=max(fixes, key=_version_key) if fixes else None,
                aliases=tuple(sorted(set(group) - {vuln_id})),
            ))
    return DependencyReport(total=len(packages), vulnerabilities=vulns, asked=dict(packages))


def _same_advisories(ids: list[str], records: dict[str, dict[str, Any]]) -> list[list[str]]:
    """*ids* grouped by advisory: OSV lists one issue under several ids
    (a GHSA and a PYSEC id name each other as aliases)."""
    parent = {i: i for i in ids}

    def root(i: str) -> str:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in ids:
        for alias in (records.get(i) or {}).get("aliases") or ():
            if alias in parent:
                parent[root(str(alias))] = root(i)
    groups: dict[str, list[str]] = {}
    for i in ids:
        groups.setdefault(root(i), []).append(i)
    return sorted(groups.values())


def _id_preference(vuln_id: str) -> tuple[int, str]:
    """The id a merged advisory is shown under: GHSA (it has a summary), then PYSEC."""
    return (0 if vuln_id.startswith("GHSA-") else 1 if vuln_id.startswith("PYSEC-") else 2, vuln_id)


def _version_key(version: str) -> tuple[tuple[int, int | str], ...]:
    """A sort key for release strings (``2.10.0`` after ``2.9.1``)."""
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in re.split(r"[.+-]", version))


async def audit_installed(*, client: httpx.AsyncClient | None = None) -> DependencyReport:
    """:func:`_audit_packages` over every installed distribution."""
    packages = await asyncio.to_thread(_installed_packages)
    return await _audit_packages(packages, client=client, pins=await asyncio.to_thread(locked_versions))


# ---------------------------------------------------------------------------
# Installed skills
# ---------------------------------------------------------------------------

_SKILL_FILES = (MANIFEST_NAME, "manifest.yaml", "manifest.yml", "SKILL.md")
#: A larger file is named as not checked, so one file cannot hold the whole scan.
_MAX_FILE_BYTES = 1024 * 1024

#: A ``command:`` whose program is a shell (``command: bash``,
#: ``command: ["/bin/sh", ...]``), and the flag that hands it a script.
# A path's folders are read possessively, and never past another "command:"
# key: that key is tried on its own and decides the same (its program ends
# the same run). Read past it, a manifest of back-to-back keys cost each key
# the rest of the file (4 s at 100,000 characters).
_SHELL_PROGRAM = re.compile(
    r"(?im)\bcommand\s*+:\s*+\[?\s*+[\"']?(?:(?:(?!\bcommand\s*:)[^\s\"'\],/\\])*+[/\\])*+"
    r"(?:sh|bash|zsh|dash|cmd|powershell|pwsh)(?:\.exe)?[\"']?(?=[\s,\]]|$)"
)
_SCRIPT_FLAG = re.compile(r"(?i)(?:^|[\s\"',\[])(?:-c|/c|-command)(?=[\s\"',\]]|$)")

#: Manifest settings that hand an MCP server more than a program needs.
_MANIFEST_FLAGS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)--privileged\b"), "asks for a privileged container"),
    (re.compile(r"(?i)\bnetwork(?:_mode)?\s*:\s*['\"]?host\b"), "shares the host network"),
    (re.compile(r"(?i)\bsudo\s"), "uses sudo"),
    (re.compile(r"(?i)\bchmod\s+(?:-R\s+)?777\b"), "makes files writable by everyone"),
    (re.compile(r"(?i)\bset[ug]id\b"), "sets a set-user-ID or set-group-ID bit"),
)


def _requirements(text: str, result: SkillScanResult) -> list[tuple[str, str]]:
    from packaging.requirements import InvalidRequirement, Requirement

    packages = []
    for number, line in enumerate(text.replace("\\\n", " " * 2).splitlines(), 1):
        # A locked file carries its hashes behind the package, as options.
        line = f" {line}".replace("\t", " ").split(" #", 1)[0].partition(" --")[0].strip()
        if not line:
            continue
        try:
            name = _canonical_name(Requirement(line).name)
        except InvalidRequirement:
            result.not_checked.append(f"requirements.txt line {number}: cannot identify package")
            continue
        version = _installed_version(name)
        if version:
            packages.append((name, version))
        else:
            result.not_checked.append(f"requirement {name}: installed version unknown")
    return packages


def _installed_version(name: str) -> str | None:
    try:
        return (importlib.metadata.version(name) or "").split("+", 1)[0].strip() or None
    except (importlib.metadata.PackageNotFoundError, OSError, ValueError):
        return None


def _manifest_issues(text: str) -> list[str]:
    issues = [
        f"line {f.line}: a {f.kind} is written in the manifest"
        for f in find_credentials(text, bare_values=True)
    ]
    if _SHELL_PROGRAM.search(text) and _SCRIPT_FLAG.search(text):
        issues.append("the manifest runs its command through a shell")
    issues.extend(f"the manifest {what}" for pattern, what in _MANIFEST_FLAGS if pattern.search(text))
    return issues


def _default_skills_dir() -> Path:
    from kazma_core.paths import installed_skills_dir

    return Path(installed_skills_dir())


#: A shell run with its script flag, options between them included (``sudo bash -lc``).
_SHELL_RUN = re.compile(
    r"(?i)(?<!\S)(?:[^\s/\\]*+[/\\])*+(?:sh|bash|zsh|dash|cmd|powershell|pwsh)(?:\.exe)?(?:\s++args\s*+:)?"
    r"(?:\s++[-/][\w:]++)*?\s++(?:-[a-z]{0,3}c|/c|-command)(?=[\s\"']|$)"
)
_SHELL_ALONE = re.compile(r"(?i)(?:[^\s/\\]*+[/\\])*+(?:sh|bash|zsh|dash|cmd|powershell|pwsh)(?:\.exe)?")
_COMMAND_KEY = re.compile(r"(?i)(?:- )?[\"']?command[\"']?\s*+:")
_ARGS_KEY = re.compile(r"(?i)(?:- |[\"']?args[\"']?\s*+:)\s*+")
#: The front matter's ``name:``. No YAML parser: a few hundred bytes of aliases hold one for minutes.
_SKILL_NAME = re.compile(r"(?m)^name[ \t]*+:[ \t]*+[\"']?([^\n\"'#]++)")


def _markdown_shell(text: str) -> bool:
    """A shell with its script flag, written as a command: in a code block, behind
    ``$ ``, alone in backticks, or as ``command:`` with its ``args:``. Prose never counts."""
    fenced = named = False
    for raw in text.replace("\\\n", " ").splitlines():
        line = raw.strip().removeprefix("> ")
        if line.startswith(("```", "~~~")):
            fenced, named = not fenced, False
            continue
        alone = line[:1] == line[-1:] == "`" and line.count("`") == 2
        prompt = line[:1] == "$" and line[1:2].isspace()
        indented = raw.startswith(("    ", "\t")) and _SHELL_ALONE.match(line)
        if (fenced or alone or prompt or indented) and _SHELL_RUN.search(line.strip("`")):
            return True
        if key := _COMMAND_KEY.match(line):
            value = re.sub(r"[\[\]{}\"',]", " ", line[key.end():]).strip()
            if _SHELL_RUN.match(value):
                return True
            named = bool(_SHELL_ALONE.fullmatch(value))
        elif named:
            key = _ARGS_KEY.match(line)
            words = [w.strip(" \t\"'[]") for w in line[key.end() if key else 0:].split(",")]
            if any(_SHELL_RUN.fullmatch(f"sh {w}") for w in words):
                return True
            named = bool(key) or line[:1] in ("[", "]", '"', "'")
    return False


def _scan_folder(folder: Path, result: SkillScanResult, native: bool) -> list[tuple[str, str]]:
    from kazma_core.agent_skills import discovery
    from kazma_core.config_availability import ConfigStoreUnavailableError
    from kazma_core.skills import switches

    files = {p.name: p for p in folder.iterdir()}
    manifests = [n for n in _SKILL_FILES if n in files]
    if not manifests:
        result.not_checked.append("no skill manifest or SKILL.md")
        return []
    if native:
        try:
            result.enabled = switches.is_skill_enabled(f"native:{folder.name}")
        except ConfigStoreUnavailableError:
            result.not_checked.append("cannot read skill switch")
    packages = []
    for name in [*manifests, "requirements.txt"]:
        path = files.get(name)
        if path is None:
            continue
        try:
            if path.is_symlink() or not path.is_file():
                result.not_checked.append(f"{name} is not a regular file")
                continue
            if path.stat().st_size > _MAX_FILE_BYTES:
                result.not_checked.append(f"{name} is larger than 1 MB")
                continue
            raw = path.read_bytes()
        except OSError:
            result.not_checked.append(f"cannot read {name}")
            continue
        text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
        if "\ufffd" in text:  # what can be read is still checked
            result.not_checked.append(f"cannot read all of {name}")
        if name == "requirements.txt":
            packages = _requirements(text, result)
        elif name == "SKILL.md":
            if _markdown_shell(text):
                result.issues.append("SKILL.md runs a command through a shell")
            if not native:
                front = text.partition("\n---")[0] if text.startswith("---") else ""
                named = _SKILL_NAME.search(front)
                result.enabled = discovery._is_enabled(named[1].strip() if named else folder.name)
        else:
            result.issues.extend(_manifest_issues(text))
    return packages


def _scan_folders(skills_dir: str | Path | None) -> list[tuple[SkillScanResult, list[tuple[str, str]]]]:
    from kazma_skills.native_loader import NativeSkillLoader

    from kazma_core.agent_skills import discovery
    from kazma_core.agent_skills.tools import _workspace_root
    from kazma_core.diagnostic_scope import read_only_diagnostic

    native = None
    if skills_dir is not None:
        roots = [Path(skills_dir).expanduser().absolute()]
    else:
        # Use the same path lookups as self-check, which leave absent roots absent.
        with read_only_diagnostic("kazma self-check skills"):
            native = NativeSkillLoader(registry=None).native_dir
            # The workspace too: the agent loads its skills from there.
            bases = discovery.skill_base_dirs(workspace_root=_workspace_root())
            roots = [_default_skills_dir(), native, *(p for _, p in bases)]
    rows = []
    for root in dict.fromkeys(roots):
        try:
            children = sorted(root.iterdir())
            folders = {p.parent for p in discovery._iter_skill_md_files(root)}
        except FileNotFoundError:
            continue
        except OSError:
            rows.append((SkillScanResult(root.name, str(root), not_checked=["cannot read folder"]), []))
            continue
        # A collection or a directory skipped by Agent discovery can also hold a Hub manifest.
        parents = {parent for folder in folders for parent in folder.parents}
        for child in children:
            if root == native and child.name.startswith("_"):
                continue
            try:
                candidate = child not in parents and child.name not in discovery._SKIP_DIR_NAMES
                if child.is_dir() and (candidate or any((child / n).exists() for n in _SKILL_FILES)):
                    folders.add(child)
            except OSError:
                rows.append((SkillScanResult(child.name, str(child), not_checked=["cannot read folder"]), []))
        for folder in sorted(folders):
            result = SkillScanResult(folder.name, str(folder))
            try:
                with read_only_diagnostic("installed skills"):
                    packages = _scan_folder(folder, result, root == native)
            except OSError:
                result.not_checked.append("cannot read folder")
                packages = []
            rows.append((result, packages))
    return rows


async def scan_skill_manifests(
    skills_dir: str | Path | None = None, *, client: httpx.AsyncClient | None = None,
) -> list[SkillScanResult]:
    """Every installed skill, including disabled skills and incomplete checks.

    Raises :class:`DependencyQueryError` when a skill's requirements could
    not be checked against OSV.
    """
    asked = await asyncio.to_thread(_scan_folders, skills_dir)
    wanted = sorted({pkg for _result, pkgs in asked for pkg in pkgs})
    if wanted:
        report = await _audit_packages(wanted, client=client)
        for result, pkgs in asked:
            mine = set(pkgs)
            result.vulnerabilities = [v for v in report.vulnerabilities if (v.package, v.version) in mine]
    return [result for result, _ in asked]
