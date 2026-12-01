# LEARN T-082 - Clean up the logbook wiring
Built: The logbook now stores file paths relative to the project folder, so it no longer leaks your PC's folder names. A missing input file is recorded and reported in one clear line.
Why this way: Old rows with full paths were left alone, because the logbook is append-only (we never rewrite history). We did NOT keep full paths "for convenience", because they reveal who and where.
New words: relative path = a path counted from a base folder, not from the drive; witness = a copy kept somewhere the database admin cannot change
Look at: ectd_engine/ledger/run.py - `rel_path` and `run_start` (the "MISSING" case)
Try it: python tools/demo_checkpoint_a.py --out evidence/T-082/try1 --mock --csv nosuch.csv - one ERROR line, no traceback
Remember: Tests may break copies on purpose, never the real evidence.
