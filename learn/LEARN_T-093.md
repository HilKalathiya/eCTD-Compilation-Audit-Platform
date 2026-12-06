# LEARN T-093 - Green only after a second, independent check
Built: A fixed number in a draft turns green only if the run's cross-check (a second path) already saw that fact. No row at all shows amber "not cross-checked".
Every lit cell in the evidence panel now gets a PASS or CHECK_FAILED result, so a check that can never fail is gone.
Why this way: we did NOT keep "the value comes from the store, so it is green", because the store is the very thing being checked; one path agreeing with itself proves nothing.
Cells are read with strict patterns and a short word list (NLT, NMT ...), not loose number matching, so a changed cell fails instead of slipping through.
New words: cross-check = a second program path that finds the same number again; allowlist = a short fixed list of what is allowed; planted error = a deliberate mistake used to prove a check can fail.
Look at: ectd_engine/api/evidence.py - check_highlight() has one rule per kind of cell.
Try it: python -m pytest tests/test_api_evidence.py -q -s - it prints "highlight checks 30/30 PASS, 0 null".
Remember: green means a second path agreed, not that the value matches the store.
