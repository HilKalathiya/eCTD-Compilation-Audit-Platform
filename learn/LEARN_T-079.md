# LEARN T-079 - Checkpoint A is closed
Built: We saved the 1:49 demo video and its real run as evidence, and marked Checkpoint A complete.
Why this way: We kept the real Gemma run as the proof, not the scripted (mock) run, because the mock shows the code works but not the model. We did not re-record or re-run anything, so the video matches the saved files.
What it proved: CSV -> facts -> stats -> Gemma draft -> checker -> Word/HTML. 66 of 66 numbers traced to a fact. Both planted wrong numbers were rejected. One classmate's 10 edited files were all rejected (23 of 24 changes caught).
Honest limits: only one classmate; the check looks at numbers, so a deleted sentence with no number slipped through (1 miss); one earlier real run failed and needed retries; the voiceover is AI-made from Hil's voice.
DEMO data: 26 of the 33 numbers in each file are invented (labelled DEMO); only 7 are public. Template filler: Gemma picks one allowed sentence pattern and slot names; code writes every value. It is not free writing.
One real run is not a statistic: one passing run does not mean the next run will pass.
Two different things: "skipped for low memory" = the run never started (free memory under 3000 MB), no model call; "draft retries" = the run started and the checker rejected drafts, Gemma wrote them again (for example the T-077 run: 24 drafts for 11 sections, 10 rejected).
New words: fingerprint = short code that changes if any input changes; mock = a pretend model used for testing
Look at: docs/CHECKPOINT_A.md - the 8-line plan table, all DONE
Try it: python tools/watch.py status - shows the task and its checks
Remember: A check is only trusted if you have seen it fail on a planted error.
