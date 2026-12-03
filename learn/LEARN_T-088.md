# LEARN T-088 - Sign only good records, stop password guessing, same fingerprints everywhere
Built: POST /sign now refuses (409) unless the run verifies and the Word file on disk is the exact recorded one. Five wrong passwords lock a user for 15 minutes, and every failure is written to the ledger.
Also: every evidence file is written with plain LF line ends, so a fresh git clone gives the same fingerprint (hash) the ledger holds.
Why this way: the lock count is read from the ledger rows, not kept in memory. The alternative (a counter in the program) forgets everything when the server restarts, and leaves no proof. Old files with the wrong line ends are NOT rewritten (the ledger is append-only); they sit on a named KNOWN list instead.
New words: lockout = a temporary block after too many wrong tries; LF/CRLF = two ways to end a text line (Linux/Mac vs Windows); append-only = rows are only added, never changed.
Look at: tests/test_evidence_hashes.py - the KNOWN list, and the test that fails if a new file is not on it.
Try it: python -m ectd_engine.ledger verify --run run-af661ef4fddb - prints OK and exit 0 (the T-088 mock run).
Remember: a signature on a record that is already broken should never be written at all.
