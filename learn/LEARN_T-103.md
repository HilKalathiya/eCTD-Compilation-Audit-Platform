# LEARN T-103 - Traps made only from real numbers
Built: the section tests are green again, and a wrong "trap" number is now always a real number taken from the fact store (never made up).
The trap gate still fails, so nothing was committed.
Why this way: we tried "match one exact look", then "fit odds per look feature". The fit is the better one. We did NOT make up numbers near the true one, because their digits give them away.
New words: fact store = the list of real numbers the engine knows; look feature = one visible habit of a number (at an end, ends in 0 or 5).
Look at: docs/UI.md "Known limits" - the table shows which bots still tell traps from real items.
Try it: python -m unittest tests.test_api_section - 46 tests, OK.
Remember: with only about 14 real numbers to pick from, a trap cannot copy every habit that real numbers have.
