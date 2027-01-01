"""Retake the screenshots on kazma.ai, in both languages and both themes.

    python scripts/site_screenshots.py --site ../KazmaAI

Runs the main and Spaces captures in tests/site once per language and theme -- each
on the test harness: a private data directory, demo data, a scripted model,
never a live install -- then writes the website's files,
public/screenshots/<view>-<lang>[-light].webp at 3200x2520 on desktop and 780x1688 on phones. The site shows a
view's dark capture in its dark theme and the -light one in its light theme
(src/components/ui/BrowserFrame.astro).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MAIN_VIEWS = (
    "chat-approval", "chat-answer", "ide", "connectors", "memory",
    "nav-account-menu", "nav-chat-details", "nav-account-menu-phone", "nav-chat-details-phone",
)
CAPTURES = {
    "main": ("tests/site/test_site_screenshots.py", MAIN_VIEWS),
    "spaces": ("tests/site/test_site_screenshots_spaces.py", ("spaces", "spaces-people", "spaces-shared")),
}
SIZE = (3200, 2520)
PHONE_SIZE = (780, 1688)


def _capture(shots_dir: str, lang: str, theme: str, test_file: str) -> int:
    env = dict(
        os.environ,
        KAZMA_SITE_SHOTS_DIR=shots_dir,
        SHOT_LANG=lang,
        SHOT_THEME=theme,
        OMP_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
        PYTHONIOENCODING="utf-8",
        KAZMA_TEST_EGRESS_GUARD="1",
        SHOT_WIDTH=str(SIZE[0] // 2),
        SHOT_HEIGHT=str(SIZE[1] // 2),
    )
    run = subprocess.run(
        [sys.executable, "-P", "-m", "pytest", test_file,
         "-q", "-p", "no:cacheprovider", "-W", "ignore"],
        cwd=REPO,
        env=env,
        check=False,
    )
    return run.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Retake the screenshots on kazma.ai.")
    parser.add_argument("--site", required=True, help="the KazmaAI checkout")
    parser.add_argument("--langs", default="en,ar", help="comma-separated (default: en,ar)")
    parser.add_argument("--themes", default="dark,light", help="comma-separated (default: dark,light)")
    parser.add_argument("--only", choices=CAPTURES, help="retake just one group (default: both)")
    args = parser.parse_args(argv)

    out_dir = Path(args.site).resolve() / "public" / "screenshots"
    if not out_dir.is_dir():
        print(f"not a KazmaAI checkout: {out_dir} is missing", file=sys.stderr)
        return 2
    from PIL import Image

    runs = [(lang, theme) for lang in args.langs.split(",") for theme in args.themes.split(",")]
    groups = [args.only] if args.only else list(CAPTURES)
    views = [view for group in groups for view in CAPTURES[group][1]]
    # Stay outside public/ until every capture and conversion has succeeded.
    with tempfile.TemporaryDirectory(prefix="kazma-site-shots-", dir=out_dir.parent.parent) as tmp:
        for lang, theme in runs:
            for group in groups:
                print(f"capturing {group} / {lang} / {theme} ...", flush=True)
                code = _capture(tmp, lang, theme, CAPTURES[group][0])
                if code != 0:
                    print(f"capture failed: {group} / {lang} / {theme}; the website's files are unchanged",
                          file=sys.stderr)
                    return code
        staged = set()
        for lang, theme in runs:
            suffix = "" if theme == "dark" else f"-{theme}"
            for view in views:
                source = Path(tmp) / f"{view}-{lang}{suffix}.png"
                target = source.with_suffix(".webp")
                expected = PHONE_SIZE if view.endswith("-phone") else SIZE
                with Image.open(source) as image:
                    if image.size != expected:
                        raise ValueError(f"{view}: expected {expected}, got {image.size}")
                    image.convert("RGB").save(target, "WEBP", quality=82, method=6)
                staged.add(target)
                print(f"  {target.name}  {target.stat().st_size // 1024} KB", flush=True)
        # A skipped capture, wrong size or failed conversion leaves every old view intact.
        for target in staged:
            target.replace(out_dir / target.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
