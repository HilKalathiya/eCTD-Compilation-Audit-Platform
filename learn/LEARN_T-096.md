# LEARN T-096 - A fair review test: honest queue, believable traps, honest score
Built: Clean data now gives an empty queue. The planted wrong values look just like real ones. You pass only if you catch every trap AND reject nothing good.
Reviewers sign in with a password, and every session is written to the ledger.
Why this way: We did NOT keep the odd-looking traps (x10, swapped digits): they test who notices an odd number, not who reads the source.
We did NOT count only "traps caught": a reviewer who rejects everything would score full marks.
New words: wrong rejection = a good item you rejected; plausible = looks like a real value (same decimals, same digits, in range); session reference = a short hash label for the ledger, so the real session key is never written down.
Look at: ectd_engine/api/review.py - perturb (how a believable wrong value is made) and ReviewStore.score (PASS needs caught == k and wrong == 0).
Try it: python -m pytest tests/test_api_review.py -q -s -k "oddness_bot" - it prints how often a "looks odd" bot flags traps versus normal items (about the same).
Remember: a trap only tests reading if it looks exactly like the truth.
