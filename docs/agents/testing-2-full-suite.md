<!-- AGENTS.md, piece testing-2-full-suite. The index is in AGENTS.md; scripts/agents_md.py joins the pieces. -->
## Three-tier verification

- Test each edit (`scripts/wt_pytest.py`). Reproduce failures or record runner evidence. Install the hooks once per clone: `python -m pre_commit install` and `python scripts/prepush.py --install-hook`.

**Tier 1**

- Keep pre-commit within 10 seconds after setup. Run Ruff, JavaScript parsing, actionlint, `python scripts/agents_md.py check` and the changelog entry check (1.4 s) on applicable staged files (`.pre-commit-config.yaml`).

**Tier 2**

- Commit, then run `python scripts/prepush.py` against origin/main. It says its minutes, scaled by the pace it measures. Never edit files under test.
- The handoff runs the mandatory files, changed tests, path rules' tests, Ruff, bandit and the README checks (`MANDATORY` in `scripts/prepush.py`).
- Of other test files it runs only the functions that read the checkout, a register or a changed file. CI runs those files whole (`scripts/gate_scan.py`).
- Add a new register to `REGISTERS`, with a planted test (`scripts/gate_scan.py`, `tests/test_gate_scan.py`).
- Budget 1.5 CI minutes for the other near tests. Inspect `.pytest-tmp/prepush/report.json`. Report every failure and each changed test it calls not checked (`unchecked` in `scripts/prepush.py`).
- `--quick` is the edit loop: near tests, short files' rule checks and Ruff. It clears no push and promises no time under load (`scripts/prepush.py`).
- Git's pre-push hook (0.5-3 s) refuses a commit without a passing handoff, or whose files failed a part no worktree has passed since (`verify_push`, `unanswered` in `scripts/prepush.py`).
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
- The runner retries once. A retry that skipped or ran nothing clears no failure. Report what `NOT CLEAN:` on the TOTALS line names, green or not (`scripts/fast_test.py`).
- Partition Tests into twelve shards with four chunks each and Playwright smoke into eight. Assign by committed durations or path hash. Browser files are found, never listed (`tests/test_ci_shards.py`).
- Keep aggregate check names and upload timings. Fail on a skipped, cancelled or failed shard, and on a named run that passed nothing (`tests/test_ci_shards.py`, `tests/test_fast_test_runner.py`).
- The weekly refresh renews the durations table, as does `python scripts/refresh_repository.py --durations [RUN_ID]`. A gate fails above 10% unmeasured unit files (`tests/test_fast_test_runner.py`).
