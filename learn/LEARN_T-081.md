# LEARN T-081 - the logbook now records one whole run
Built: Each step of a demo run (data, facts, writer, gates, files, cross-check) now signs into the ledger with hashes and counts. A new command checks that the run is complete and untouched.
Why this way: Hashes and counts only, not text: the ledger proves what happened without copying the document. Opt-in `--ledger` flag, not always-on: we did NOT make it default because the demo must still run with no database. Tail rows of a run: RUN_END always triggers an anchor, instead of anchoring "now and then".
New words: run id = the name tag shared by all events of one run | RUN_END = the last event of a run, always followed by an anchor | frozen prompt = the writer prompt file whose hash must not change | HUMAN_ACTION = an event a person did, signed with their name
Look at: ectd_engine/ledger/run.py - `verify_run` lists, in order, every reason a run can fail.
Try it: python tools/demo_checkpoint_a.py --out evidence/T-081/try1 --mock --ledger - prints a run id; then `python -m ectd_engine.ledger verify --run <id>` should say OK (exit 0).
Remember: a finished run now proves itself; edit its Word file and verify names RENDER.
