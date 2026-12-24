## The handoff no longer runs a second pytest whose failures were dropped (2026-12-24)

**Developer** · `scripts/prepush.py` takes this machine's pace from the tests it is running.

- To say how many minutes a handoff would take, it started a second pytest
  on some of the run's own files, beside the run. That made a busy machine
  busier, and a failure seen only there was thrown away.
- The pace now comes from the results the run itself writes as its files
  finish, against CI's seconds for the same files. It is said once, when three
  files and a twentieth of the run have finished.
- When too little has finished to say it honestly, nothing is said.
- `scripts/fast_test.py --results-dir FOLDER` leaves each process's results in
  a folder of your choice, readable while the run goes on.
