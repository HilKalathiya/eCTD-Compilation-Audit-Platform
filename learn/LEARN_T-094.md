# LEARN T-094 - The highlight check reads the meaning, not only the number
Built: The check of a lit cell now also compares the limit direction, the test name and the storage word with the fact.
The checklist counts now follow the draft answer, so the amber state is counted after a fix click.
Why this way: We did NOT just compare numbers, because "not more than 80" and "not less than 80" share 80 but mean the opposite.
The words are mapped by a short fixed list (allowlist), so an unknown word fails instead of passing by luck.
New words: direction = is the limit a floor (min) or a ceiling (max); allowlist = the only words that are accepted, all others fail.
Look at: ectd_engine/api/evidence.py - check_highlight now returns a reason that starts with its code (LIMIT_DIRECTION, ATTRIBUTE, CONDITION, CONDITION_ORDER).
Try it: python -m pytest tests/test_api_evidence.py -q -k t094 - 2 tests pass; each planted cell fails with its own reason.
Remember: A check that only compares numbers cannot see a flipped meaning.
