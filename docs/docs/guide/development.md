---
id: development
title: Development
sidebar_label: Development
description: Kazma Development — code-audited reference (unified docs, v0.9+)
---
> This page is published at [kazma.ai/docs/development/](https://kazma.ai/docs/development/) ([Arabic](https://kazma.ai/ar/docs/development/)).

> Repository layout, environment setup, and the test/lint/typecheck commands used across the Kazma monorepo.

---

## 1. Repository layout

```
kazma/
├── kazma-core/          # Agent runner, LLM provider, swarm, ConfigStore, safety, V2 memory, skills, MCP
├── kazma-gateway/       # Telegram/Discord/Slack/WhatsApp adapters, agent_handler, slash commands
├── kazma-ui/            # FastAPI app, SSE chat, swarm panel, settings, i18n, static assets
├── kazma-tui/           # Textual TUI dashboard
├── kazma-skills/        # Native skills + manifests
├── kazma-cli/           # The `kazma` command surface
├── docs/                # Docusaurus site — single SoT (content under docs/docs/)
├── tests/               # Cross-cutting tests
├── examples/            # Example skills
├── scripts/             # Ops: migrate, smoke, guard, tools-catalog regen, …
├── kazma.yaml           # Main config
├── kazma-permissions.yaml
├── pyproject.toml       # Single hatchling build (6 packages in the wheel)
├── Dockerfile           # Main agent image
├── docker-compose.yml   # Host 9090 → container 8000
├── setup.cmd            # Windows: runs setup.ps1 past a fresh Windows' script policy
├── setup.ps1            # Windows bootstrap (kazma setup install: Express, Full or Custom)
├── setup.sh             # Linux / macOS / WSL bootstrap
└── run.sh               # Minimal E2E reproduction
```

---

## 2. Environment setup

### 2.1 Install (editable, all extras)

```bash
git clone https://github.com/KazmaAI/kazma.git kazma && cd kazma
python -m venv .venv   # Python 3.11.5 to 3.14
```

Activate the venv for your platform:

```bash
# Linux / macOS / WSL
source .venv/bin/activate
```

```powershell
# Windows (PowerShell)
.venv\Scripts\Activate.ps1
```

```cmd
:: Windows (CMD)
.venv\Scripts\activate.bat
```

```bash
# A lighter set, by hand:
pip install -e ".[rag,dev,tui]"
# or: uv sync --inexact --extra rag --extra dev --extra tui --extra postgres
```

There is **no `[cli]` extra** and no `[tracing]` extra. Full extra table: [Quickstart §2](quickstart#path-b--editable-install-manual).

### 2.2 Windows

```powershell
.\setup.cmd            # runs setup.ps1: uv (and Python), Kazma's packages, kazma setup install (Express, Full or Custom), import check
```

### 2.3 uv (used by `setup.sh` / `run.sh`)

```bash
uv sync --inexact --extra rag --extra dev --extra tui --extra postgres
# Full optional set (heavy):
# uv sync --all-extras
```

`uv sync` here is for a **first install** into a fresh environment. On an
installed Kazma, update with `python -m kazma_cli update` instead: a bare
`uv sync` removes every package outside the extras it names
([Kazma update](../ops/kazma-update#the-short-version)).

---

## 3. Code style & conventions

The rules of AGENTS.md, and what is usual in this code:

- **Python:** type hints, docstrings, logging.
- `logger = logging.getLogger(__name__)` pattern.
- `from __future__ import annotations` for type hints.
- One concern per file; keep modules focused.
- **Compile-check Python before committing** (FILE is the path of your file): `python -c "import py_compile; py_compile.compile(r'FILE', doraise=True); print('OK')"`
- **Syntax-check JS before committing:** `node --check "FILE"`
- **PowerShell:** never `&&`/`||`; use `;` and `$LASTEXITCODE`.

---

## 4. Test / lint / typecheck

```bash
# Python compile check (fast smoke)
python -c "import py_compile; py_compile.compile(r'kazma-core/kazma_core/llm_provider.py', doraise=True); print('OK')"

# JS syntax check
node --check "kazma-ui/kazma_ui/static/js/chat.js"

# After each edit, run the relevant test, for example
python scripts/wt_pytest.py tests/test_system_install_allowlist.py
# Install the commit hooks once per clone.
python -m pre_commit install
# Stage new files first. Preview what the check and the pull request's CI will run.
python scripts/prepush.py --list
# Before a push, two minutes at most: Ruff, the changelog entry and the tests
# near the change. It names what it left to CI.
python scripts/prepush.py
# For kazma-ui or tests/e2e changes, also run
python scripts/prepush.py --only browser --near
# Reproduce the PR unit plan on Docker Desktop when needed.
python scripts/prepush.py --only linux

# Run tests — prefer the crash-tolerant chunked runner (the full suite;
# one chunk per CPU, at most 8; each chunk runs as consecutive pytest
# processes of at most 60 files, --files-per-process, so none grows too big)
# "NOT CLEAN" (green or red) names each process that died, its test and what
# ran again; test-recoveries.json (beside --durations-json) says the same. A
# test's one retry clears no process that ended in the test's teardown.
python scripts/fast_test.py
# Only some of it: FILE names one test file or one pytest id a line, mixed
# (tests/test_a.py, tests/test_b.py::test_c, tests/test_b.py::TestD::test_e).
python scripts/fast_test.py --files-from FILE

# Lint
python -m ruff check kazma-core/kazma_core/
python -m ruff check kazma-tui/kazma_tui/

# Type check
python -m mypy kazma-tui/kazma_tui/
```

---

## 5. The Docusaurus docs site (`docs/`)

Single documentation tree: **`docs/docs/`** (Docusaurus 3.x). Config: `docs/sidebars.js`, `docs/docusaurus.config.js`.

```bash
cd docs
npm install
npm start               # http://localhost:3000/kazma/
npm run build

# or via CLI:
kazma docs build
kazma docs serve
```

Regenerate the tools catalog after adding tools:

```bash
python scripts/generate_tools_catalog.py   # from the repository root
```

Plan & archive policy: `docs/plans/done/DOCS_CONSOLIDATION_PLAN.md` (completed; retired trees live under `docs/audits/archive/`).

---

## 6. Server lifecycle (development)

Restart a dev server in the terminal it runs in (PowerShell), and only the one
of your checkout: the Kazma you use every day is started and stopped by its
guard. A checkout keeps its own data in `kazma-data`; if `KAZMA_DATA_DIR` or a
database address (`KAZMA_DATABASE_URL`) is set, also in `~/.kazma/.env`, the dev
server works on that data instead.

```powershell
# Press Ctrl+C where the dev server runs and wait until it has stopped.
# Then, in your checkout:
& '.venv\Scripts\python.exe' -m uvicorn kazma_ui.app:create_app --factory --host 127.0.0.1 --port 9090 --ws-ping-interval 20 --ws-ping-timeout 20
# When a Kazma already runs on this PC, it holds port 9090: take another one, such as 9191.
```

---

## 7. Contributing

See `CONTRIBUTING.md` (root) for the full guide. Quick rules:

- Branch off `main` for PRs.
- Keep public API signatures stable (the swarm refactor preserved them; do the same).
- Compile/syntax-check before committing.
- Run the relevant test suite.
- Document security implications of any new danger tool or config flag.

---

## Documentation Audit Notes

- The repo root can have `.pytest_tmp_*` directories from prior test runs — git-ignored clutter, safe to clean once no test runs.
- `run.sh` is a minimal end-to-end reproduction (installs, runs the full suite, exercises a live agent, writes `EVAL.md`) — useful for CI-like validation.
