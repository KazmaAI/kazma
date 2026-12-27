## 35 switches on 25 routes take JSON booleans (2026-12-27)

**Developer** · Send `true` or `false` for the affected switches in memory, chat, settings, research, swarm, council, IDE, user management and A2A requests.

The settings covered are Knowledge and recall, tools, offsite copies, Kazma Watch unpairing, three approval switches and proxy session stickiness. Other settings retain their accepted words.
Some routes accepted strings, numbers, lists, objects or `null`. These now return HTTP 400 with the field name, including words like `"off"` for offsite copies and smart search. Chat memory requires an object with `remember`. A2A uses JSON-RPC error `-32602` and still treats `null` for `configuration` or `blocking` as omission.
