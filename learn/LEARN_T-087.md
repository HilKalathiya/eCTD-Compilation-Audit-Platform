# LEARN T-087 - A local door for data, and signatures that break if the file changes
Built: A small web server (API) on this PC only. It shows runs, sections, facts, sources and verdicts, and records a signature (who, when, meaning, file fingerprint) in the ledger.
Why this way: The signature stores the docx fingerprint, so editing the file later makes the approval stop counting. We did NOT keep a "signed" flag in a normal table, because anyone could flip it; the ledger rows are chained and checked.
New words: API = a door a program uses to ask another program for data; scrypt = a slow password scrambler that makes guessing hard; Part 11 = US rule for electronic records and signatures
Look at: ectd_engine/api/app.py - `approval_state` is the whole approval rule in one place
Try it: python -m pytest tests/test_api.py -q - 26 passed (Postgres must be up)
Remember: A signature is only worth something if it is tied to the exact file and the password is asked again every time.
