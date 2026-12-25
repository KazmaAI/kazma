## The handoff no longer runs a second pytest whose failures were dropped (2026-12-24)

**Developer** · `scripts/prepush.py` takes this machine's pace from the tests it is running.

- To say how many minutes a handoff would take, it started a second pytest
  on some of the run's own files, beside the run. That made a busy machine
  busier, and a failure seen only there was thrown away.
- The pace now comes from the results the run itself writes as its tests
  end, against CI's seconds for the same files. It is said once, when a tenth
  of the run is done and three files are under way or finished. The minutes
  include what starting the test processes has cost by then.
- When too little is done to say it honestly, nothing is said.
- `scripts/fast_test.py --results-dir FOLDER` leaves each process's results in
  a folder of your choice, readable while the run goes on.
