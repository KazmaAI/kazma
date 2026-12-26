<!-- AGENTS.md, piece testing-2-full-suite. The index is in AGENTS.md; scripts/agents_md.py joins the pieces. -->
## Three-tier verification

- Test each edit (`scripts/wt_pytest.py`). Reproduce failures or record runner evidence. Install the commit hooks once per clone: `python -m pre_commit install`.

**Tier 1**

- Keep pre-commit within 10 seconds after setup. Run Ruff, JavaScript parsing, actionlint, `python scripts/agents_md.py check` and the changelog entry check (1.4 s) on applicable staged files (`.pre-commit-config.yaml`).

**Tier 2**

- Before a push run `python scripts/prepush.py` against origin/main. Its tests part stops after 90 s. Never edit files under test (`CHECK_SECONDS` in `scripts/prepush.py`).
- Beside Ruff and the changelog entry check it runs changed tests, path rules' tests and near tests while they fit its budget (`plan_files` in `scripts/prepush.py`).
- Of other test files it runs functions that read a changed file, then short files' rule checks. CI runs those files whole (`scripts/gate_scan.py`).
- It says what the budget left; a file measured over 45 s, Bandit and the README checks are always CI's. Push a draft pull request (`cut_to_budget` in `scripts/prepush.py`).
- Add a new register to `REGISTERS`, with a planted test (`scripts/gate_scan.py`, `tests/test_gate_scan.py`).
- Add one `changelog.d/<slug>.md` fragment per change and never stage generated metrics. Refresh weekly, or when the owner asks, through one refresh PR (`scripts/refresh_repository.py`).
- One submitter per PR. Collect failures with `python scripts/ci_delivery.py review NUMBER`. After two failed repairs stop for independent diagnosis and split separable changes.
- Respect .kazma/fast_test.json CPU schedule (--cores 0 selects all). Serialize Linux, full suites and all browsers. The check runs beside them (`heavy` in `scripts/prepush.py`).

### Path-filter escalation checks

- The check adds each tripped path's tests and prints which change added which; `--list` previews them and CI's plan (`PATH_RULES` in `scripts/prepush.py`).
- Name a new product file in a test. One no test names runs every unit test in CI, a page every browser file (`unmatched_files` in `scripts/prepush.py`).
- For kazma-ui or tests/e2e also run `python scripts/prepush.py --only browser --near` (`scripts/prepush.py`).

**Tier 3**

- PR CI runs `pr_plan`'s jobs in parallel. Run `python scripts/prepush.py --only linux` outside the sandbox to reproduce a failed PR; for UI changes add `pr_plan`'s browser selection (--list).
- Linux uses only desktop-linux, never kazma-engine. Run `pr_plan` units, or --whole for the full suite (`scripts/prepush.py`).
- Use --only browser for nearby files and --all-browsers for all. Reproduce one failed part via --only (`scripts/prepush.py`).
- Run `python scripts/fast_test.py` locally without --chunks or xdist. Bound parallelism, isolate workers, kill timed-out trees and report unmeasured files (`tests/test_fast_test_runner.py`).
- The runner retries once. Only a whole pass clears; nothing clears a process ended in teardown by itself or its test's limit. Report `NOT CLEAN:` (`scripts/fast_test.py`).
- Partition Tests into twelve shards with four chunks each and Playwright smoke into eight. Assign by committed durations or path hash. Browser files are found, never listed (`tests/test_ci_shards.py`).
- Keep aggregate check names and upload timings. Fail on a skipped, cancelled or failed shard, and on a named run that passed nothing (`tests/test_ci_shards.py`, `tests/test_fast_test_runner.py`).
- A test the unit shards skip runs in another job, or `BY_HAND` says why none runs it (`scripts/ci_reach.py nowhere`, `tests/test_ci_reach.py`).
- The weekly refresh renews the durations table, as does `python scripts/refresh_repository.py --durations [RUN_ID]`. A gate fails above 10% unmeasured unit files (`tests/test_fast_test_runner.py`).
