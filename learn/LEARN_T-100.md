# LEARN T-100 - Hidden from the start, one try per assignment, traps tested on the real queue
Built: The numbers of a review are now hidden from the moment the list is built, not only after someone is assigned. Signing in again no longer gives new blind tries or a score.
Why this way: We did NOT hide only from the assignment on: a bot could read the true numbers first and spot the fake later. We did NOT test the "trained" bot by splitting sessions: every item has the same true value in all sessions, so it just remembers them; we split by item instead.
New words: fail closed = if the server cannot tell what to hide, it shows nothing; replaced session = an older sign-in that a newer one closed, with no result; shape = how a value sits in its group (at an end, tied, inside, repeated).
Look at: ectd_engine/api/review.py (_plan, make_pool) - how the queue's own items set the odds for each trap.
Try it: python -m pytest tests/test_api_review_t100.py -q -s -k RealForcedQueueDetectors - it prints each bot's catch and flag rates on the real queue.
Remember: a hidden value only stays hidden if it is hidden before anyone could look, and a trap only works if no bot can tell it from a real value.
