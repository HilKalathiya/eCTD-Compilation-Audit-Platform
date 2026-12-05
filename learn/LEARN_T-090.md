# LEARN T-090 - A page where every number is a locked pointer to a fact
Built: Click a section and you get an editor. Each number is a coloured "chip" you cannot type over; green = matches its source, red = it does not.
Why this way: The server (Python) decides every chip colour and which typed digits are wrong; the page only draws them. We did NOT copy the digit rule into JavaScript, because two copies of a rule drift apart.
Why a chip is an "atom": an atom has no inside, so there is no place to put a cursor and change its digits.
New words: chip = a number in the text that points to a fact id; atom = an editor piece that cannot be edited from inside; dry run = a check that saves nothing.
Look at: ectd_engine/api/section_doc.py - chip_state() holds all five states in one short function.
Try it: python -m pytest tests/test_api_section.py -q - all pass; each chip state has its own planted test.
Remember: a number you can type is a number nobody traced.
