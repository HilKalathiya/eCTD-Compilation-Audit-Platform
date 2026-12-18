# LEARN T-106 - A signature is refused while any check is red, and a signed copy can be proved later
Built: One server function lists every reason a section cannot be signed; /sign says no and names them. When it can be signed, the app saves a signed copy (the docx plus a manifest) that a command can check later.
Why this way: The server decides, not the browser, because a browser can be changed by anyone (the alternative: a button that greys itself from what the page sees). The copy's fingerprint is written in the ledger, so editing the copy OR the manifest is caught (the alternative: only hash the files, which would let someone rewrite both).
New words: manifest = a list of the files in a package with each file's fingerprint; fail closed = if a check cannot be worked out, the answer is "no"; export = the signed copy of the record
Look at: ectd_engine/api/app.py (sign_blockers) - one place lists all the reasons; ectd_engine/ledger/export.py - how the package is proved
Try it: python -m ectd_engine.ledger verify --export export/<run_id> - prints OK, and prints FAIL with a reason if one byte of the docx changes
Remember: A signature means "I checked this", so the program must refuse it while any check is red.
