# Architecture

Local chess workspace: a Python `http.server` backend driving Leela (lc0, CUDA or CPU) and the
Maia human-move nets, plus a vanilla-JS frontend in `web/`.

The rule this layout enforces: **every chess judgement has exactly one implementation.**
One search service, one move grader, one rating module. HTTP handlers and UI code only
call these; they never re-derive a verdict, an accuracy, or a rating on their own.

## Backend modules

| Module | Owns | Must not |
| --- | --- | --- |
| `engine.py` | The Leela process: lazy start, lock, crash-restart retry, **named search budgets**, the per-position line cache, engine status for the UI. | Know about grades, games, HTTP. |
| `maia_engine.py` | The Maia process: per-rating move probabilities, human-like move sampling. | Compute ratings (that is `rating.py`). |
| `grading.py` | **The single move grader** (`grade_move`) and all accuracy math (`win_percent`, move accuracy, weighted game accuracy). Classes, labels, symbols-free explanations. Book / tablebase / Maia-difficulty rules live here. | Run searches itself — it receives lines. |
| `rating.py` | **Everything Elo**: Maia strength estimate, accuracy→rating, Lichess↔Chess.com conversion, bot level profiles (incl. "is this a Maia level"), Glicko-1 math used by puzzles. | Touch engines or the DB. |
| `review_engine.py` | Whole-game review: gathers lines per ply via `engine.py`, extras (Maia policies, tablebase, book), calls `grade_move` per ply, aggregates the summary via `grading`/`rating`. | Contain its own classification thresholds. |
| `bot_engine.py` | Choosing the bot's move for a level (Maia sample or Leela temperature sampling), returning the eval rows for the graph. | Contain rating curves (from `rating.py`). |
| `training.py` | Saved games, the background review worker, puzzle/opening endpoints' logic, Lichess / Chess.com imports. | Grade moves itself. |
| `puzzles.py` | SQLite store: games, puzzles, spaced repetition, puzzle rating persistence (math from `rating.py`). | — |
| `openings.py`, `tablebase.py`, `game_review.py`, `recognition.py` | Opening book, Syzygy client, Chess.com archive/PGN, board vision. | — |
| `web_app.py` | HTTP only: routing, request validation, JSON. Each handler is a few lines calling the modules above. | Engine retry loops, classification, rating math. |

### Search budgets (engine.py)

All searches go through `engine.lines(board, budget, ...)` / `engine.score_move(board, move, budget)`:

| Budget | Used by |
| --- | --- |
| `quick` / `standard` / `deep` | Scanner and review "Analysis" tab (time-based, multipv 3). |
| `insight` | Play-Bot coach and Ctrl top-moves hint use the same search budget and replay the same move history. Also used for review "Retry" grading and puzzle alternative checks. |
| `review` / `background` | Full-game review (interactive / background worker). |
| `bot` | Evaluation rows behind bot moves. |

Node-budget analysis reuses cached searches at least as deep and wide when the position
and move history match. Bot move selection has separate cache entries. Analysis candidates are
ranked by eval (Leela's MultiPV order breaks ties). Time-based searches are never cached.

Fixed-node searches use one Leela search thread. Timed searches keep the engine's
automatic thread count. Cached responses can return while a UCI search is running.
Full review gathers Maia and tablebase data while Leela evaluates the game, then uses
all three inputs to grade the moves.

### Move grade contract (grading.py → JSON)

Every graded move carries the same fields. Coach verdicts, review retries and puzzle
alternative checks return them as a `grade` object; review timeline items are the move
record with these fields flattened in (plus `tablebase`). The frontend reads both through
`gradeOf()`. The coach and review share grading rules. The final class can depend on
context, such as the Maia level or an exact tablebase result.

```json
"grade": {"class": "inaccuracy", "label": "Inaccuracy", "explanation": "…", "win_loss": 9.4,
          "cp_loss": 61, "accuracy": 71.2, "best_move": "g1f3", "best_san": "Nf3",
          "engine_best": false}
```

`class` ∈ brilliant, great, best, excellent, good, book, inaccuracy, mistake, miss, blunder.
`engine_best` records whether the played move was Leela's first choice before any
tablebase override. The coach and review can show both facts as `Best move · Great`.
"Walks into mate" is a `blunder` with an explanation — there is no separate kind.

## Frontend (`web/`)

Classic scripts sharing one global scope, loaded in order by `index.html`:

| File | Owns |
| --- | --- |
| `js/core.js` | `$`, `api`, `element`, `sleep`, constants (`clsMeta`), formatting helpers, `gradeBadge()`. |
| `js/board.js` | Board rendering, arrows, drag/drop, input dispatch, player strips, eval bar, `drawEvalGraph()` (one graph renderer for review + play), `candidateList()`. |
| `js/scanner.js`, `js/review.js`, `js/play.js`, `js/puzzles.js`, `js/library.js` | One feature each: state, render, handlers. |
| `js/app.js` | Routing (`setPage`), top-level `render()`, `init()`. |

UI copy rule: labels name things; the UI shows state instead of explaining it.
