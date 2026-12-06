# LEARN T-095 - A review queue that tests the reviewer too
Built: A list of only the items a human must look at, riskiest first. For the riskiest ones you type the value from the source yourself.
Three hidden items show a wrong value on purpose, to see if you really look.
Why this way: We did NOT show every item with a green tick, because tired reviewers just click OK on everything.
The risk and the traps are made in Python and kept in server memory, so the page cannot peek or cheat.
New words: blind entry = you type the value without seeing the system's; challenge item = a planted wrong value; risk = a whole number added up from a fixed table.
Look at: ectd_engine/api/review.py - RISK_TABLE and ReviewStore.start (where the traps are picked and never written anywhere).
Try it: python -m pytest tests/test_api_review.py -q -k "accepts_everything or reads_the_evidence" - the accept-all bot gets 0/3, the evidence-reading bot gets 3/3.
Remember: a check only counts if you can show it fails when someone just copies.
