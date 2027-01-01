---
id: branch-protection
title: Branch protection
sidebar_label: Branch protection
description: How main is protected, which checks it requires, and why no bot writes to it
---

# Protecting `main`

The merge queue is on for `main`. The `KazmaLatestRule` ruleset blocks
force pushes and deletion, and requires every check in section 1; repository
admins may bypass it, and their merge has no queue run. Only the owner changes the ruleset.

## How to merge

Open a pull request against `main`. Once its required checks
pass and any review feedback is resolved, choose **Merge when ready** and
confirm to enqueue it. GitHub tests
the proposed merge with the latest base and any earlier queued changes.
If the checks pass, GitHub merges it automatically. If the queue removes
the PR, inspect the failed checks, fix the cause and enqueue it again.

Each `merge_group` request runs the full suite. A single PR's changed files
cannot account for interactions with earlier entries in the queue.

The queue builds at most two entries at once (**Build concurrency**,
`max_entries_to_build: 2`). A full run nearly fills the 60 jobs the
organization runs at once, so five entries side by side only wait for each
other's runners.

## Before resubmitting

One person or agent owns pushes for each PR. Run `python scripts/prepush.py`
(two minutes at most) and say in the PR what it left to GitHub.

Eight early jobs start at once. Start diagnosing the first failure as soon
as it appears. The deep tests wait only for the four that end within a
minute: `Compile Check`, `Lint (Ruff)`, `JS Syntax Check` and `Shipped wheel
and locked dependencies`. If one of them is missing or red, the selection job
withholds the deep tests, and the required summaries fail with it. Fix the
original job first.

The other four run beside the deep tests, and a red or missing result still
blocks the merge. `Every module imports on its own` and `Security Scan` are
required by name. `Tests` reads `README metrics` and `SonarCloud has no new
issues`. No early job has a job-level condition: all eight run on every event,
and the Sonar job limits its PR analysis to a step.

A push replaces the run in progress. A cancelled run starts no selection job
and no deep job. Its three summaries still run for a few seconds each and
fail: GitHub counts a required check that was skipped as passed, so they
may never be skipped.

Run `python scripts/ci_delivery.py review NUMBER` with an authenticated GitHub
CLI. This reads the latest CI workflow for the PR head and reports job links,
time to first failure and total elapsed seconds. Check other required statuses
on GitHub separately. An incomplete report or a retry needs investigation.

The report separates these things a red or green name hides:

- `failed_heads` counts a run that the next push cancelled when one of its jobs
  was already red. Pushing early does not reset the count of failed repairs.
- `infrastructure` names jobs that failed because the checkout could not reach
  GitHub or the runner was lost. The report allows one rerun of the failed jobs
  only when `unexplained` is empty: every other job that did not succeed is a
  summary whose only failed step is the one that reads these, or a matrix job
  stopped because of one that had not failed by itself. `cancelled_for_cause`
  names cancelled jobs that had: a step had failed, or the job ran past its time
  limit. A summary without a
  recorded failed step is unexplained. Report that rerun in the PR.
- `ran_again` has one row for each file a unit shard had to run again. It names
  the test that came out worst and how, says how many tests of the file ran again
  (`tests_run_again`), what ended the process (`ended_by`: the runner, the per-test
  limit or itself) and has every attempt as the runner recorded it.
  `shard_exit_code` is 0 when the shard passed.
  `damaged_records` names each record of results that something else wrote into.
  The text in it is not repeated: look at the copy in the shard's
  `test-recoveries-unit-N` artifact. A green shard listed here was not clean:
  report the test, even when CI passed. `unresolved` means the test a process died
  in was not seen to run and pass afterwards, and that shard fails.

Reproduce each failure locally, or document the runner evidence and why
local reproduction is unavailable. Batch verified fixes into one push.
Supersede a running revision only when the remaining work cannot add useful
evidence, and record why.

After an initial failure and two failed repair commits, stop pushing.
An infrastructure failure counts here too, so look at `infrastructure` first.
Have an independent reviewer diagnose the cause and split work that can
land independently. The report flags this decision for the submitter.
It never pushes, retries or merges.

After 10 and 30 merged PRs compare first-attempt success, cancellations,
repeat failures, median and 90th percentile time to green against the
preceding equivalent sample. Separate full runs from selected runs and
count cancelled attempts separately from passes.

## 1. The checks to require

Use these names exactly — they are the job names GitHub reports as status
checks for `.github/workflows/ci.yml`:

| Check | What it holds |
|---|---|
| `Tests` | the plan, all selected test shards, the tests that need Windows (on `windows-latest`), README metrics and the SonarCloud app's successful analysis of the PR head within 20 minutes. Full runs use twelve shards with four chunks each and a 60-file process limit |
| `Tests (Postgres backend)` | every `@pytest.mark.postgres` test on a real Postgres, once plain and once with Spaces' second lock armed. The document failure matrix has four parts in each mode: three on a server of their own, one on the remaining tests' server |
| `Tests (pgvector)` | the Postgres-primary memory benchmark on a real pgvector, pgvector's own search beside the exact comparison; its floors report until they are locked from a named run, and a named test that skips fails it |
| `Tests (second lock on pgvector)` | Spaces' second lock's arming and rules tests on a Postgres that has pgvector, without and with the lock armed; its pgvector case may not skip |
| `Document worker container profile (real Docker)` | the worker and broker images build, the container policy attests from inside the image, the container-profile qualification suite passes with no skips, and the compose-shaped broker topology leaves no container behind |
| `Unified turn lifecycle (GATE)` | the chat turn in real browsers: approvals, reloads, watchers, chunked delivery |
| `Playwright smoke` | the plan and all selected browser shards. Full runs cover every browser file outside Unified turn lifecycle in eight shards (`ci_shards.browser_files`). A plan without a browser file starts none, and a shard that passed no test fails |
| `Windows selector-loop subset` | the Windows event-loop rules (§23) |
| `Compile Check` | `py_compile` over every `.py` |
| `Every module imports on its own` | each product module imported alone, in a fresh interpreter (`scripts/check_fresh_imports.py`) |
| `JS Syntax Check` | `node --check` over every JavaScript file in the repository |
| `Lint (Ruff)` | a finding of the selected Ruff rules fails the job, and so does a workflow file that `actionlint` rejects |
| `Security Scan` | bandit HIGH gate over product, `tests/`, `scripts/` |
| `Shipped wheel and locked dependencies` | the wheel builds and its pins resolve |
| `Fresh install (ubuntu-latest)` | `./setup.sh` installs Kazma from scratch on a clean runner, every part it chose is in place, and Kazma answers live and ready |
| `Fresh install (windows-latest)` | the same with `setup.cmd` on a clean Windows runner (no container parts: no virtualization there) |
| `Upgrade from the last release (ubuntu-latest)` | the previous release, installed with its own locked versions, is upgraded to this commit's wheel on the same data; it starts, answers and keeps its settings and stores (`scripts/upgrade_drill.py`) |
| `Upgrade from the last release (windows-latest)` | the same drill on Windows |
| `Recovery drills (real restic, a real Postgres stopped)` | a backup restored by real restic recalls its memory (a SQLite install's restore passes), a throwaway Postgres stopped and started under a real settings store, the memory restore drill on Postgres, and the real guard reloading the real server with a chat turn and an OCR job running (a hard kill as the control); a skip fails the job |
| `Temporal recovery drill` | real Temporal protocol and workflow sandbox, including acknowledgement loss |
| `Runtime hardening (ubuntu-latest, Python 3.11)` | recovery, workspace isolation, approvals and review |
| `Runtime hardening (ubuntu-latest, Python 3.12)` | the same acceptance set on Python 3.12 |
| `Runtime hardening (ubuntu-latest, Python 3.13)` | the same acceptance set on Python 3.13 |
| `Runtime hardening (ubuntu-latest, Python 3.14)` | the same acceptance set on Python 3.14 |
| `Runtime hardening (windows-latest, Python 3.11)` | Windows ownership and runtime acceptance |
| `Runtime hardening (windows-latest, Python 3.12)` | the same Windows acceptance set on Python 3.12 |
| `Runtime hardening (windows-latest, Python 3.13)` | the same Windows acceptance set on Python 3.13 |
| `Runtime hardening (windows-latest, Python 3.14)` | the same Windows acceptance set on Python 3.14 |

Use the GitHub Actions source for each name.

Matrix templates are expanded here: a literal `${{ matrix.os }}`
is not a check name GitHub will report. The shards (`Tests, shard 1`,
`Playwright, shard 1`, ...), `Windows-only tests`, `README metrics` and
`SonarCloud has no new issues` are not required themselves: the aggregate checks above read them and
fail when a job the plan calls for failed, was cancelled or was skipped
(`tests/test_ci_shards.py`, `tests/test_ci_delivery.py`).
`Tests (Postgres backend)` requires all four Postgres jobs when selected.
Each lock mode runs `scripts/postgres_suite.py --lane stores` and
`--lane documents` on different runners. The tests that change the server's
roles run when no document worker runs beside them. Each document partition
logs its test durations and verifies that every assigned test actually ran once.
Before claiming a speedup compare three consecutive full runs of both
modes with the same test inventory. Record queue time separately and check
the slowest job against the 25-minute target (`tests/test_postgres_suite.py`).

### Pull requests, the queue and main

Do not require `SonarCloud Code Analysis`, the app's own check: it reports on
a queued commit only after the merge, and would stall the queue. CI's job
`SonarCloud has no new issues` waits for it on a pull request. On merge
groups, pushes and the nightly run that job reports success without an
analysis, and `Tests` reads its result on every event.

Preview the PR plan with `python scripts/prepush.py --list`. CI includes every
nearby test, even those beyond the local time budget, plus source and register
checks. Specialist jobs run when their paths or test inputs change. Their
literal check names remain visible when skipped. Shared UI changes expand
browser coverage independently of unit coverage.

To run every job on a pull request, add the `full-ci` label. A label starts
nothing by itself and never disturbs a run in progress. The plan reads the
current labels when it runs, so the label takes effect on the next push, or at
once with *Re-run all jobs* (`gh run rerun RUN_ID`) on the finished run.
*Re-run failed jobs* keeps the earlier plan unless the plan itself failed. If
the labels cannot be read, every job runs.

Dependencies, a `conftest.py`, a test helper a `conftest.py` uses, CI
configuration and the CI runner's own scripts also select every job. Shared
test helpers, Python package initializers, Python removals and a product file
no test names run every unit test, and the browser and specialist jobs whose
paths match; a page no test names runs every browser file instead. A helper the
browser tests share, and a package initializer or a removal in `kazma-ui`, also
run every browser file. Over 150 changed paths (notes in `changelog.d/` and
pages in `docs/` are not counted) run every unit test and browser file, and the
specialist jobs whose paths match (`pr_plan` in `scripts/prepush.py`). The
merge queue always runs every job.

The queue pushes to main the commit it tested. On that push the early jobs
run again, and the deep jobs do not: `Select affected tests` finds the one
successful `merge_group` run of `ci.yml` on exactly that commit, names it in
its step summary, and the required summaries pass on it
(`ci_delivery.queue_evidence`). The full plan runs on main instead when:

- there is no such run: an administrator's merge past the queue, or a direct push;
- the answer is unclear: more than one run, one still going, a different
  repository or workflow file, or a lookup that failed;
- the push run is rerun. A rerun is a request to test, so *Re-run all jobs* is
  how to run everything on a main commit. *Re-run failed jobs* also does it when
  an early job or the plan was what failed.

A queue run that passed on its second attempt counts, because the queue merged
on it. The summary shows the attempt, and the first one stays in the run's
history. Report what failed there.

Each push to main replaces the previous push run. A separate nightly run at
01:17 UTC always runs the full suite. Fix a failing main immediately.
After each push or nightly run on main, a cancelled one too, the reporting workflow brings a single
issue in line with GitHub's runs (`python scripts/ci_delivery.py report`):

- It reads every push, nightly and merge queue run of main's newest commit. A
  job is as its newest run there ended, by when the job started. A job that was
  skipped, or cancelled before a step of it had failed, says nothing: the result
  before it stands.
- GitHub also calls a job `cancelled` that ran past its `timeout-minutes`. The
  annotation on the job tells the two apart. Such a job failed, and the issue
  says "ran past its time limit".
- A run that GitHub could not start (`startup_failure`) failed, although its jobs
  stay queued. The issue names them, or the run when it lists none, with "the run
  never started". A newer run of the same jobs answers it.
- `JOBS` in `scripts/ci_delivery.py` says which jobs a full run of the commit has,
  every shard by name. The issue closes only when each of them has passed on that
  commit. A run still under way gives only the jobs that have ended. When a
  finished run does not list them all and nothing newer tells of the missing ones,
  nothing is written and the run's summary names them.
- What passed in a run counts in its current attempt only. What failed in an
  earlier attempt stands until a newer result answers it.
- The issue is open while a job did not pass in its newest run, and names those
  jobs. A summary such as `Tests` that was red only over other jobs stands for
  the jobs it reads.
- A job with no result yet keeps an open issue open and opens no closed one.
  *Re-run all jobs* on the push run tests everything.
- When main has moved on, the new commit counts once a run of it has finished.
  Until then the issue says so and still names the older commit's failures.
- Main's newest commit is read again just before the issue is written. If it
  changed, the answer is worked out again for the new one, three times at most.
- If GitHub's answer cannot be read, does not show the end of the finished run
  yet, or main keeps moving, nothing changes. The report tries once more after a
  minute, and the run's summary says why.

Write notes in a comment, or in the issue below the marked line, where they are
kept. Nothing written in the issue changes the answer.

## 2. The ruleset

In **Settings → Rules → Rulesets**, select `KazmaLatestRule`. Check that
enforcement is active, the target includes `main`, and **Require merge queue**,
**Restrict deletions**, **Block force pushes** and **Require status checks
to pass** are enabled. Compare the required names with section 1.

Use `gh api repos/KazmaAI/kazma/rulesets` to find the ruleset ID. To review
the active settings in `ruleset.json`, set `ID` to that number and run
`gh api repos/KazmaAI/kazma/rulesets/$ID > ruleset.json`. Check that
`merge_queue` is present with `max_entries_to_build` 2 and that each required check uses the GitHub Actions
app (integration ID 15368). Confirm that a queued PR starts CI on its merge
group and reports every check before the queue merges it.

## 3. Repository refreshes go through a pull request

The weekly metrics workflow reads main with `contents: read`. Its website
publication uses the existing website credential. A separate job checks
the collection receipt, README and pending changelog entries on main
([Website metrics](website-metrics.md)).

When the check reports stale files, run `python scripts/refresh_repository.py`
on a fresh branch from main. Open one PR with all the changes and wait for
the required checks, then enqueue it. The README metrics job checks live collection and the
published snapshot on every PR. It accepts direct changelog changes only
when they reproduce the compiler output with its fragment deletions or the
release script's version entry. The workflow never pushes to main.

## 4. Kept in step with the ruleset

- The check table above is held equal to CI's job names by
  `tests/test_branch_protection_runbook.py`. A job added to CI must be added
  to the ruleset too, or protection does not require it.
