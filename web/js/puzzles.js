"use strict";

const META_THEMES = new Set(["short", "long", "veryLong", "oneMove", "crushing", "advantage", "equality", "master",
  "masterVsMaster", "superGM", "middlegame", "opening", "endgame", "mix", "playerGames"]);

function themeName(theme) {
  return theme.replace(/([a-z])([A-Z0-9])/g, "$1 $2").replace(/In(\d)/, " in $1").replace(/^./, c => c.toUpperCase())
    .replace(/ (\w)/g, (m, c) => " " + c.toLowerCase());
}

function makePuzzleState() {
  return {
    ...makeView(initialPos), mode: "adaptive", theme: "", current: null, step: 0, status: "idle", busy: false,
    failed: false, recorded: false, hint: 0, solutionShown: false, startedAt: 0, exclude: [], overview: null,
    feedback: null, result: null, alt: null, themesLoaded: false, families: null, entered: false,
    rush: {active: false, score: 0, lives: 3, index: 0, endsAt: 0, timer: null},
    opening: {family: "", color: "white", path: [], drill: null, active: false, wrong: null, correct: 0, mistakes: 0, lines: 0}
  };
}

function puzzleCanMove() {
  return Boolean(puz && puz.status === "playing" && !puz.busy);
}

function puzzleTurnText(position) {
  if (!puz) return "";
  if (puz.status === "loading") return "Loading…";
  if (puz.status === "opponent") return "Opponent is replying…";
  if (puz.status === "solved") return puz.mode === "openings" ? "Line complete" : "Solved";
  if (puz.status === "failed") return "Solution";
  if (puz.status === "playing") return sideName(position.turn) + " to move" + (puz.mode === "openings" ? " · play the book move" : " · find the best move");
  return sideName(position.turn) + " to move";
}

function puzzleExpected() {
  if (puz.mode === "openings") return puz.opening.drill?.user_turn ? puz.opening.drill.moves.map(move => move.uci) : [];
  return puz.current && puz.status === "playing" ? [puz.current.solution[puz.step]] : [];
}

function puzzleMarkFor(square) {
  if (!puz || puz.status !== "playing" || puz.hint < 1) return null;
  return puzzleExpected().some(uci => uci.slice(0, 2) === square) ? "green" : null;
}

function puzzleArrowItems() {
  if (!puz) return [];
  const items = [];
  if (puz.status === "playing" && puz.hint >= 2) {
    for (const uci of puzzleExpected()) items.push({move: uci, color: "#22c55e", width: 18, opacity: ".85"});
  }
  if (puz.mode === "openings" && puz.opening.wrong && puz.status === "playing") {
    for (const uci of puzzleExpected()) items.push({move: uci, color: "#3b82f6", width: 16, opacity: ".8"});
  }
  return items;
}

async function refreshPuzzleOverview() {
  try {
    puz.overview = await api("puzzles/overview");
  } catch (error) {
    puz.overview = {error: error.message};
  }
  if (page === "puzzles") render();
  const busy = puz.overview?.import?.status === "running" || puz.overview?.worker?.status === "analyzing";
  clearTimeout(puz.overviewTimer);
  if (busy && page === "puzzles") puz.overviewTimer = setTimeout(refreshPuzzleOverview, 2500);
}

async function loadThemes() {
  if (puz.themesLoaded) return;
  try {
    const result = await api("puzzles/themes");
    const list = result.themes.filter(item => !META_THEMES.has(item.theme));
    $("puzzle-theme").replaceChildren(...list.map(item => {
      const option = element("option", "", themeName(item.theme) + " · " + item.count.toLocaleString());
      option.value = item.theme;
      return option;
    }));
    puz.themesLoaded = Boolean(list.length);
    if (!puz.theme && list.length) puz.theme = list.find(item => item.theme === "fork")?.theme || list[0].theme;
    $("puzzle-theme").value = puz.theme;
  } catch { /* shown via empty state */ }
}

async function loadFamilies() {
  if (puz.families) return;
  try {
    const result = await api("openings/families");
    puz.families = result.families;
    $("opening-list").replaceChildren(...result.families.map(item => {
      const option = element("option");
      option.value = item.family;
      option.label = item.eco + " · " + item.moves + " · " + item.lines + " lines";
      return option;
    }));
  } catch (error) {
    puz.feedback = {kind: "bad", text: error.message};
  }
}

function enterPuzzles() {
  if (!puz) return;
  refreshPuzzleOverview();
  if (!$("cc-username").value) $("cc-username").value = loadedUser || $("username").value || "";
  if (!puz.entered) {
    puz.entered = true;
    setPuzzleMode(puz.mode);
  }
}

function resetPuzzleBoard() {
  puz.token = (puz.token || 0) + 1;  // invalidates every in-flight puzzle/drill/reveal request
  puz.current = null;
  puz.step = 0;
  puz.hint = 0;
  puz.failed = false;
  puz.recorded = false;
  puz.solutionShown = false;
  puz.result = null;
  puz.alt = null;
  puz.busy = false;
  selectedSquare = null;
  clearAnnotations();
}

async function setPuzzleMode(mode) {
  if (puz.rush.active && mode !== "rush") endRush("Rush stopped");
  puz.mode = mode;
  puz.opening.active = false;
  resetPuzzleBoard();
  puz.feedback = null;
  if (mode === "theme") {
    await loadThemes();
    if (!puz.themesLoaded) {
      puz.status = "empty";
      puz.feedback = {kind: "info", text: "No themes available"};
      render();
      return;
    }
  }
  if (mode === "openings") {
    puz.status = "idle";
    puz.pos = initialPos;
    puz.last = null;
    puz.flipped = puz.opening.color === "black";
    render();
    await loadFamilies();
    render();
    return;
  }
  if (mode === "rush") {
    puz.status = "idle";
    puz.pos = initialPos;
    puz.last = null;
    render();
    return;
  }
  loadPuzzle();
}

async function loadPuzzle() {
  if (puz.mode === "openings") return restartOpeningLine();
  if (puz.mode === "rush" && !puz.rush.active) return;
  resetPuzzleBoard();
  const token = puz.token;
  puz.status = "loading";
  puz.feedback = null;
  render();
  const mode = puz.mode;
  try {
    const result = await api("puzzles/next", {
      mode: mode === "rush" ? "rush" : mode, theme: mode === "theme" ? puz.theme : null,
      exclude: puz.exclude, rush_index: puz.rush.index
    });
    if (puz.token !== token) return;
    const puzzle = result.puzzle;
    if (!puzzle) {
      puz.status = "empty";
      puz.feedback = {kind: "info", text: "No puzzles available"};
      render();
      return;
    }
    puz.current = puzzle;
    puz.exclude = [...puz.exclude.slice(-150), puzzle.id];
    puz.flipped = puzzle.color === "black";
    if (puzzle.setup) {
      puz.pos = puzzle.start;
      puz.last = null;
      puz.status = "opponent";
      render();
      await sleep(500);
      if (puz.token !== token) return;
      puz.pos = puzzle.position;
      puz.last = puzzle.setup.move;
    } else {
      puz.pos = puzzle.position;
      puz.last = null;
    }
    puz.status = "playing";
    puz.startedAt = performance.now();
    render();
  } catch (error) {
    if (puz.token !== token) return;
    puz.status = "empty";
    puz.feedback = {kind: "bad", text: error.message};
    render();
  }
}

function restartCurrentPuzzle() {
  const puzzle = puz.current;
  if (!puzzle) return;
  puz.token = (puz.token || 0) + 1;  // stops a running solution reveal
  puz.busy = false;
  puz.step = 0;
  puz.hint = 0;
  puz.alt = null;
  puz.pos = puzzle.position;
  puz.last = puzzle.setup ? puzzle.setup.move : null;
  puz.status = "playing";
  puz.feedback = {kind: "info", text: "Unrated retry"};
  selectedSquare = null;
  render();
}

async function recordPuzzle(success) {
  const puzzle = puz.current;
  if (!puzzle || puz.recorded) return;
  puz.recorded = true;
  const rated = puz.mode !== "rush" && puz.hint === 0 && !puz.solutionShown;
  try {
    puz.result = await api("puzzles/result", {
      id: puzzle.id, success, rated, mode: puz.mode, themes: puzzle.themes,
      time_ms: Math.round(performance.now() - puz.startedAt)
    });
  } catch { puz.result = null; }
  if (page === "puzzles") render();
  refreshPuzzleOverview();
}

async function playPuzzleMove(uci) {
  if (puz.mode === "openings") return playOpeningMove(uci);
  const puzzle = puz.current;
  if (!puzzle || puz.status !== "playing" || puz.busy) return;
  const expected = puzzle.solution[puz.step];
  const before = {pos: puz.pos, last: puz.last};
  const token = puz.token;
  puz.busy = true;
  selectedSquare = null;
  let moved;
  try {
    moved = await api("move", {fen: puz.pos.fen, move: uci});
  } catch (error) {
    if (puz.token !== token) return;
    puz.busy = false;
    status(error.message);
    render();
    return;
  }
  if (puz.token !== token) return;
  let correct = uci === expected || moved.position.outcome?.reason === "Checkmate";
  if (!correct && puzzle.source === "game") {
    puz.pos = moved.position;
    puz.last = uci;
    puz.feedback = {kind: "info", text: "Checking " + moved.san + " with Leela…"};
    render();
    let checkFailed = false;
    try {
      const check = await api("puzzles/check", {fen: before.pos.fen, move: uci, best: expected});
      if (check.ok) {
        correct = true;
        puz.alt = {san: moved.san, best: check.best_san};
      }
    } catch { checkFailed = true; }
    if (puz.token !== token) return;
    if (checkFailed) {  // Leela unavailable: don't count it as a miss
      puz.pos = before.pos;
      puz.last = before.last;
      puz.busy = false;
      puz.feedback = {kind: "info", text: "Couldn't verify " + moved.san + " with Leela right now. Try again."};
      render();
      return;
    }
  }
  puz.pos = moved.position;
  puz.last = uci;
  if (correct) {
    puz.step++;
    if (puz.step >= puzzle.solution.length || puz.alt) {
      puz.busy = false;
      return puzzleSolved();
    }
    puz.status = "opponent";
    puz.feedback = {kind: "good", text: moved.san + " · Correct"};
    render();
    await sleep(420);
    if (puz.token !== token) return;
    const reply = puzzle.solution[puz.step];
    try {
      const answered = await api("move", {fen: puz.pos.fen, move: reply});
      if (puz.token !== token) return;
      puz.pos = answered.position;
      puz.last = reply;
      puz.step++;
    } catch (error) {
      if (puz.token !== token) return;
      restartCurrentPuzzle();
      puz.feedback = {kind: "bad", text: "The opponent's reply failed (" + error.message + "). The puzzle was reset."};
      render();
      return;
    }
    puz.busy = false;
    if (puz.step >= puzzle.solution.length) return puzzleSolved();
    puz.status = "playing";
    render();
    return;
  }
  // Wrong move
  puz.failed = true;
  recordPuzzle(false);
  if (puz.mode === "rush") {
    puz.busy = false;
    return rushMiss(moved.san);
  }
  puz.feedback = {kind: "bad", text: moved.san + " · Incorrect"};
  render();
  await sleep(700);
  if (puz.token !== token) return;
  puz.pos = before.pos;
  puz.last = before.last;
  puz.busy = false;
  render();
}

function puzzleSolved() {
  puz.status = "solved";
  if (!puz.recorded) recordPuzzle(!puz.failed);
  let text = puz.failed ? "Solved after retry" : "Correct!";
  if (puz.alt) text = puz.alt.san + " also works · Engine: " + puz.alt.best;
  puz.feedback = {kind: puz.failed ? "info" : "good", text};
  render();
  if (puz.mode === "rush") rushHit();
}

async function showPuzzleSolution() {
  if (puz.mode === "openings") {
    puz.hint = 2;
    render();
    return;
  }
  const puzzle = puz.current;
  if (!puzzle || !["playing", "opponent"].includes(puz.status) || puz.busy) return;
  puz.solutionShown = true;
  puz.failed = true;
  recordPuzzle(false);
  puz.status = "failed";
  puz.busy = true;
  const token = puz.token;
  const sans = [];
  while (puz.step < puzzle.solution.length && puz.token === token) {
    const move = puzzle.solution[puz.step];
    try {
      const moved = await api("move", {fen: puz.pos.fen, move});
      if (puz.token !== token) return;
      puz.pos = moved.position;
      puz.last = move;
      sans.push(moved.san);
    } catch { break; }
    puz.step++;
    puz.feedback = {kind: "info", text: "Solution: " + sans.join(" ")};
    render();
    await sleep(550);
  }
  if (puz.token !== token) return;
  puz.busy = false;
  render();
}

// --- Rush -------------------------------------------------------------------

function startRush() {
  clearInterval(puz.rush.timer);
  puz.rush = {active: true, run: (puz.rush.run || 0) + 1, score: 0, lives: 3, index: 0,
    endsAt: performance.now() + 180000, timer: setInterval(rushTick, 200)};
  puz.feedback = null;
  loadPuzzle();
}

function rushTick() {
  const left = Math.max(0, puz.rush.endsAt - performance.now());
  $("rush-time").textContent = formatClock(left);
  $("rush-time").classList.toggle("low", left < 20000);
  if (left <= 0) endRush("Time's up");
}

function rushLive(run) {
  return puz.rush.active && puz.rush.run === run && performance.now() < puz.rush.endsAt;
}

function rushHit() {
  const run = puz.rush.run;
  if (!rushLive(run)) return;
  puz.rush.score++;
  puz.rush.index++;
  render();
  setTimeout(() => { if (rushLive(run)) loadPuzzle(); }, 350);
}

function rushMiss(san) {
  const run = puz.rush.run;
  if (!rushLive(run)) return;
  puz.rush.lives--;
  puz.rush.index++;
  puz.status = "failed";
  puz.feedback = {kind: "bad", text: san + " · Incorrect"};
  render();
  if (puz.rush.lives <= 0) return endRush("Out of lives");
  setTimeout(() => { if (rushLive(run)) loadPuzzle(); }, 700);
}

async function endRush(reason) {
  if (!puz.rush.active) return;
  clearInterval(puz.rush.timer);
  puz.rush.active = false;
  puz.token = (puz.token || 0) + 1;  // late move/puzzle responses can't change the final score
  puz.busy = false;
  puz.status = "rush-done";
  const score = puz.rush.score;
  puz.feedback = {kind: "info", text: reason};
  try { await api("puzzles/result", {id: "RUSH", success: true, rated: false, mode: "rush", rush_score: score}); } catch { /* ignore */ }
  refreshPuzzleOverview();
  render();
}

// --- Opening trainer ----------------------------------------------------------

function failedOpeningPaths(family) {
  try { return JSON.parse(localStorage.getItem("opening-failed:" + family) || "[]"); } catch { return []; }
}

function saveFailedOpeningPaths(family, list) {
  try { localStorage.setItem("opening-failed:" + family, JSON.stringify(list.slice(-200))); } catch { /* ignore */ }
}

function startOpeningDrill() {
  const family = $("opening-family").value.trim();
  const known = puz.families?.find(item => item.family.toLowerCase() === family.toLowerCase());
  if (!known) {
    puz.feedback = {kind: "bad", text: "Pick an opening from the list."};
    render();
    return;
  }
  $("opening-family").value = known.family;
  puz.opening = {...puz.opening, family: known.family, path: [], drill: null, active: true, wrong: null, correct: 0, mistakes: 0, lines: 0};
  restartOpeningLine();
}

function restartOpeningLine() {
  const opening = puz.opening;
  if (!opening.family) return;
  resetPuzzleBoard();
  opening.path = [];
  opening.wrong = null;
  opening.active = true;
  puz.flipped = opening.color === "black";
  puz.pos = initialPos;
  puz.last = null;
  puz.feedback = null;
  drillStep();
}

async function drillStep() {
  const opening = puz.opening;
  const family = opening.family;
  const token = puz.token;
  puz.status = "loading";
  render();
  let drill;
  try {
    drill = await api("openings/drill", {family, path: opening.path, color: opening.color});
  } catch (error) {
    if (puz.token !== token) return;
    puz.status = "idle";
    puz.feedback = {kind: "bad", text: error.message};
    render();
    return;
  }
  if (puz.token !== token || puz.mode !== "openings") return;
  opening.drill = drill;
  puz.pos = drill.position;
  if (drill.complete || !drill.moves.length) {
    opening.active = false;
    opening.lines++;
    puz.status = "solved";
    puz.feedback = {kind: "good", text: "Line complete"};
    render();
    return;
  }
  if (!drill.user_turn) {
    puz.status = "opponent";
    render();
    await sleep(450);
    if (puz.token !== token) return;
    const failed = failedOpeningPaths(family);
    const prefix = opening.path.join(" ");
    const weights = drill.moves.map(move => {
      const next = (prefix ? prefix + " " : "") + move.uci;
      return move.weight * (failed.some(path => path.startsWith(next)) ? 5 : 1);
    });
    let pick = Math.random() * weights.reduce((a, b) => a + b, 0);
    let choice = drill.moves[0];
    for (let i = 0; i < drill.moves.length; i++) {
      pick -= weights[i];
      if (pick <= 0) { choice = drill.moves[i]; break; }
    }
    opening.path = [...opening.path, choice.uci];
    puz.last = choice.uci;
    return drillStep();
  }
  puz.status = "playing";
  render();
}

function playOpeningMove(uci) {
  const opening = puz.opening;
  const drill = opening.drill;
  if (!drill?.user_turn || puz.status !== "playing") return;
  const pathKey = opening.path.join(" ");
  const id = "O:" + opening.family + ":" + pathKey;
  const match = drill.moves.find(move => move.uci === uci);
  if (match) {
    const failed = failedOpeningPaths(opening.family);
    if (failed.includes(pathKey)) {
      saveFailedOpeningPaths(opening.family, failed.filter(path => path !== pathKey));
      api("puzzles/result", {id, success: true, rated: false, mode: "openings", themes: ["opening"]}).catch(() => {});
    }
    opening.correct++;
    opening.wrong = null;
    puz.hint = 0;
    opening.path = [...opening.path, uci];
    puz.last = uci;
    puz.feedback = {kind: "good", text: match.san + " is book" + (match.names?.length ? " · " + match.names[0] : "") + "."};
    drillStep();
    return;
  }
  opening.mistakes++;
  opening.wrong = uci;
  const failed = failedOpeningPaths(opening.family);
  if (!failed.includes(pathKey)) saveFailedOpeningPaths(opening.family, [...failed, pathKey]);
  api("puzzles/result", {id, success: false, rated: false, mode: "openings", themes: ["opening"]}).catch(() => {});
  puz.feedback = {kind: "bad", text: "Book move" + (drill.moves.length > 1 ? "s: " : ": ")
    + drill.moves.map(move => move.san).join(", ")};
  render();
}

// --- Rendering ----------------------------------------------------------------

function renderPuzzlePanels() {
  const mode = puz.mode;
  syncGroupAttr("#puzzle-modes button", "aria-selected", tab => tab.dataset.pmode, mode);
  $("puzzle-theme-row").hidden = mode !== "theme";
  if (mode === "theme" && $("puzzle-theme").value !== puz.theme && puz.theme) $("puzzle-theme").value = puz.theme;

  const puzzle = puz.current;
  const done = ["solved", "failed"].includes(puz.status);
  $("puzzle-kind").textContent = mode === "openings" ? "Opening drill" : mode === "rush" ? "Puzzle rush"
    : puzzle?.source === "game" ? "From your game" : "Puzzle";
  $("puzzle-rating").hidden = !(puzzle && puzzle.source === "lichess" && mode !== "openings");
  $("puzzle-rating").textContent = puzzle ? (done ? "Rated " + puzzle.rating : "Rated ?") : "";

  let title = "";
  if (mode === "openings") {
    const drill = puz.opening.drill;
    title = puz.opening.family ? puz.opening.family + " · as " + sideName(puz.opening.color)
      + " · " + puz.opening.correct + " correct, " + puz.opening.mistakes + " missed" : "";
    $("opening-line").hidden = !drill;
    if (drill) $("opening-line").textContent = (drill.line ? drill.line.eco + " · " + drill.line.name : puz.opening.family)
      + (drill.sans?.length ? " — " + drill.sans.map((san, i) => (i % 2 === 0 ? (i / 2 + 1) + "." : "") + san).join(" ") : "");
  } else if (puzzle) {
    title = puzzle.title || "";
    const metaCls = gradeOf(puzzle.meta)?.class || puzzle.meta?.class;
    if (puzzle.source === "game" && metaCls) title += " · you played " + puzzle.meta.played_san + " (" + metaCls + ")";
    if (puzzle.due) title += " · review";
  }
  $("puzzle-title").textContent = title;
  $("puzzle-title").hidden = !title;

  const feedback = puz.feedback;
  const box = $("puzzle-feedback");
  box.className = "feedback" + (feedback ? " " + feedback.kind : "");
  const result = puz.result;
  const parts = [feedback?.text || ""];
  if (result && result.delta) parts.push("Rating " + Math.round(result.rating) + " (" + (result.delta > 0 ? "+" : "") + Math.round(result.delta) + ")");
  box.textContent = parts.filter(Boolean).join(" · ");
  box.hidden = !box.textContent;

  $("puzzle-themes").hidden = !(done && puzzle?.themes?.length && mode !== "openings");
  if (!$("puzzle-themes").hidden) {
    $("puzzle-themes").replaceChildren(...puzzle.themes.filter(theme => !META_THEMES.has(theme)).map(theme => element("span", "tag", themeName(theme))));
  }
  $("puzzle-link").hidden = !(done && puzzle?.game_url);
  if (puzzle?.game_url) $("puzzle-link").href = puzzle.game_url;
  $("puzzle-card").hidden = !title && box.hidden && $("puzzle-rating").hidden
    && $("puzzle-themes").hidden && $("puzzle-link").hidden;

  // Rush
  if (mode === "rush") {
    $("rush-score").textContent = String(puz.rush.score);
    $("rush-lives").replaceChildren(...[0, 1, 2].map(i => element("i", i < puz.rush.lives ? "on" : "")));
    if (!puz.rush.active) $("rush-time").textContent = "3:00";
    $("rush-start").hidden = puz.rush.active;
    const best = puz.overview?.stats?.rush_best;
    $("rush-best").textContent = best ? "Best: " + best : "";
  }

  // Opening controls
  syncGroupAttr("#opening-color button", "aria-pressed", button => button.dataset.ocolor, puz.opening.color);

  // Footer
  const playing = puz.status === "playing";
  $("puzzle-hint").disabled = !playing;
  $("puzzle-solution").disabled = !(playing || puz.status === "opponent") || puz.busy;
  $("puzzle-solution").lastChild.textContent = mode === "openings" ? "Show move" : "Solution";
  $("puzzle-retry").disabled = puz.busy || (mode === "openings" ? !puz.opening.family : !(puzzle && done) || mode === "rush");
  $("puzzle-next").disabled = mode === "rush" || (mode === "openings" && !puz.opening.family) || puz.status === "loading";
  $("puzzle-hint").hidden = $("puzzle-solution").hidden = $("puzzle-retry").hidden = mode === "rush";
  $("puzzle-next").hidden = mode === "rush";

  renderPuzzleProgress();
}

function renderPuzzleProgress() {
  const overview = puz.overview;
  const stats = overview?.stats;
  if (!stats) return;
  $("puzzle-my-rating").textContent = String(Math.round(stats.rating));
  $("puzzle-my-rd").textContent = stats.rd > 110 ? "provisional" : "±" + Math.round(stats.rd);
  $("puzzle-streak").textContent = stats.streak ? "Streak " + stats.streak + (stats.best_streak ? " · best " + stats.best_streak : "") : "";
  drawSparkline($("puzzle-spark"), stats.history || []);
  const cell = (label, value) => {
    const node = element("div", "stat");
    node.append(element("strong", "", value), element("span", "", label));
    return node;
  };
  $("puzzle-stat-grid").replaceChildren(
    cell("solved today", stats.solved_today + "/" + stats.attempts_today),
    cell("success", stats.total_attempts ? Math.round(stats.success_rate * 100) + "%" : "—"),
    cell("due for review", String(stats.due_count)),
    cell("from your games", String(stats.game_puzzles))
  );
  const weak = (overview.weak || []).filter(item => !META_THEMES.has(item.theme)).slice(0, 5);
  $("puzzle-weak").replaceChildren(...(weak.length ? weak.map(item => {
    const button = element("button", "weak-item");
    button.type = "button";
    const rate = item.attempts ? Math.round(item.success_rate * 100) + "% of " + item.attempts : "untested";
    button.append(element("strong", "", themeName(item.theme)),
      element("span", "", rate + (item.from_games ? " · " + item.from_games + " in your games" : "")));
    button.title = "Train " + themeName(item.theme);
    button.onclick = () => { puz.theme = item.theme; setPuzzleMode("theme"); };
    return button;
  }) : [element("p", "subtle", "No weak spots yet")]));

  const imp = overview.import || {};
  const lichessCount = stats.lichess_count || 0;
  if (imp.status === "running") {
    const pct = imp.total ? Math.round(imp.done / imp.total * 100) : 0;
    $("lichess-status").textContent = (imp.phase === "download" ? "Downloading… " : "Importing… ") + pct + "%"
      + (imp.kept ? " · " + imp.kept.toLocaleString() + " kept" : "");
    $("lichess-progress").hidden = false;
    $("lichess-progress").value = pct;
  } else {
    $("lichess-progress").hidden = true;
    $("lichess-status").textContent = imp.status === "error" ? "Import failed: " + imp.error
      : lichessCount ? lichessCount.toLocaleString() + " rated puzzles" : overview.lichess_file
        ? "Downloaded · ready to import" : "~300 MB download · 150k puzzles";
  }
  $("lichess-import").disabled = imp.status === "running";
  $("lichess-import").hidden = lichessCount > 0 && imp.status !== "error";
  const games = stats.games || {};
  const worker = overview.worker || {};
  $("games-status").textContent = (games.total || 0) + " games saved · " + (stats.game_puzzles || 0) + " puzzles"
    + (games.pending ? " · analyzing " + games.pending + (worker.current ? " (" + worker.current + ")" : "") : "");
}

function drawSparkline(svg, history) {
  if (history.length < 2) {
    svg.replaceChildren();
    return;
  }
  const W = 160, H = 40;
  const min = Math.min(...history), max = Math.max(...history);
  const span = Math.max(40, max - min);
  const points = history.map((value, i) => (i / (history.length - 1) * W).toFixed(1) + "," + (H - 3 - (value - min) / span * (H - 6)).toFixed(1));
  svg.replaceChildren(svgEl("polyline", {
    points: points.join(" "),
    fill: "none",
    stroke: "#60a5fa",
    "stroke-width": 2,
    "vector-effect": "non-scaling-stroke",
    "stroke-linejoin": "round"
  }));
}

function wirePuzzles() {
  for (const tab of document.querySelectorAll("#puzzle-modes button")) {
    tab.onclick = () => setPuzzleMode(tab.dataset.pmode);
  }
  $("puzzle-theme").onchange = event => { puz.theme = event.target.value; loadPuzzle(); };
  $("puzzle-hint").onclick = () => {
    puz.hint = Math.min(2, puz.hint + 1);
    render();
  };
  $("puzzle-solution").onclick = showPuzzleSolution;
  $("puzzle-retry").onclick = () => puz.mode === "openings" ? restartOpeningLine() : restartCurrentPuzzle();
  $("puzzle-next").onclick = () => puz.mode === "openings" ? restartOpeningLine() : loadPuzzle();
  $("rush-start").onclick = startRush;
  $("opening-start").onclick = startOpeningDrill;
  $("opening-family").addEventListener("change", () => {
    const known = puz.families?.find(item => item.family === $("opening-family").value);
    if (known) {
      puz.opening.color = known.color;
      render();
    }
  });
  for (const button of document.querySelectorAll("#opening-color button")) {
    button.onclick = () => {
      puz.opening.color = button.dataset.ocolor;
      if (puz.opening.family) restartOpeningLine();
      else { puz.flipped = puz.opening.color === "black"; render(); }
    };
  }
  $("lichess-import").onclick = async () => {
    try {
      await api("puzzles/import-lichess", {});
    } catch (error) { status(error.message); }
    refreshPuzzleOverview();
  };
  $("cc-import-form").onsubmit = async event => {
    event.preventDefault();
    const username = $("cc-username").value.trim();
    if (!username) return;
    $("cc-import").disabled = true;
    try {
      const result = await api("puzzles/import-chesscom", {username, count: 20});
      status("Games queued: " + result.queued);
    } catch (error) {
      status(error.message);
    } finally {
      $("cc-import").disabled = false;
    }
    refreshPuzzleOverview();
  };
}
