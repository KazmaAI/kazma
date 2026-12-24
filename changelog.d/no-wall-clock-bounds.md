## Tests no longer decide by the wall clock (2026-12-23)

**Developer** · A test that holds elapsed time under a bound is refused unless its line says why, and most of the old ones now show what they mean.

Such asserts failed on busy runners with the code right: 0.201 s against 0.2 s, 2.8 s against 2.0 s. "It did not wait" is now shown by what was still held when the answer came, "it is linear" by counted work or processor time, and "it is bounded" on an event loop whose clock moves by itself (`tests/_moved_time.py`). The ones that remain are listed in `tests/fixtures/existing_wall_clock_bounds.txt`, which only shrinks.

The product-wide pattern sweep hands its child process the patterns instead of reading the product again, does not run declared patterns, and counts the child's processor time. The received-document test gives the document worker the product's own limit.

A heartbeat's lateness (elapsed time less its own pause) is found too. The two tests that held one under a bound now let the event loop answer while the work it must not wait for is under way.
