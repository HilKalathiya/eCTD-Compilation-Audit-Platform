# LEARN T-086 - A flight recorder for every model call
Built: Every draft the model writes now leaves a small record (a span) with hashes, model name and time, saved in trace.jsonl.
The file's fingerprint goes into the ledger, and a copy goes to Langfuse so you can click through a run.
Why this way: We hash the local file instead of trusting Langfuse, because a viewer's database can be edited and a hashed file cannot be changed quietly.
We also left prompt and draft text out of the spans (hashes only), so the trace cannot leak document text.
New words: span = one timed step of a run; OTLP = the standard way to send spans; Langfuse = a web page that shows traces.
Look at: ectd_engine/ledger/run.py - check_trace() recomputes the hash and counts; each failure has its own reason.
Try it: python -m ectd_engine.ledger verify --run run-8a740e01f8ce - should print OK ... run is complete (open http://localhost:3000 to see the trace).
Remember: The ledger proves what happened; the hashed trace proves how, and Langfuse is only the window.
