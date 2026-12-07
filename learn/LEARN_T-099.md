# LEARN T-099 - Assigned reviews, no score to learn from, traps that look real
Built: A review is now given to a person (an "assignment"). From that moment the numbers are hidden. When it ends you only see PASS or FAIL, never a count.
Why this way: We did NOT keep showing "caught 2/3": a bot could retry and read the count to find the traps. We did NOT make traps from random numbers either: ten bots look at the real data and the traps now look like real values (same ends, same repeats, same spacing).
New words: assignment = a logged "you must review this run"; score oracle = a score a bot can ask again and again to learn the answer; structure = how a number sits in its group (lowest, highest, repeated).
Look at: ectd_engine/api/review.py (_draw_like_siblings) - how a trap copies the shape of the group.
Try it: python -m pytest tests/test_api_review_t099.py -q -s -k RealRunDetectors - it prints each bot's catch rate and flag rate on the real run.
Remember: if a bot can tell the traps from the real values, or learn them from a score, the review proves nothing.
