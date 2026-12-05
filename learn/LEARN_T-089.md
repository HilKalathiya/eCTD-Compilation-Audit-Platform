# LEARN T-089 - A web page that shows the dossier as a tree
Built: A new API call `GET /dossier` that works out status, proof score and owner for each section. A small web page (in `web/`) that only shows those answers.
Why this way: Python works out every score; the page just prints strings, so the page can never invent a number. We did NOT put the maths in the page (JavaScript), because the rule is that code on the trusted side computes values and the screen only displays them. We also did not use a UI kit: fewer packages to trust.
New words: React = a tool to build web pages from small parts; Vite = the tool that runs and builds the page; CORS = the browser rule about which page may read which server; lock file = the exact package versions, saved so every install is the same.
Look at: ectd_engine/api/dossier.py - `run_node` shows exactly when a section is BLOCKED, NEEDS_REVIEW or APPROVED.
Try it: python -m pytest tests/test_api_dossier.py -q - all pass, including the planted untraced number and edited docx.
Remember: the screen shows proof; it never makes it.
