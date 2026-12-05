# LEARN T-091 - A chip is only a pointer
Built: The page now sends a number chip as just its fact id. The saved draft keeps only `[[fact id]]`, and the value is looked up again when it is read.
Why this way: We did NOT keep the value inside the saved chip and "check it later", because a kept value can be forged in the browser or in the file.
Also the chips must be the run's chips in the run's order, and a draft over 200 KB or 500 parts is refused at once.
New words: 413 = "too big" web answer; 400 = "bad request" web answer; lifecycle script = an npm command that runs by itself (like prepare or postinstall); pointer = a name that points to a value instead of holding it.
Look at: ectd_engine/api/section_doc.py - `precheck_draft` and `check_draft` (the four chip codes).
Try it: python -m pytest tests/test_api_section.py -q - all pass, including the forged 999 and the 201 KB body.
Remember: the browser may point at a fact, but only the store may say what the number is.
