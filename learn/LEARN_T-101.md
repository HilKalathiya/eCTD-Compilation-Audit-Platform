# LEARN T-101 - A lock that never opens by accident, and opens when it should
Built: If the server cannot build the list of hidden numbers, it now says "503, try again" instead of showing numbers. A new `retire` command lets an admin give up on a run so its numbers can come back.
Why this way: We hide by fact id, not by number, so a normal fact is never hidden just because its number looks like a hidden one (the alternative, hiding every equal number, also pointed at the traps). Traps are chosen by what the page shows for the same unit, not by the server's own grouping, because a reader only sees the page.
New words: fail closed = when something breaks, show nothing; page group = items that show the same unit; retire = tell the system a run needs no review any more; measure only = print the number, do not fail the test.
Look at: docs/UI.md "Known limits" - two tables: bots that only see the page (gated) and bots that know server secrets (measured).
Try it: python -m pytest tests/test_api_review_t101.py -q -k "FailClosed or RetireRun" - 7 tests pass.
T-102 added: only a PASS opens the lock again (a FAIL keeps it shut); an empty list is a normal page, a broken build is a 503; ten page-only bots are now gated on two mixes, and five still beat the traps (see docs/UI.md), so that gate is red until the traps use values with real digit habits.
Remember: a trap is good when a person looking at the page cannot tell it from a real value.
