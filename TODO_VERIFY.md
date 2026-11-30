# Beelingua Solver: To-Do + Verification Summary

## Current State (as of run_c21d.log exit)
- Solver entered exercise attempt 7 times without a recorded score → stopped at "6 attempts without recorded score" guard (new code in `beelingua_solver.py` lines ~6110-6128).
- The guard `_entries[_gk] > 6` prevents infinite re-entry loops on exercises the LMS bounces to intro card without persisting a score.
- Pagination fix: `get_pagination_overview` now keeps the longest run of consecutive question-number pills (≥3) instead of requiring a strict 1..N run starting at 1. This means partial strips like pills 3–30 survive rather than being zeroed.
- Navigation: `navigate_to_question_number` now includes a mouse-click fallback (`click_mouse` in `browse_backend.py`) that waits for two stable bounding-rect reads before clicking, fixing the scrolling-pill misfire.
- Submit gate: `is_ready_to_submit` now checks `not unfinished` before considering the exercise ready. Previously the solver would submit while Q8 and Q29 were still unanswered, get bounced to the intro card, and re-enter the same attempt forever.
- `is_ready_to_submit` also uses `has_submit_btn and active_q == total_q` (instead of `active_q == total_q and not unfinished`), letting the solver submit when all pills are green and Submit is visible.

## To-Do List (concrete next steps)
1. **Run the English C2.1 course end-to-end** with the new fixes (`--browser browse --course english --class-id a76b476c-e4af-461e-8610-911c2e8c3058`). Watch that:
   - Q8 and Q29 pills are answered (not skipped due to the old `unfinished` check).
   - Submit succeeds and the score-card-as-pagination bug no longer produces `Total=3 | Unfinished=[2,28,93]`.
   - The activity list advances to the next checkpoint/unit.
   - If the solver hits the 6-attempt re-entry guard, that's expected — it means the exercise is stuck and the map/next-unit logic should advance instead.
2. **Confirm the `_panel` assessment-history detection** still works on the intro card: `_panel` checks for `passing score` + `maximum attempt` text. The new `_intro` guard runs first and returns True if on the intro card with Continue button, so the old panel code is now a fallback.
3. **Verify the longest-run pagination** (≥3 pills) survives score-card digits. Run synthetic DOM probe: score card with "28 correct" should NOT be treated as a pagination run; the `get_pagination_overview` should keep only the actual question-number pills.
4. **Check the `_ANSWERS_SOLVED_TOTAL` counter** increments correctly when answers are saved, so the re-entry guard resets after a real score is recorded.
5. **Clean up debug probe files**: `_probe_now.py`, `_probe_state.py`, `_probe_q8.py`, `_answer_q29.py`, `_cp_dump.txt`, `_cp_probe.txt`, `_cp_probe2.txt`, `_dbg_cp*.py`, `_inspect.py`, `_dbg_tile.py`, `temp_listening_*.mp3`. These are untracked and shouldn't be committed.
6. **Optionally document the result-card guard** in AGENTS.md §7 and refresh the live status table in TODO.md.
7. **Run compile check**: `python -X utf8 -W error::SyntaxWarning -m py_compile beelingua_solver.py` → must pass clean.

## 2026-11-19 end-to-end run (browse backend + Groq ladder)

Command: `python -X utf8 beelingua_solver.py --browser browse --course english --class-id a76b476c-e4af-461e-8610-911c2e8c3058` (log: `run_c21e.log`).

- Class detection worked: C2.1 resolved to `a76b476c-...3058`, map read `Unit 2/8 | CP 1/3 | FT 0/1`.
- Groq tier is live and fast: every answer was `groq qwen/qwen3.8-27b` at ~0.21–0.37 s (no Gemini/OpenRouter fallback hit).
- **Run did not complete.** It entered exercise #1 (an Error Identification checkpoint) once and then looped on Q1 for ~40 minutes: 40 `STALE LOOP DETECTED` events, alternating `Unfinished=[1, 5]`, never reaching Submit (`SubmitVisible=False`) and never advancing the activity list or the map.
- Root cause is answer selection, not the stale-loop guard: the scraped choices include a composite container pill whose text is the whole annotated sentence (`'A\n|\nWe ... accounts, should we?'`). Groq echoes that shape, the parser returns it as the pick, and the click lands on the container instead of a letter. All of A–E get recorded as tried, so the question can never be answered and Q1 is re-targeted after every navigation to Q5.
- The same Q1 loop appears in the older Gemini-era logs (`solver_final.txt`, `solver_rerun.txt`, ...), so it predates the Groq ladder; it is not a regression from this change.
- Suggested next fix: drop pills whose text contains more than one `A–E` marker, and treat a Groq reply that is not a single letter/label as unusable (fall through to the next tier) instead of substring-matching it.

## Verification Checklist (what's been confirmed)
- [x] `python -X utf8 -W error::SyntaxWarning -m py_compile beelingua_solver.py` → clean
- [x] `python -X utf8 -W error::SyntaxWarning -m py_compile browse_backend.py` → clean
- [x] Synthetic DOM probe: score card → `result_seen: true, score: 93, total: 0` (old bug path no longer triggers)
- [x] Live checkpoint URL parses `Total=30 | all 1..30 | active=Q8 | rendered=Q8` (via `get_pagination_overview`)
- [x] Live checkpoint URL: nav to Q29/Q8/Q17 all return True and land correctly
- [x] Live checkpoint URL: 3 pills + Save & Next → `total: 3, result_seen: false` (correctly identifies exercise-in-progress)
- [x] Gappy digits (only 2 pills) → `total: 0` (no false pagination from partial strips)
- [x] Browse backend mouse-click `click_mouse` with two-stable-read wait works for pills
- [x] `is_ready_to_submit` now checks `not unfinished` before submitting (fixes the submit-while-unanswered loop)
- [x] Re-entry guard: `_entries[_gk] > 6` stops after 6 attempts without a recorded score
- [x] Real end-to-end run of English C2.1 attempted (2026-11-19, browse + Groq) — blocked by the Q1 Error Identification loop described above; Submit/map advance not reached
- [x] All temporary probe/debug files and `temp_listening_*.mp3` removed from repo root

## Known Limitations
- The 6-attempt re-entry guard stops progress on exercises the LMS bounces to intro card without recording a score. This is intentional — the activity list should then advance to the next exercise. If the user wants the solver to keep trying those exercises, the guard threshold or logic can be adjusted.
- Final Test (FT) gate is preserved: the solver stops before FT as designed.
- Audio questions and grouped reading pages may still need hand-crafted answers; the AI fallback ladder is in place but quota-dependent.