# LEARN T-085 - Close the python back doors
Built: The guard now runs python only as `python <file.py>` or `python -m <name>` for six named modules.
`python -c` and python reading code from stdin are always refused. PowerShell may read one counter value.
Why this way: We did NOT keep checking python code with a parser, because python can write files in endless ways, so a checker always misses one.
A short list of named scripts and modules is easy to trust. We also did not allow every `-m` module: json.tool, zipfile, gzip and others write files.
New words: allowlist = a short list of things that may run; everything else is refused. module = a ready-made python program run with -m. stdin = text fed in from a pipe.
Look at: tools/bash_guard.py - `PY_MODULES` and `python_reason`; the old code-checker function is gone.
Try it: python -m pytest tests/test_bash_guard.py -q - all tests pass (the planted bad commands are refused).
Remember: when you cannot check a thing safely, do not allow it; name the few things you trust.
