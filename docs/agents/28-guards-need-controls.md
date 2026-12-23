<!-- AGENTS.md, piece 28-guards-need-controls. The index is in AGENTS.md; scripts/agents_md.py joins the pieces. -->
### 28. Negative controls and measurement

- Assert every guard fails on a synthetic violation in the same test file. Enumerate production inputs and prefer behavior checks (`tests/test_source_segment.py`).
- Respect stylesheet order from `base.html`. Avoid duplicate HITL selectors across `kazma.css` and `kazma.v5.css`. Keep standalone `.metric-card` in v5.
- Stop `start_stall_watchdog` with heartbeat cancellation to prevent orphan stall reports.
- Keep source scans linear. Use `tests/_source_segment.py` for one split per module. Avoid direct `ast.get_source_segment` elsewhere (`tests/test_source_segment.py`).
- Count engine steps and Python calls via `tests/_growth.py`. Verify matcher results against Python on each call and product regex literal (`tests/_regex_work.py`).
- Require repeatable `counted()` work. Exercise bounded repeats beyond twice the bound. Measure engine input with `mode="read"`.
- Reject counts reaching no pattern and unexplained nongrowth in `stays_linear`. Pair long reads with coarse deadlines to cover builtins and slicing (`tests/_growth.py`).
- Count class, nested tuple and argument-default patterns. Preserve positional signatures and leave other threads uninstrumented (`tests/_regex_work.py`).
- Never assert elapsed wall-clock time under a bound or ratio. Show state, count work or use `tests/_moved_time.py`. Time only to screen. Exemptions give a reason (`tests/test_no_wall_clock_bound.py`, `tests/test_growth_measure.py`).
