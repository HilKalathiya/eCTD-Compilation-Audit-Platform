# LEARN T-105 - Make the trap test able to fail
Built: The test of the "bad trap-maker" now plugs into the code the app really runs, and compares it with the real trap-maker on the same seeds.
The docs now say "measured" where they said "gated", and both Known limits tables come from one fresh run.
Why this way: The old test replaced a function the app never calls, so it passed whatever the traps looked like. We did NOT keep it and just add more bots: more bots on a dead patch still prove nothing.
We also did not assert on the real traps' numbers: they are a known limit, so they are only measured.
New words: patch = swap a function for another one during one test; call count = how often the swapped function really ran (0 means the test checked nothing)
Look at: tests/test_api_review_t101.py - `assert_bad_stands_out` checks the call counts first, then the 10-point rule; the last gate test uses the real generator as the "bad" one and must fail.
Try it: python -m pytest tests/test_api_review_t101.py -s -q -k "GATE or gate_itself" - you should see 3 "[T-105] GATE" lines (+38.2, +57.2, +0.0 points) and the tests pass.
Remember: a test that cannot fail proves nothing, so always plant an error and watch it turn red.
