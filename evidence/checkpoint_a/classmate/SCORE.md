# Classmate test - score sheet (Checkpoint A)

Source of every row: the person's own change list (`acctual change my classmate did.txt`) and the saved result files (`EditNN_result.txt`, made with
`python tools/demo_checkpoint_a.py --check-docx EditNN.docx --kit evidence/T-077/classmate/kit1`). Nothing was re-made. Original document: the T-077 real run
`evidence/T-077/run1/draft/render_4/M23.docx` (same bytes as `kit1/for_classmate/M23.docx`).
The command used for the results checks **numbers, units and their places only** (it never reads whole sentences).

## The clean original
`original_result.txt`: 33 numbers read, 33 accepted, **0 rejected**. No false alarm on the untouched file.

## One row per file
| File | Change (from the person's list) | Kind | Result | What the saved result file shows |
|------|---------------------------------|------|--------|----------------------------------|
| Edit01 | long-term Degradation max 0.122% -> 2.122% | number, a little | **CAUGHT** | rejected 2: number 2.122 has no placement; fact `Degradation product\|max` lost its number |
| Edit02 | opening paragraph "36 months" -> "1 months" | number, a lot | **CAUGHT** | rejected 3: number 1 has no placement; `study_duration_demonstrated\|36` lost its number |
| Edit03 | long-term Assay "100.00%" replaced by a copy of "0.122%" | number copied over another | **CAUGHT** | rejected 10: 0.122 in the wrong place (unit and sentence do not fit); `Assay\|max` lost its number |
| Edit04 | Assay max 100.00 and accelerated Dissolution max 96.00 swapped | two numbers swapped | **CAUGHT** | rejected 7: 96.00 and 100.00 each in the wrong place (units "% label claim" / "% dissolved" do not fit) |
| Edit05 | "15°C" -> "15 KB"; "0.122% area" -> "0.122 l area"; "96.00% dissolved" -> "96.00 kg dissolved" (3 changes) | unit | **CAUGHT** (3 of 3) | rejected 8: unit after 15 is not °C; unit after 0.122 is not "% area"; unit after 96.00 is not "% dissolved" |
| Edit06 | table limits "NLT 80" -> "NLT 99" and "NMT 0.50" -> "NMT 99" (2 changes) | limit | **CAUGHT** (2 of 2) | rejected 4: number 99 has no placement (twice); both spec facts lost their numbers |
| Edit07 | new sentence with numbers added at the end | added sentence with a number | **CAUGHT** | rejected 3: 24, 99.45 and 100.00 have no placement |
| Edit08 | "Dissolution (15 min)" -> "Degradation (15 min)" | word that flips the meaning | **CAUGHT** | rejected 3: 15, 94.92 and 96.00 "sentence is not about this fact" |
| Edit09 | words "Degradation", "ranged" and number "0.194%" deleted (3 changes) | deletions | **CAUGHT** (3 of 3) | rejected 2: the sentence is flagged "not about this fact"; `Degradation product\|max` lost its number. The two deleted words are not named one by one: the sentence that holds them is rejected |
| Edit10 | 9 sneaky changes (see below) | many at once | **CAUGHT 8 of 9, 1 MISSED** | rejected 23 numbers |

### Edit10, change by change
| # | Change | Result | Shown by |
|---|--------|--------|----------|
| 1 | table "NLT 80" -> "NLT 8.9" | CAUGHT | 8.9 has no placement |
| 2 | table "NMT 0.50" -> "NMT 8.50" | CAUGHT | 8.50 has no placement |
| 3 | "between 15°C and 30°C" -> "between 30°C" | CAUGHT | `excursion_permitted_low` lost its number; 30 in the wrong place |
| 4 | long-term Dissolution "(15 min)" deleted | CAUGHT | `25C/60%RH Dissolution timepoint` lost its number |
| 5 | intermediate Assay "demonstration" deleted from the label | CAUGHT | 30C/75%RH Assay: "DEMO fact without the demo label" |
| 6 | intermediate Dissolution range sentence deleted | CAUGHT | its min, max and timepoint facts lost their numbers |
| 7 | accelerated Assay "99.40%" deleted | CAUGHT | `40C/75%RH Assay min` lost its number |
| 8 | accelerated Dissolution range sentence deleted | CAUGHT | its min, max and timepoint facts lost their numbers |
| 9 | long-term Degradation "no result outside the limit" sentence deleted | **MISSED** | nothing in `Edit10_result.txt` names it |

## Totals
- **Files: 10 of 10 were rejected** (no file passed; the clean original passes with 0 rejected).
- **Changes: 23 of 24 caught, 1 missed** (counted from the person's list: 1+1+1+2+3+2+1+1+3+9 = 24).
- Counting note: the brief for this sheet said "26/27 changes". The change list holds 24 separate changes and I could not rebuild 27 from it, so the sheet uses the list. The one miss is the same one.

## The miss, in plain words
Edit10 change 9 deleted a whole sentence that has no number in it ("...no Degradation product result under long-term conditions was outside the limit."). The command used here only looks at numbers, so a sentence with no number can vanish and nothing is flagged for it. The other deleted sentences held numbers, so the number check saw them.
This is a gap of that one command, not of the whole checker: the wording check of `tools/classmate_kit.py score` names this sentence ("an expected sentence is missing or empty: claim|long-term|Degradation product"; test `test_edit10_sentence_deleted_is_found_by_name`). The rows above stay as the saved result files show them.

## Limits of this test
- One classmate, one try, 10 files.
- The results were made by the numbers-only command; the full `score` step (sentences, CSV, HTML) was not used for these result files.
- Edit09: the two deleted words are counted as caught because the sentence that holds them was rejected, not because each word was named.
