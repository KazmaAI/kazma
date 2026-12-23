<!-- AGENTS.md, piece testing-2-full-suite. The index is in AGENTS.md; scripts/agents_md.py joins the pieces. -->
## Three-tier verification

- Test each edit (`scripts/wt_pytest.py`). Reproduce failures or record runner evidence. Install both hook stages once per clone via `python -m pre_commit install` (`.pre-commit-config.yaml`).

**Tier 1**

- Keep pre-commit within 10 seconds after setup. Run Ruff, JavaScript parsing, actionlint, `python scripts/agents_md.py check` and the changelog entry check (1.4 s) on applicable staged files (`.pre-commit-config.yaml`).

**Tier 2**

- Commit, then run `python scripts/prepush.py` against origin/main. It says how long it will take. Never edit files under test.
- The handoff runs every gate CI always runs, every test naming a changed file, Ruff, bandit and the README checks (`always_run` in `scripts/prepush.py`).
- Budget 1.5 CI minutes for the other near tests. Inspect `.pytest-tmp/prepush/report.json` and report every failure.
- Use `--quick` while editing: near tests, short gates and Ruff. It never clears a push (`scripts/prepush.py`).
- The pre-push hook (2 s) refuses a commit with no passing handoff in any worktree of the clone. Push one branch at a time: pre-commit checks only the first (`scripts/prepush.py --verify-push`).
- Add one `changelog.d/<slug>.md` fragment per change and never stage generated metrics. Refresh weekly, or when the owner asks, through one refresh PR (`scripts/refresh_repository.py`).
- One submitter per PR. Collect failures with `python scripts/ci_delivery.py review NUMBER`. After two failed repairs stop for independent diagnosis and split separable changes.
- Respect .kazma/fast_test.json CPU schedule (--cores 0 selects all). Serialize handoffs, Linux, full suites, all browsers and budgets above five minutes. `--quick` runs beside them (`scripts/prepush.py`).

### Path-filter escalation checks

- The handoff runs every path's checks and prints which change added which; `--list` previews them (`PATH_RULES` in `scripts/prepush.py`).
- Name a new product file in a test. One no test names runs the full suite in CI, a page every browser file (`unmatched_files` in `scripts/prepush.py`).
- For kazma-ui or tests/e2e also run `python scripts/prepush.py --quick --only browser --near` (`scripts/prepush.py`).

**Tier 3**

- Optional before pushing: PR CI runs the same plan in parallel. Run `python scripts/prepush.py --only linux` outside the sandbox to reproduce a failed PR; for UI changes add `pr_plan`'s browser selection (--list).
- Linux uses only desktop-linux, never kazma-engine. Run `pr_plan` units, or --whole for the full suite (`scripts/prepush.py`).
- Use --only browser for nearby files and --all-browsers for all. Reproduce one failed part via --only (`scripts/prepush.py`).
- Run `python scripts/fast_test.py` locally without --chunks or xdist. Bound parallelism, isolate workers, kill timed-out trees and report unmeasured files (`tests/test_fast_test_runner.py`).
- The runner retries once and always reports it. A TOTALS line with `NOT CLEAN:` names what recovered: report it, green or not (`scripts/fast_test.py`).
- Partition Tests into twelve shards with four chunks each and Playwright smoke into eight. Assign by committed durations or path hash. Browser files are found, never listed (`tests/test_ci_shards.py`).
- Keep aggregate check names and fail on skipped, cancelled or failed shards. Upload timings (`tests/test_ci_shards.py`).
- The weekly refresh renews the durations table, as does `python scripts/refresh_repository.py --durations [RUN_ID]`. A gate fails above 10% unmeasured unit files (`tests/test_fast_test_runner.py`).
