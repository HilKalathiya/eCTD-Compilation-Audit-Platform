# LEARN T-097 - Hide the answer everywhere, and make the traps blend in
Built: While a review is open, one gate on every answer of the server blanks any number the reviewer is being tested on.
The planted wrong values now come from the same family of numbers (same test, same unit), so they look like their neighbours.
Why this way: We did NOT hide values page by page: a block-list always misses the next page. One gate plus a test that walks every route finds a leak by itself.
We did NOT keep the random +/-10% wrong values: next to its neighbours a lone value can stick out, and a bot that spots outliers would win.
New words: middleware = one gate every request passes through; allow-list = the only doors that may show a value; MAD = a measure of how spread out numbers are.
Look at: ectd_engine/api/review.py - mask_response (the rules) and perturb (siblings give the range).
Try it: python -m pytest tests/test_api_review.py -q -s -k "route_walk or mad_bot" - it prints routes called / leaks and the two bot rates.
Remember: a blind test is only as blind as the least guarded page.
