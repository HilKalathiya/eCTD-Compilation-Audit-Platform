# LEARN T-107 - A signed copy must say which run it belongs to
Built: `verify --export` now fails if the folder name, the ledger row and the manifest do not name the same run. The highlight check also compares the condition and attribute labels, and every saved draft is a ledger row.
Why this way: "newer draft" now uses the order of rows in the ledger, not file times, because a file time can be set to anything. We did NOT keep file times: a restored old file would slip through. Labels are compared as whole words after tidying, not as pieces ("substring"), because "5C/60%RH" sits inside "25C/60%RH".
New words: ledger order = which row came first in the chain; fail closed = if unsure, block; planted case = a deliberately broken input that proves a check can fail.
Look at: ectd_engine/ledger/export.py - the order of the checks in verify_export (the first failure is the one reported).
Try it: python -m pytest tests/test_api_signoff.py -q -k t107 - all T-107 tests pass.
Remember: a number that matches is not enough; it must be the number for the right condition, test and run.
