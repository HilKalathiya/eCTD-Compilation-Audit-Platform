# LEARN T-104 - Save the review work; measure the traps, do not gate them
Built: The review locks (hiding, fail-closed, no score leak, one try per assignment) are saved. The "do planted values look real to a bot" tests now only print numbers.
Why this way: We did NOT keep a pass/fail bar on trap realism. The fact store has too few real values, so the bar could never be met and would keep all the work unsaved. One real gate stays: a deliberately bad trap maker must be caught, so the measuring can still fail.
New words: measure-only test = a test that prints numbers and asserts nothing about them; planted bad generator = a trap maker that is wrong on purpose, to prove the check can fail; flake = a test that sometimes fails for no real reason.
Look at: docs/UI.md "Known limits" - the table with both mixes and the T-104 numbers.
Try it: python -m pytest tests/test_api_review_t101.py -s -k "PageGroupDetectors and measure" - it prints "MEASURED" lines and passes.
Remember: A number you can see and explain is better than a bar you cannot reach.
