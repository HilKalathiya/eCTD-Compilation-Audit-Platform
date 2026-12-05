# LEARN T-092 - Click a number, see where it came from
Built: Click any number in the section and a side panel shows the exact spreadsheet row (the cell lit up) or the PDF page.
A wrong number gets one button, "Use source value", which saves a new draft with the number read from the source.
Why this way: the page sends only the fact's id, never a value; the server looks the value up. We did NOT let the page send the corrected number, because then a typo could pass as "fixed".
The page also never sends a file path; it sends an id and the server picks the file from a short list.
New words: allowlist = a short fixed list of things that are allowed; sha256 = a fingerprint of a file (any change gives a new one); PDF.js = a program that draws PDF pages in the browser.
Look at: ectd_engine/api/evidence.py - describe() builds the row/page answer and refuses a changed file.
Try it: python -m unittest tests.test_api_evidence - it prints "every chip opens its source 30/30".
Remember: a number is trusted only after you have seen its source, and a fix comes from the source, never from typing.
