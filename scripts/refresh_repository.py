"""Compile pending entries, refresh the repository snapshot and CI's test durations on a branch from main."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from datetime import date
from pathlib import Path
import tempfile
from tempfile import TemporaryDirectory

if __package__:
    from . import ci_delivery
    from . import ci_shards
    from . import generate_metrics as metrics
    from . import light_version_bump as release
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ci_delivery
    import ci_shards
    import generate_metrics as metrics
    import light_version_bump as release

ROOT = Path(__file__).resolve().parents[1]
LOG = "CHANGELOG.md"
PENDING = "changelog.d"
COMMAND = "python scripts/refresh_repository.py"
GUIDANCE = "Do not edit CHANGELOG.md directly. Add changelog.d/<short-slug>.md as described in CONTRIBUTING.md."
AREAS = {"Memory", "Chat", "Chat apps", "Spaces", "Documents", "Research", "Swarm",
         "Security", "Install", "Web UI", "Developer"}
MONTHS = "January February March April May June July August September October November December".split()
HEADING = re.compile(r"## \S.* \((\d{4}-\d{2}-\d{2})\)")


#: What a pending entry looks like, as every refusal shows it.
SHAPE = f"""A pending entry is:

    ## What changed (YYYY-MM-DD)

    **Area** · One sentence.

    Details.

Area is one of {", ".join(sorted(AREAS))}. One heading, no month divider."""


def parse_entry(name: str, text: str) -> tuple[date, str]:
    """The entry's day and heading. A refusal names the line and what it must be."""
    if not re.fullmatch(r"changelog\.d/[a-z0-9]+(?:-[a-z0-9]+)*\.md", name):
        raise ValueError(f"Invalid fragment path {name!r}. {GUIDANCE}")
    numbered = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]

    def refuse(at: int, line: str, expected: str) -> ValueError:
        return ValueError(f"{name}:{at}: expected {expected}, found {line[:120]!r}\n{SHAPE}")

    if not numbered:
        raise refuse(1, "", "'## What changed (YYYY-MM-DD)'")
    (at, first), *rest = numbered
    heading = HEADING.fullmatch(first)
    if not heading:
        raise refuse(at, first, "'## What changed (YYYY-MM-DD)'")
    try:
        day = date.fromisoformat(heading[1])
    except ValueError as exc:
        raise refuse(at, first, "a date that exists") from exc
    for n, line in rest:
        if re.match(r"^ {0,3}#{1,2}(?:\s|$)", line) or month_key(line):
            raise refuse(n, line, "no second heading or month divider")
    if not rest:
        raise refuse(at + 1, "", "'**Area** · One sentence.'")
    (at, summary), *details = rest
    area, _, sentence = summary.partition("** · ")
    if not area.startswith("**") or area[2:] not in AREAS or not sentence.strip():
        raise refuse(at, summary, "'**Area** · One sentence.'")
    if not details:
        raise refuse(at + 1, "", "details after the sentence")
    return day, first


def month_key(line: str) -> tuple[int, int] | None:
    divider = re.fullmatch(r"\*\*([A-Za-z]+) (\d{4})\*\*", line)
    if divider and divider[1] in MONTHS:
        return int(divider[2]), MONTHS.index(divider[1]) + 1
    return None


def compile_entries(body: str, fragments: dict[str, str]) -> str:
    """Insert entries without reformatting any old section or release preamble."""
    if not body.startswith("# CHANGELOG\n"):
        raise ValueError("Missing CHANGELOG.md title")
    seen = set()
    for line in body.splitlines():
        if line.startswith("## "):
            if line in seen:
                raise ValueError(f"Repeated changelog heading: {line}")
            seen.add(line)
    groups: dict[tuple[int, int], list[tuple[date, str]]] = {}
    for name, text in sorted(fragments.items()):
        day, heading = parse_entry(name, text)
        if heading in seen:
            raise ValueError(f"{name}: repeated changelog heading: {heading}")
        seen.add(heading)
        groups.setdefault((day.year, day.month), []).append((day, text.strip() + "\n\n"))

    lines = body.splitlines(keepends=True)
    for key, entries in sorted(groups.items(), reverse=True):
        year, month = key
        pos = next((i for i, line in enumerate(lines)
                    if (other := month_key(line.rstrip("\n"))) and other <= key), len(lines))
        divider = f"**{MONTHS[month - 1]} {year}**"
        if pos == len(lines) or lines[pos].rstrip("\n") != divider:
            if pos and lines[pos - 1].strip():
                lines.insert(pos, "\n" if lines[pos - 1].endswith("\n") else "\n\n")
                pos += 1
            lines.insert(pos, divider + "\n\n")
        pos += 1
        for day, text in sorted(entries, key=lambda item: item[0], reverse=True):
            while pos < len(lines):
                line = lines[pos].rstrip("\n")
                heading = HEADING.fullmatch(line)
                if month_key(line) or (heading and heading[1] <= day.isoformat()):
                    break
                pos += 1
            lines.insert(pos, text)
            pos += 1
    return "".join(lines)


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8")


#: A ref given on the command line: never one that git could read as an option.
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/~^-]{0,199}")
_SHA = re.compile(r"[0-9a-f]{40}")


def commit(ref: str) -> str:
    """The full SHA of commit *ref*; refused unless it has a ref's shape."""
    if not _REF.fullmatch(ref):
        raise ValueError(f"not a git ref: {ref[:80]!r}")
    sha = git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()
    if not _SHA.fullmatch(sha):
        raise ValueError(f"not a commit: {ref[:80]!r}")
    return sha


def metrics_file(path: Path) -> Path:
    """The fresh METRICS.md to compare with: an existing file in this checkout
    or a temporary folder (RUNNER_TEMP in CI); any other path is refused."""
    resolved = path.resolve(strict=True)
    bases = [ROOT.resolve(), Path(tempfile.gettempdir()).resolve()]
    if os.environ.get("RUNNER_TEMP"):
        bases.append(Path(os.environ["RUNNER_TEMP"]).resolve())
    if not resolved.is_file() or not any(resolved.is_relative_to(base) for base in bases):
        raise ValueError(f"not a metrics file in the checkout or a temporary folder: {path}")
    return resolved


def fragments_at(ref: str) -> dict[str, str]:
    blobs = {}
    for item in git("ls-tree", "-rz", ref, "--", PENDING).split("\0"):
        if item:
            meta, name = item.split("\t", 1)
            if not meta.startswith("100644 "):
                raise ValueError(f"{name!r} must be a regular Markdown file. {GUIDANCE}")
            blobs[name] = meta.split()[2]
    return dict(zip(blobs, read_blobs(list(blobs.values())), strict=True))


def read_blobs(shas: list[str]) -> list[str]:
    """Each blob's text, from one git process: one for each of 170 entries took 20 s on Windows."""
    if not shas:
        return []
    out = subprocess.run(["git", "cat-file", "--batch"], cwd=ROOT, check=True, capture_output=True,
                         input="".join(f"{sha}\n" for sha in shas).encode()).stdout
    texts, at = [], 0
    for _ in shas:
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[2])
        texts.append(out[end + 1:end + 1 + size].decode("utf-8").replace("\r\n", "\n"))
        at = end + 2 + size
    return texts


def fragments_here() -> dict[str, str]:
    """The tracked entries as this checkout holds them: committed, staged or
    edited since. In CI the same as :func:`fragments_at` of HEAD."""
    result = {}
    for item in git("ls-files", "-sz", "--", PENDING).split("\0"):
        if item:
            meta, name = item.split("\t", 1)
            if not meta.startswith("100644 ") or not meta.endswith(" 0"):
                raise ValueError(f"{name!r} must be a regular Markdown file with no conflict. {GUIDANCE}")
            if (ROOT / name).is_file():
                result[name] = (ROOT / name).read_text(encoding="utf-8")
    return result


def check_staged(target: str = "origin/main") -> None:
    """The commit about to be made: every entry reads, none is there twice, and
    none that *target* already has is changed.

    The tree is the index's. A merge being finished starts from what it
    merges, so main's own entries are not taken for this branch's edits. A
    commit that changes CHANGELOG.md is a refresh's or a release's, which
    :func:`check_pr` judges whole."""
    tree = git("write-tree").strip()
    new, log = fragments_at(tree), git("show", f"{tree}:{LOG}")
    compile_entries(log, new)
    merging = subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=ROOT, capture_output=True, text=True)
    found = subprocess.run(["git", "merge-base", target, "HEAD", *merging.stdout.split()], cwd=ROOT,
                           capture_output=True, text=True)
    if found.returncode:
        return  # a clone without that branch: the pull request's check has it
    base = found.stdout.strip()
    if git("show", f"{base}:{LOG}") == log:
        unchanged(fragments_at(base), new)


def unchanged(old: dict[str, str], new: dict[str, str]) -> None:
    gone = sorted(name for name, text in old.items() if new.get(name) != text)
    if gone:
        raise ValueError(f"{', '.join(gone)}: already on main, so only {COMMAND} may change or remove it. "
                         f"Put it back and say more in a new entry. {GUIDANCE}")


def is_release(base: str, head: str, before: str, after: str) -> bool:
    match = re.search(r"^## v(\d+\.\d+\.\d+) \((\d{4}-\d{2}-\d{2})\)$", after, re.M)
    if not match:
        return False
    public, stamp = match.groups()
    old = tomllib.loads(git("show", f"{base}:pyproject.toml"))["project"]["version"]
    new = tomllib.loads(git("show", f"{head}:pyproject.toml"))["project"]["version"]
    if public != new or f"  version: {public}" not in git("show", f"{head}:kazma.yaml").splitlines():
        return False
    for level in ("patch", "minor", "major"):
        if release.format_public(*release.bump_triplet(*release.parse_base(old), level)) == public:
            for full in (public, f"{public}+g{git('rev-parse', '--short=7', base).strip()}"):
                if after == release.release_text(before, public, full, level, date.fromisoformat(stamp)):
                    return True
    return False


def check_pr(target: str, head: str) -> None:
    """Check the contributor's diff, independent of branch names or merge commits."""
    target, head = commit(target), commit(head)
    base = git("merge-base", target, head).strip()
    old, new = fragments_at(base), fragments_at(head)
    before = git("show", f"{base}:{LOG}")
    if not git("ls-tree", head, "--", LOG).startswith("100644 "):
        raise ValueError(GUIDANCE)
    after = git("show", f"{head}:{LOG}")
    if before == after:
        unchanged(old, new)
        compile_entries(after, new)
        return
    if old and not new and after == compile_entries(before, old):
        return
    if old == new and is_release(base, head, before, after):
        return
    raise ValueError(GUIDANCE)


def published() -> tuple[dict, str]:
    receipt = json.loads((ROOT / metrics.COLLECTION_RECEIPT).read_text(encoding="utf-8"))
    if (receipt["schema_version"] != 1 or type(receipt["collected_tests"]) is not int
            or receipt["collected_tests"] <= 0 or receipt["input_sha256"] != metrics.collection_fingerprint()):
        raise ValueError("Collection receipt does not match current inputs")
    snapshot = metrics.snapshot_metrics(metrics.METRICS_FILE.read_text(encoding="utf-8"))
    if snapshot["tests"]["collected"] != receipt["collected_tests"]:
        raise ValueError("METRICS.md and the collection receipt disagree")
    readme = metrics.README_FILE.read_text(encoding="utf-8")
    problems = metrics.published_problems(snapshot, readme)
    if problems:
        raise ValueError("\n".join(problems))
    return snapshot, readme


def verify(fresh: Path) -> None:
    """Use the successful website collection for this exact main checkout."""
    if fragments_at("HEAD"):
        raise ValueError("Changelog fragments are waiting")
    snapshot, readme = published()
    live = metrics.snapshot_metrics(metrics_file(fresh).read_text(encoding="utf-8"))
    problems = metrics.check_readme(live, readme)
    # Commits are a lower bound. Collection varies across OS/dependency sets.
    # All other published figures must be exactly reproducible.
    expected, actual = metrics.readme_values(live), metrics.readme_values(snapshot)
    problems.extend(f"README {key} is out of date" for key in expected
                    if key not in ("commits", "tests") and expected[key] != actual[key])
    if problems:
        raise ValueError("\n".join(problems))


def refreshed_days_ago() -> float | None:
    """Days since a commit last refreshed the published figures; None if none did."""
    stamp = git("log", "-1", "--format=%ct", "--", metrics.COLLECTION_RECEIPT).strip()
    return (time.time() - int(stamp)) / 86400 if stamp else None


def verify_with_grace(fresh: Path, grace_days: float) -> None:
    """A refresh is due, not urgent, until the last one is *grace_days* old."""
    try:
        verify(fresh)
    except ValueError as exc:
        age = refreshed_days_ago() if grace_days > 0 else None
        if age is None or age > grace_days:
            raise
        note = str(exc).replace("\n", "%0A")
        print(f"::notice title=Repository refresh due::{note}%0ALast refresh {age:.1f} days ago. "
              f"Run {COMMAND} on a branch from main within {grace_days:g} days.")


def newest_full_run() -> int:
    """The newest green CI run that holds what every shard measured.

    Its artifacts say so, not its event: a push the merge queue had already
    tested is green and ran no shard. A pull request's run is passed over: it
    may hold every shard's artifact and only the files it selected."""
    listed = subprocess.check_output(
        ["gh", "run", "list", "--workflow", "ci.yml", "--status", "success", "--limit", "50",
         "--json", "databaseId,event"], cwd=ROOT, encoding="utf-8")
    for run in json.loads(listed):
        if run["event"] == "pull_request":
            continue
        held = ci_delivery.pages(f"actions/runs/{int(run['databaseId'])}/artifacts", "artifacts")
        if not ci_shards.durations_missing(row["name"] for row in held if not row["expired"]):
            return int(run["databaseId"])
    raise ValueError("No green full CI run among the last 50 holds a complete set of test durations")


def refresh_durations(run_id: int = 0) -> None:
    """The table CI's shards, processes and budgets are balanced by, from
    *run_id* or the newest full run (its artifacts are kept 14 days). A run
    without a complete set is refused and the table stays as it is."""
    run_id = run_id or newest_full_run()
    if ci_shards.update(run_id):
        raise ValueError(f"Could not download the test durations of CI run {run_id}")


def drop_gone_durations() -> None:
    """Take files that no longer exist out of the table: one line each, so a
    pull request that removes a test file does not rewrite the rest."""
    data = json.loads(ci_shards.TABLE.read_text(encoding="utf-8"))
    for kind, files in (("unit", ci_shards.unit_files()), ("e2e", ci_shards.e2e_files())):
        for name in sorted(set(data[kind]) - set(files)):
            print(f"dropped {name}")
            del data[kind][name]
    ci_shards.TABLE.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def refresh(*, durations: bool = True) -> None:
    if durations:  # first: what needs the network fails before anything is written
        refresh_durations()
    pending = fragments_at("HEAD")
    log = ROOT / LOG
    before = log.read_text(encoding="utf-8")
    compiled = compile_entries(before, pending)
    if git("diff", "--name-only", "HEAD", "--", LOG, PENDING):
        raise ValueError("Commit pending changelog edits before refreshing")
    if metrics.main(["--write", "--require-collected"]):
        raise ValueError("Metrics generation failed")
    published()
    if pending:
        if pending != fragments_at("HEAD") or git("diff", "--name-only", "HEAD", "--", LOG, PENDING):
            raise ValueError("Changelog changed during collection")
        # Publish the full changelog before deleting any of its inputs.
        with TemporaryDirectory(dir=ROOT) as directory:
            replacement = Path(directory) / LOG
            replacement.write_text(compiled, encoding="utf-8")
            replacement.replace(log)
        for name in pending:
            (ROOT / name).unlink()
            print(f"compiled {name} into {LOG}")
    print(git("diff", "--stat", "HEAD", "--", LOG, PENDING, "README.md", "METRICS.md",
              metrics.COLLECTION_RECEIPT, ci_shards.TABLE.relative_to(ci_shards.REPO).as_posix()).strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-staged", action="store_true", help="the pre-commit hook: the pending entries as staged")
    mode.add_argument("--check-pr", nargs=2, metavar=("BASE", "HEAD"))
    mode.add_argument("--verify", type=Path, metavar="FRESH_METRICS_MD")
    mode.add_argument("--durations", type=int, nargs="?", const=0, metavar="RUN_ID",
                      help="only refresh scripts/ci_test_durations.json, from this CI run or the newest full green one")
    mode.add_argument("--drop-gone-durations", action="store_true",
                      help="only take test files that no longer exist out of scripts/ci_test_durations.json")
    mode.add_argument("--keep-durations", action="store_true",
                      help="refresh everything but the test durations (they need gh and the network)")
    parser.add_argument("--grace-days", type=float, default=0,
                        help="with --verify: only a note until the last refresh is this many days old")
    args = parser.parse_args(argv)
    try:
        if args.check_staged:
            check_staged()
        elif args.check_pr:
            check_pr(*args.check_pr)
        elif args.verify:
            verify_with_grace(args.verify, args.grace_days)
        elif args.durations is not None:
            refresh_durations(args.durations)
        elif args.drop_gone_durations:
            drop_gone_durations()
        else:
            refresh(durations=not args.keep_durations)
    except (ValueError, KeyError, IndexError, TypeError, OSError, subprocess.SubprocessError) as exc:
        message = str(exc)
        if args.check_pr and GUIDANCE not in message:
            message += f"\n{GUIDANCE}"
        if args.verify:
            message += f"\nRun {COMMAND} on a branch from main and open a refresh PR."
        print(f"error: {message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
