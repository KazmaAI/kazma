## The guard brings Kazma back quickly, whatever happened weeks ago (2026-12-25)

**Install** · After a crash the guard starts Kazma within seconds again, however many crashes it saw in the past weeks.

It counted every crash since its own start, so from the fifth one on Kazma stayed down five minutes each time. While Windows shuts down, the guard's check of the Docker engine rests, and a Kazma that ends is written to guard.log but no longer reported as a crash. A second guard that sees the first one at work now ends by itself; it used to end the running Kazma.
