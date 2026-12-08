# STATE (newest first; Claude Code keeps this <= 40 lines; Hil re-uploads it to the Claude Project after each milestone)

## 2026-12-08 — T-100 (C4.8: hidden from the start, one result per assignment, traps tested on the real forced queue) — done (full suite OK, exit 0; the "Ran N" line was cut off by `tail`, so no count; accept pytest set 203 passed, vitest 46)
- **Hiding:** queue values are hidden from the moment the queue is built (every run with a RENDER row and no finished review), for everyone; an unreadable ledger = 503 (fail closed). A replaced session gets 409 `SESSION_REPLACED` from `/summary` and `/finish`; blind tries and locks count per assignment (read back from `REVIEW_BLIND` rows, so a restart keeps them). Pre-assignment, 2000-probe re-sign-in and blind-reset bots all fail; each has a "works when unprotected" check.
- **Traps:** siblings leave out the item's own source row; traps copy the queue's own items per group (shares of ends/ties/inside/repeats, visible range, page repeats, distance to median and nearest sibling). 11 bots on the real run's 30-chip forced queue, 300 seeds: all within 5 points (worst +2.2).
- **Decisions:** logistic bot split by ITEM (a session split memorises the fixed true values: shown in a test); T-099's logistic test moved to the same split; RouteWalk `trailing_zero` strict again; an unbuildable unassigned queue is skipped until restart (fail-open for that run); digit count no longer kept when a pool exists (decimals are).
- **Flags:** TESTS REMOVED/renamed in `tests/test_api_review.py`, `_t099.py` (hidden-before-session rewrites, logistic split).

## 2026-12-07 — T-099 (C4.8: review assignments, no score oracle, realistic traps) — done (suite run in T-100)
- **Assignment:** `python -m ectd_engine.api.review assign --run R --user U` logs `REVIEW_ASSIGNED`; values are hidden from then until a finish row names it; one finished attempt per assignment; no assignment = 409 at sign-in. `/finish` and `/summary` return only PASS or FAIL; counts live in the ledger row and the admin `report` CLI (never in `/runs`). Traps are seeded on user + fact-set hash, not run id. A wrong blind entry is a miss even if the item is then rejected.
- **Traps:** copy the group's shape (min/max end, repeats, gap, last digit). 10 bots on the real run (66 numbers, 3 groups of 20), 300 seeds: all within 5 points (worst +4.8). Oracle bot: 0 of 3 found with PASS/FAIL only (3 of 3 when counts show). Mask: comma decimals, exponent, dict keys, glued numbers; 406 for other body types; clean 503 when the users table is missing.
- **Flag:** TESTS REMOVED/renamed in `tests/test_api_review.py` (sibling and blind tests rewritten on purpose).

## 2026-12-07 — T-098 (C4.8: challenge items unbeatable without the source) — done
- **Sessions:** one open session per user and run; traps fixed per user and run by an HMAC seed; items carry opaque `i-` refs. Four detector bots, 600 sessions: all within 5 points (max +1.4). Mask is number-aware; independent `RouteWalk` (19 GET routes, 0 leaks).

## Older tasks (T-097 and earlier)
Trimmed on 2026-12-08 to keep this file <= 40 lines. Full entries: `git log -p -- STATE.md` (last full copy is in commit `ce6f172` and before).
