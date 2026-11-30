# LEARN T-078 - Save the classmate result and stop the false alarms
Built: the classmate's 10 edited files, their results and a score sheet are saved in evidence/checkpoint_a/classmate/. The wording check no longer cries wolf on the clean document.
Why this way: we did NOT write 26/27 on the score sheet because the person's list holds 24 changes (23 caught, 1 missed); a score must come from the files, not from a number we expected. We added only the ONE exact sentence shape the demo writes since T-077 (label + lower-case study sentence); we did NOT loosen the pattern list (tests show nearby wordings are still refused).
New words: false alarm = a clean file the checker wrongly flags; score sheet = one row per edited file with caught or missed.
Look at: tools/classmate_kit.py - classify_sentence, the only place the new shape is allowed.
Try it: python tools/demo_checkpoint_a.py --check-docx evidence/checkpoint_a/classmate/Edit10.docx --kit evidence/checkpoint_a/classmate/kit1 - "rejected: 23".
Remember: the one miss was a sentence with no number in it; a check that only reads numbers cannot see it go.
