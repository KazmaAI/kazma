## Neural OCR reads scanned pages on Linux without the container (2026-12-27)

**Documents** · Where the neural OCR is installed on Linux without the document container, scanned pages failed under the default memory limit.

Linux counts every library and model that the worker maps, not only the memory it uses. A parse that the neural engine may read now has 1,024 MB more room there. Every other operation, Windows and the container are as before.
