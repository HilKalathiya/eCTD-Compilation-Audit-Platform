# LEARN T-098 - Make the planted wrong values impossible to spot without the source
Built: The review page now shows the same planted wrong numbers every time one person reviews one run, and hides every item behind a random per-session name.
The wrong numbers copy how real numbers behave (repeats, gaps). Every number form is hidden from other routes, and a separate test hunts for leaks.
Why this way: A new random draw each session lets a bot compare sessions and spot what changes; a fixed secret draw (HMAC = a keyed fingerprint) gives it nothing. We did NOT block a second sign-in (a closed tab would lock the person out); the old session just closes.
New words: opaque ref = a random name that says nothing about the item; detector bot = a script that tries to guess the planted values from patterns; HMAC = a fingerprint made with a secret key.
Look at: tests/test_api_review_t098.py - the four bots, each with a "can it fire?" check.
Try it: python -m pytest tests/test_api_review_t098.py -q -s - you see each bot's catch rate next to its false-alarm rate.
Remember: A trap only works if nothing on the page, in any route, or in any pattern gives the answer away.
