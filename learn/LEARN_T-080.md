# LEARN T-080 - A logbook that shows if anyone edits it
Built: Every event is a database row that holds the fingerprint of the row before it, plus a signature made with a secret key. A `verify` command re-checks it all.
Why this way: We keep the key and the anchor files outside the database, so a database admin cannot quietly rewrite history. We did NOT choose "trust the database trigger alone", because an admin can switch a trigger off.
New words: hash chain = each row holds the fingerprint of the previous row; HMAC = a fingerprint that needs a secret key; anchor = a read-only note outside the database that pins one row; KMS = a key-safe service (ours is only a local stand-in)
Look at: ectd_engine/ledger/core.py - `verify_rows` checks seq, link, hash, signature in that order
Try it: python -m pytest tests/test_ledger.py -q -k planted - 8 planted tampering cases (plus 1 check that their reasons all differ), each fails with its own reason
Remember: Changing one page breaks every page after it, and only the key holder can fix the fingerprints.
