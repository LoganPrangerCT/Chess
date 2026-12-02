"use strict";

function makeBotState(pos) {
  return {
    pos,
    moves: [],
    sans: [],
    history: [],
    redo: [],
    evalHistory: [{wp: 50, score: "0.00"}],
    lastBotLoss: 0,
    last: null,
    playerColor: "white",
    sideChoice: "white",
    rating: 1000,
    nextRating: 1000,
    flipped: false,
    busy: false,
    resigned: null,
    premove: null,
    ply: 0,
    replay: null,
    gameId: 0,
    reviewPending: null,
    timeChoice: "",
    tc: null,
    clock: null,
    analysisPausedAt: null,
    times: [],
    turnStarted: performance.now(),
    key: "bot-" + Date.now(),
    savedSig: null,
    insights: {
      active: true,
      verdicts: new Map(),
      verdictBusy: false,
      verdictReqId: 0,
      lastVerdict: null,
      ctrlHeld: false,
      top3Busy: false,
      top3ReqId: 0,
      top3Fen: null,
      top3Lines: null
    }
  };
}

function resetInsightsPending(ins, clearTop3 = false) {
  ins.verdictReqId++;
  ins.top3ReqId++;
  ins.verdictBusy = false;
  ins.ctrlHeld = false;
  ins.top3Busy = false;
  if (clearTop3) {
    ins.top3Fen = null;
    ins.top3Lines = null;
  }
}

function botDisplayState() {
  const verdict = bot.insights.verdicts.get(bot.replay);
  return verdict ? {pos: verdict.trial_position, last: verdict.trial_move} : {pos: bot.pos, last: bot.last};
}

function renderBotMovePreview(badge) {
  if (page !== "play") return;
  const verdict = bot.insights.verdicts.get(Number(badge?.dataset.bestPly));
  const preview = moveHintArrows(verdict).length > 0 && bot.replay !== Number(badge?.dataset.bestPly);
  if (!preview && !$("board").hasAttribute("data-bot-preview")) return;
  const position = preview ? verdict.trial_position : botDisplayState().pos;
  renderBoard(bot, position, preview ? verdict : null);
  $("turn-label").textContent = preview ? "Move preview" : bot.replay !== null ? "Move replay" : botResultText();
  $("turn-dot").classList.toggle("black", position.turn === "black");
  $("check-badge").hidden = !position.in_check;
}

function botOver() {
  return Boolean(bot && (bot.resigned || bot.clock?.flagged || bot.pos.outcome?.over));
}

function selectedTimeControl() {
  const option = $("bot-time").selectedOptions[0];
  const text = option.value;
  if (!text) return null;
  const [base, inc] = text.split("+").map(Number);
  return {text, base: base * 1000, inc: inc * 1000, label: option.label};
}

function makeClock(tc) {
  return tc ? {base: tc.base, inc: tc.inc, remaining: {white: tc.base, black: tc.base}, running: null, since: 0, flagged: null} : null;
}

function setBotAnalysisPaused(paused) {
  if (paused && bot.analysisPausedAt === null) {
    bot.analysisPausedAt = performance.now();
  } else if (!paused && bot.analysisPausedAt !== null) {
    const elapsed = performance.now() - bot.analysisPausedAt;
    bot.turnStarted += elapsed;
    if (bot.clock?.running) bot.clock.since += elapsed;
    bot.analysisPausedAt = null;
  }
}

function clockLeft(color, at = performance.now()) {
  const clock = bot?.clock;
  if (!clock) return null;
  let left = clock.remaining[color];
  if (clock.running === color) left -= (bot.analysisPausedAt ?? at) - clock.since;
  return Math.max(0, left);
}

// Called after `color` completed a move at time `at`.
function clockMoved(color, at = performance.now()) {
  bot.times[bot.moves.length - 1] = Math.max(0, Math.round(at - bot.turnStarted));
  bot.turnStarted = at;
  const clock = bot.clock;
  if (!clock || clock.flagged) return;
  clock.remaining[color] = clockLeft(color, at) + clock.inc;
  clock.running = botOver() ? null : otherSide(color);
  clock.since = at;
}

function insufficientMaterial(color) {
  if (bot.pos.insufficient && color in bot.pos.insufficient) return bot.pos.insufficient[color];
  const own = Object.values(bot.pos.pieces).filter(piece => isWhitePiece(piece) === (color === "white"));
  const extra = own.map(piece => piece.toLowerCase()).filter(type => type !== "k");
  return !extra.length || (extra.length === 1 && (extra[0] === "n" || extra[0] === "b"));
}

function flagGame(color) {
  const clock = bot.clock;
  clock.remaining[color] = 0;
  clock.running = null;
  clock.flagged = color;
  bot.gameId++;
  bot.busy = false;
  bot.premove = null;
  bot.reviewPending = null;
  if (page === "play") status(botResultText());
  saveBotGame();
  render();
}

function botResultCode() {
  if (bot.resigned) return bot.resigned === "white" ? "0-1" : "1-0";
  if (bot.clock?.flagged) {
    const winner = otherSide(bot.clock.flagged);
    return insufficientMaterial(winner) ? "1/2-1/2" : winner === "white" ? "1-0" : "0-1";
  }
  return bot.pos.outcome?.result || "*";
}

function botThinkMs() {
  if (!bot.clock) return 1000;
  const left = clockLeft(otherSide(bot.playerColor));
  const legal = bot.pos.legal.length;
  const ply = bot.moves.length;
  const movesLeft = Math.max(22, 42 - ply / 3);
  const budget = left / movesLeft + bot.clock.inc * 0.65;
  const complexity = ply < 8 ? 0.28 : 0.7 + Math.min(legal, 40) / 60;
  const variation = 0.55 + 1.4 * Math.random() ** 2;
  const think = legal <= 1 ? 140 + Math.random() * 280 : budget * complexity * variation;
  const maxWait = left * (left < 10000 ? 0.08 : 0.15);
  return Math.min(Math.max(100, think), maxWait);
}

function botGamePayload() {
  return {
    key: bot.key, moves: bot.moves, player_color: bot.playerColor, result: botResultCode(),
    white: bot.playerColor === "white" ? "You" : "Leela bot", black: bot.playerColor === "black" ? "You" : "Leela bot",
    bot_rating: bot.rating, time_control: bot.tc?.text || null, times: bot.times,
    style: isHumanLevel(bot.rating) ? "human" : "engine"
  };
}

async function saveBotGame(keepalive = false) {
  if (!bot || bot.moves.length < 2) return;
  const signature = bot.key + ":" + bot.moves.join(",") + ":" + botResultCode();
  if (bot.savedSig === signature) return;
  bot.savedSig = signature;
  try {
    if (keepalive) {
      fetch("/api/games/save", {method:"POST", keepalive:true, headers:{"Content-Type":"application/json"}, body:JSON.stringify(botGamePayload())});
    } else {
      await api("games/save", botGamePayload());
    }
  } catch { bot.savedSig = null; }
}

function tickClocks() {
  if (!bot?.clock || bot.analysisPausedAt !== null) return;
  const clock = bot.clock;
  const humanPending = clock.running === bot.playerColor && bot.pendingMoveAt != null;
  if (clock.running && !clock.flagged && !humanPending && clockLeft(clock.running) <= 0) {
    flagGame(clock.running);
    return;
  }
  if (page !== "play") return;
  for (const node of document.querySelectorAll(".clock[data-color]")) {
    const left = clockLeft(node.dataset.color);
    node.textContent = formatClock(left);
    node.classList.toggle("running", clock.running === node.dataset.color);
    node.classList.toggle("low", left < Math.min(20000, clock.base * 0.2));
  }
}

function botResultText() {
  if (!bot) return "";
  if (bot.resigned) {
    const winner = sideName(otherSide(bot.resigned));
    return "You resigned · " + winner + " wins";
  }
  if (bot.clock?.flagged) {
    const winner = otherSide(bot.clock.flagged);
    if (insufficientMaterial(winner)) return "Time out · Draw (insufficient material)";
    return "Time out · " + (winner === bot.playerColor ? "You win!" : "Bot wins");
  }
  const outcome = bot.pos.outcome;
  if (!outcome?.over) {
    if (bot.busy) return "Bot is thinking…";
    return bot.pos.turn === bot.playerColor ? "Your turn" : "Bot to move";
  }
  if (outcome.winner === "draw") return "Draw · " + outcome.reason;
  const youWon = outcome.winner === bot.playerColor;
  return outcome.reason + " · " + (youWon ? "You win!" : "Bot wins");
}

function getInsightsTop3ArrowItems() {
  const lines = bot.insights.top3Lines || [];
  return lines.slice().reverse().map((line, revIndex) => {
    const index = lines.length - 1 - revIndex;
    return {
      move: line.move,
      color: colors[index],
      width: index === 0 ? 20 : 15,
      opacity: index === 0 ? ".92" : ".65"
    };
  });
}

function renderBotGraph() {
  const ptsList = bot.evalHistory || [];
  const dots = ptsList.length ? [{index: ptsList.length - 1, color: "#3b82f6", r: 3.5}] : [];
  drawEvalGraph($("bot-graph"), ptsList, {dots});
}

function renderInsightsPanel() {
  const ins = bot.insights;
  const head = $("insights-verdict-head");
  const badge = $("insights-verdict-badge");
  const v = bot.replay === null ? ins.lastVerdict : ins.verdicts.get(bot.replay);
  const empty = $("insights-empty");
  empty.hidden = true;
  empty.classList.remove("busy");
  if (bot.replay === null && ins.verdictBusy) {
    head.hidden = true;
    $("insights-summary").textContent = "";
    empty.hidden = false;
    empty.classList.add("busy");
    empty.textContent = "Grading your move…";
  } else if (v) {
    const g = gradeOf(v);
    const kind = g?.class && clsMeta[g.class] ? g.class : "good";
    head.hidden = false;
    const icon = gradeBadge(kind);
    icon.id = "insights-verdict-icon";
    icon.setAttribute("aria-hidden", "true");
    $("insights-verdict-icon").replaceWith(icon);
    badge.className = "verdict-label cls-text-" + kind;
    badge.textContent = gradeLabel(g, kind, v.trial_move);
    $("insights-move-san").textContent = v.trial_san;
    $("insights-move-score").textContent = v.post_score;
    $("insights-move-score").title = "Evaluation for you after this move";
    $("insights-summary").textContent = g?.explanation || "";
  } else {
    head.hidden = true;
    $("insights-summary").textContent = "";
    empty.hidden = false;
    empty.textContent = "No graded moves";
  }

  const showTop3 = bot.replay === null && ins.ctrlHeld && !bot.busy && !botOver() && bot.pos.turn === bot.playerColor;
  $("insights-top3-wrap").hidden = !showTop3;
  if (showTop3) {
    if (ins.top3Busy && ins.top3Fen !== bot.pos.fen) {
      $("insights-top3-list").replaceChildren();
    } else if (ins.top3Lines?.length && ins.top3Fen === bot.pos.fen) {
      $("insights-top3-list").replaceChildren(...candidateList(ins.top3Lines, {
        onPick: line => {
          ins.ctrlHeld = false;
          playBotUserMove(line.move);
        }
      }));
    } else {
      $("insights-top3-list").replaceChildren(element("p", "empty", "No legal moves."));
    }
  }
}

function renderBotPanels() {
  const badge = $("bot-rating-badge");
  badge.textContent = (bot.nextRating !== bot.rating ? "Next game · " : "") + ratingLabel(bot.nextRating);
  badge.title = bot.nextRating === "max"
    ? "Full-strength Leela search"
    : isHumanLevel(bot.nextRating)
      ? "Lichess-scale Maia prior regularized by Leela evaluation"
      : "Leela evaluation-scaled difficulty (Lichess-scale anchor)";
  $("bot-time").value = bot.timeChoice;
  $("bot-time-next").hidden = bot.timeChoice === (bot.tc?.text ?? "");
  $("bot-elo-slider").value = bot.nextRating === "max" ? "2650" : String(bot.nextRating);
  syncGroupAttr("#bot-setup-panel .segmented button", "aria-pressed", button => button.dataset.color, bot.sideChoice);

  const over = botOver();
  $("bot-result-pill").hidden = !bot.premove;
  $("bot-result-pill").textContent = bot.premove ? "Premove · " + bot.premove.from + "→" + bot.premove.to : "";
  if (bot.replay !== null) {
    const verdict = bot.insights.verdicts.get(bot.replay);
    $("bot-replay-label").textContent = formatContinuationStep(initialPos.fen, bot.replay - 1, verdict.trial_san, initialPos.turn);
  }
  $("bot-takeback").disabled = bot.clock && !bot.premove ? true : !bot.history.length && !bot.premove;
  $("bot-takeback").title = bot.clock ? "Takebacks are off in timed games" : "Take back (Ctrl+Z)";
  $("bot-redo").disabled = !!bot.clock || bot.busy || !bot.redo.length;
  $("bot-redo").title = bot.clock ? "Redo is off in timed games" : "Restore the last takeback (Ctrl+Shift+Z)";
  $("bot-resign").disabled = bot.busy || over || !bot.moves.length;
  $("bot-review").disabled = bot.busy || Boolean(bot.reviewPending) || !bot.moves.length;
  $("bot-analyze").disabled = $("bot-replay-analyze").disabled = bot.busy;

  $("bot-graph-wrap").hidden = !bot.insights.active;
  if (bot.insights.active) {
    renderBotGraph();
    renderInsightsPanel();
  }

  if ($("bot-eval-toggle").checked) {
    const replayVerdict = bot.replay !== null ? bot.insights.verdicts.get(bot.replay) : null;
    const evaluation = replayVerdict
      ? {wp: replayVerdict.post_white_wp, score: replayVerdict.post_white}
      : bot.evalHistory.at(-1);
    renderEvalBar(evaluation?.wp, evaluation?.score, bot.flipped);
  }

  const moveList = $("bot-movelist");
  const focusedPly = document.activeElement?.dataset.bestPly;
  const bestDetail = $("best-detail");
  let replayDetail = "";
  let hoveredBadge = null;
  function updateBadgePreview(focusedBadge = moveList.querySelector(".best-chip:focus")) {
    const badge = hoveredBadge ?? focusedBadge;
    bestDetail.textContent = badge?.getAttribute("aria-description") ?? replayDetail;
    renderBotMovePreview(hoveredBadge);
  }
  if (!bot.sans.length) {
    bestDetail.textContent = "";
    moveList.replaceChildren(element("p", "empty", "No moves yet"));
  } else {
    const pairs = [];
    for (let i = 0; i < bot.sans.length; i += 2) {
      const row = element("div", "move-pair");
      row.append(element("span", "ply-num", (i / 2 + 1) + "."));
      for (const j of [i, i + 1]) {
        const ply = j + 1;
        const cell = element("span", "match-move" + (ply === bot.moves.length ? " latest" : ""));
        cell.append(element("span", "", bot.sans[j] || ""));
        const verdict = bot.insights.active ? bot.insights.verdicts.get(ply) : null;
        const vGrade = gradeOf(verdict);
        const chipCls = vGrade?.class || null;
        if (verdict && (botChipClasses.has(chipCls) || verdict.mate_line?.length)) {
          const meta = clsMeta[chipCls];
          const badge = gradeBadge(chipCls, {tag: "button", className: "best-chip"});
          badge.dataset.bestPly = ply;
          badge.setAttribute("aria-label", "Replay " + meta.label.toLowerCase() + " move " + bot.sans[j]);
          if (bot.replay === ply) badge.setAttribute("aria-current", "step");
          const continuation = verdict.responses[0]?.pv.slice(0, 3).map(step => step.san).join(" ");
          const reason = chipCls === "best"
            ? (verdict.trial_position.outcome?.reason === "Checkmate"
              ? vGrade.explanation
              : verdict.trial_move === vGrade.best_move ? "Leela’s top move" : "Keeps Leela’s evaluation · Top choice " + vGrade.best_san)
            : vGrade.explanation;
          const detail = reason + (continuation ? " · " + continuation : "");
          if (bot.replay === ply) replayDetail = detail;
          badge.setAttribute("aria-description", detail);
          badge.onfocus = () => updateBadgePreview(badge);
          badge.onblur = () => updateBadgePreview(null);
          badge.onpointerenter = () => {
            hoveredBadge = badge;
            updateBadgePreview();
          };
          badge.onpointerleave = () => {
            if (hoveredBadge === badge) hoveredBadge = null;
            updateBadgePreview();
          };
          badge.onclick = () => showBotReplay(ply);
          cell.append(badge);
        }
        row.append(cell);
      }
      pairs.push(row);
    }
    const atEnd = moveList.scrollHeight - moveList.scrollTop - moveList.clientHeight < 12;
    moveList.replaceChildren(...pairs);
    if (atEnd && bot.replay === null) moveList.scrollTop = moveList.scrollHeight;
    hoveredBadge = moveList.querySelector(".best-chip:hover");
    if (focusedPly) moveList.querySelector('[data-best-ply="' + focusedPly + '"]')?.focus({preventScroll:true});
    updateBadgePreview();
  }
}

async function requestBotMove() {
  const gid = bot.gameId;
  const color = otherSide(bot.playerColor);
  const started = performance.now();
  const thinkMs = botThinkMs();
  bot.busy = true;
  if (page === "play") status("");
  render();
  try {
    const result = await api("bot-move", {
      fen:bot.pos.fen,
      moves:bot.moves,
      rating:bot.rating
    });
    const remainingDelay = Math.max(0, thinkMs - (performance.now() - started));
    if (remainingDelay > 0) await new Promise(resolve => setTimeout(resolve, remainingDelay));
    if (bot.gameId !== gid) return;
    const movedAt = performance.now();
    if (bot.clock?.running === color && clockLeft(color, movedAt) <= 0) {
      flagGame(color);
      return;
    }
    bot.pos = result.position;
    bot.moves = [...bot.moves, result.move];
    bot.sans = [...bot.sans, result.san];
    bot.last = result.move;
    clockMoved(color, movedAt);
    if (botOver()) saveBotGame();
    if (result.pre_white && bot.evalHistory.length === bot.moves.length - 1) {
      bot.evalHistory = [...bot.evalHistory, {wp: result.pre_white_wp, score: result.pre_white}];
    }
    bot.evalHistory = [...bot.evalHistory, {wp: result.white_wp, score: result.white}];
    // The bot's own loss on this move: the review grades your reply in this context ("miss").
    const botSign = otherSide(bot.playerColor) === "white" ? 1 : -1;
    bot.lastBotLoss = Number.isFinite(result.pre_white_wp) && Number.isFinite(result.white_wp)
      ? Math.max(0, botSign * (result.pre_white_wp - result.white_wp)) : 0;
    bot.busy = false;
    clearAnnotations();
    const pm = bot.premove;
    bot.premove = null;
    if (pm && !botOver()) {
      const match = bot.pos.legal.find(m => m.uci === pm.uci || m.uci === pm.uci + "q");
      if (match) {
        await playBotUserMove(match.uci);
        return;
      }
      if (page === "play") status("Premove canceled (no longer legal).");
    } else if (page === "play") {
      status(botOver() ? botResultText() : "");
    }
  } catch (error) {
    if (bot.gameId !== gid) return;
    bot.busy = false;
    bot.premove = null;
    if (page === "play") status(error.message);
  } finally {
    render();
  }
}

async function evaluateUserMoveInsight(prePos, preMoves, moveUci, gid, previousLoss = bot.lastBotLoss) {
  const ins = bot.insights;
  const reqId = ++ins.verdictReqId;
  const ply = preMoves.length + 1;
  ins.verdictBusy = true;
  if (page === "play" && ins.active) render();
  try {
    const res = await api("coach", {
      fen: prePos.fen, moves: preMoves, move: moveUci,
      previous_win_loss: previousLoss,
      player_rating: typeof bot.rating === "number" ? bot.rating : null
    });
    if (bot.gameId !== gid || !ins.active) return;
    ins.verdicts.set(ply, res);
    if (ins.verdictReqId === reqId) {
      ins.verdictBusy = false;
      ins.lastVerdict = res;
    }
    if (bot.evalHistory.length === preMoves.length + 1 && res.post_white) {
      bot.evalHistory = [...bot.evalHistory, {wp: res.post_white_wp, score: res.post_white}];
    }
  } catch {
    if (bot.gameId !== gid || ins.verdictReqId !== reqId) return;
    ins.verdictBusy = false;
  } finally {
    if (page === "play") render();
  }
}

async function fetchInsightsTop3(fen) {
  const ins = bot.insights;
  if (ins.top3Busy && ins.top3Fen === fen) return;
  const reqId = ++ins.top3ReqId;
  ins.top3Busy = true;
  ins.top3Fen = fen;
  ins.top3Lines = null;
  if (page === "play" && ins.active) render();
  try {
    const res = await api("analyze", {fen, moves: bot.moves, speed: "insight", include_pv: false});
    if (!ins.active || ins.top3ReqId !== reqId || bot.pos.fen !== fen) return;
    ins.top3Busy = false;
    ins.top3Lines = res.lines || [];
  } catch {
    if (ins.top3ReqId === reqId) ins.top3Busy = false;
  } finally {
    if (page === "play" && ins.active) render();
  }
}

function toggleInsights(forceState) {
  if (!bot) return;
  const ins = bot.insights;
  const next = forceState === undefined ? !ins.active : Boolean(forceState);
  if (next === ins.active) return;
  ins.active = next;
  ins.ctrlHeld = false;
  if (next) {
    if (bot.history.length && !ins.lastVerdict && !ins.verdictBusy) {
      const snap = bot.history[bot.history.length - 1];
      const userMove = bot.moves[snap.moves.length];
      if (userMove) evaluateUserMoveInsight(snap.pos, snap.moves, userMove, bot.gameId);
    }
    status("");
  } else {
    bot.replay = null;
    resetInsightsPending(ins, false);
    status("");
  }
  render();
}

async function playBotUserMove(uci) {
  if (bot.busy || botOver() || bot.pos.turn !== bot.playerColor) return;
  clearAnnotations();
  bot.premove = null;
  bot.insights.ctrlHeld = false;
  bot.insights.top3Fen = null;
  bot.insights.top3Lines = null;
  const gid = bot.gameId;
  const movedAt = performance.now();
  if (bot.clock?.running === bot.playerColor && clockLeft(bot.playerColor, movedAt) <= 0) {
    flagGame(bot.playerColor);
    return;
  }
  bot.pendingMoveAt = movedAt;
  const snapshot = botTurnSnapshot();
  bot.busy = true;
  selectedSquare = null;
  render();
  try {
    const result = await api("move", {fen:bot.pos.fen, moves:bot.moves, move:uci});
    if (bot.gameId !== gid) return;
    bot.pendingMoveAt = null;
    bot.redo.length = 0;
    bot.history.push(snapshot);
    if (bot.history.length > 100) bot.history.shift();
    bot.pos = result.position;
    bot.moves = [...bot.moves, uci];
    bot.sans = [...bot.sans, result.san];
    bot.last = uci;
    bot.busy = false;
    clockMoved(bot.playerColor, movedAt);
    if (bot.insights.active) {
      evaluateUserMoveInsight(snapshot.pos, snapshot.moves, uci, gid);
    }
    if (botOver()) {
      const winner = bot.pos.outcome.winner;
      const wp = winner === "white" ? 100 : winner === "black" ? 0 : 50;
      const score = wp === 100 ? "#+0" : wp === 0 ? "#-0" : "0.00";
      bot.evalHistory = [...bot.evalHistory, {wp, score}];
      saveBotGame();
      if (page === "play") status(botResultText());
      render();
      return;
    }
    await requestBotMove();
  } catch (error) {
    if (bot.gameId !== gid) return;
    bot.pendingMoveAt = null;
    bot.busy = false;
    if (page === "play") status(error.message);
    render();
  }
}

function startBotGame() {
  if (!initialPos) return;
  saveBotGame();
  const chosenColor = bot.sideChoice === "random" ? (Math.random() < 0.5 ? "white" : "black") : bot.sideChoice;
  bot.gameId++;
  bot.reviewPending = null;
  bot.pendingMoveAt = null;
  bot.rating = bot.nextRating;
  bot.pos = initialPos;
  bot.moves = [];
  bot.sans = [];
  bot.replay = null;
  bot.insights.verdicts.clear();
  bot.history = [];
  bot.redo = [];
  bot.evalHistory = [{wp: 50, score: "0.00"}];
  bot.lastBotLoss = 0;
  bot.last = null;
  bot.playerColor = chosenColor;
  bot.flipped = chosenColor === "black";
  bot.busy = false;
  bot.resigned = null;
  bot.premove = null;
  bot.tc = selectedTimeControl();
  bot.clock = makeClock(bot.tc);
  bot.times = [];
  bot.turnStarted = performance.now();
  if (bot.clock) {
    bot.clock.running = "white";
    bot.clock.since = bot.turnStarted;
  }
  bot.key = "bot-" + Date.now();
  bot.savedSig = null;
  bot.insights.lastVerdict = null;
  resetInsightsPending(bot.insights, true);
  clearAnnotations();
  selectedSquare = null;
  status("");
  render();
  if (chosenColor === "black") requestBotMove();
}

function queuePremove(source, target) {
  if (!isPremoveMode()) return;
  const targets = premoveTargets(bot.pos, source, bot.playerColor);
  if (!targets.has(target)) {
    status("Choose a valid premove destination.");
    return;
  }
  const uci = resolveCastleUci(bot.pos, source, target);
  const dest = uci.slice(2, 4);
  bot.premove = {from: source, to: dest, uci};
  selectedSquare = null;
  status("");
  render();
}

function showBotReplay(ply) {
  const previous = bot.replay;
  bot.replay = ply;
  bot.insights.ctrlHeld = false;
  selectedSquare = null;
  clearAnnotations();
  render();
  if (ply !== null) {
    $("bot-live").focus({preventScroll:true});
    $("board").scrollIntoView({block:"nearest"});
  } else {
    $("bot-movelist").querySelector('[data-best-ply="' + previous + '"]')?.focus({preventScroll:true});
  }
}

function botTurnSnapshot() {
  return {
    pos: bot.pos, moves: bot.moves, sans: bot.sans, evalHistory: bot.evalHistory,
    times: bot.times.slice(), last: bot.last, lastBotLoss: bot.lastBotLoss, resigned: bot.resigned
  };
}

function restoreBotTurn(snapshot) {
  bot.gameId++;
  bot.reviewPending = null;
  bot.pendingMoveAt = null;
  Object.assign(bot, snapshot, {turnStarted: performance.now(), replay: null, busy: false, premove: null});
  for (const ply of bot.insights.verdicts.keys()) {
    if (ply > bot.moves.length) bot.insights.verdicts.delete(ply);
  }
  const lastPly = Math.max(0, ...bot.insights.verdicts.keys());
  bot.insights.lastVerdict = bot.insights.verdicts.get(lastPly) ?? null;
  resetInsightsPending(bot.insights, true);
  clearAnnotations();
  selectedSquare = null;
  status(botOver() ? botResultText() : "");
  render();
}

function undoPlayBot() {
  if (!bot) return;
  if (bot.clock && !bot.premove) return;
  if (bot.premove) {
    bot.premove = null;
    status("");
    render();
    return;
  }
  if (!bot.history.length) return;
  const snapshot = bot.history.pop();
  bot.redo.push({turn: botTurnSnapshot(), verdicts: [...bot.insights.verdicts].filter(([ply]) => ply > snapshot.moves.length),
    verdictPending: bot.insights.verdictBusy});
  restoreBotTurn(snapshot);
}

function redoPlayBot() {
  if (!bot || bot.clock || bot.busy || !bot.redo.length) return;
  const previous = botTurnSnapshot();
  const {turn, verdicts, verdictPending} = bot.redo.pop();
  bot.history.push(previous);
  for (const [ply, verdict] of verdicts) bot.insights.verdicts.set(ply, verdict);
  restoreBotTurn(turn);
  const userPly = previous.moves.length + 1;
  if (verdictPending && bot.insights.active && userPly <= bot.moves.length && !bot.insights.verdicts.has(userPly)) {
    evaluateUserMoveInsight(previous.pos, previous.moves, turn.moves[userPly - 1], bot.gameId, previous.lastBotLoss);
  }
  if (!botOver() && bot.pos.turn !== bot.playerColor) requestBotMove();
}

async function openBotReview() {
  if (!bot.moves.length || bot.busy || bot.reviewPending) return;
  const request = {gameId: bot.gameId, moves: bot.moves};
  // The review keeps running if you switch pages; it opens only if you're still on Play Bot.
  const isCurrent = () => bot.reviewPending === request && bot.gameId === request.gameId && bot.moves === request.moves;
  const whiteName = bot.playerColor === "white" ? "You" : "Bot";
  const blackName = bot.playerColor === "black" ? "You" : "Bot";
  const resultStr = botResultCode();
  bot.reviewPending = request;
  status("Reviewing your bot game with Leela…");
  render();
  try {
    const full = await api("review-game", {
      moves: request.moves,
      white: whiteName,
      black: blackName,
      flipped: bot.playerColor === "black",
      result: resultStr,
      bot_rating: bot.rating,
      player_color: bot.playerColor,
      game_key: bot.key,
      time_control: bot.tc?.text || null,
      times: bot.times,
      include_nodes: true
    });
    if (!isCurrent()) return;
    review = makeReviewState(full.nodes[0].position, {
      fromBot: true,
      moveTimes: bot.times.slice(),
      title: full.title,
      white: full.white,
      black: full.black,
      result: full.result,
      flipped: full.flipped,
      nodes: full.nodes
    });
    review.report = full;
    if (page === "play") location.hash = "review";
  } catch (error) {
    if (isCurrent() && page === "play") status(error.message);
  } finally {
    if (bot.reviewPending === request) {
      bot.reviewPending = null;
      render();
    }
  }
}

function openBotAnalysis() {
  if (bot.busy) return;
  const {pos, last} = botDisplayState();
  botAnalysis = {
    ...makeView(pos), last, flipped:bot.flipped, gameId:bot.gameId,
    moves:[], undo:[], autoAnalyze:true
  };
  history.pushState({botAnalysis:true}, "", "#bot-analysis");
  setPage();
}

function wirePlay() {
  $("bot-review").onclick = openBotReview;
  $("bot-insights").onclick = () => toggleInsights();
  $("bot-live").onclick = () => showBotReplay(null);
  $("new-bot-game").onclick = startBotGame;
  $("bot-takeback").onclick = undoPlayBot;
  $("bot-redo").onclick = redoPlayBot;
  $("bot-resign").onclick = () => {
    if (bot.busy || botOver() || !bot.moves.length) return;
    bot.gameId++;
    bot.reviewPending = null;
    bot.resigned = bot.playerColor;
    if (bot.clock) bot.clock.running = null;
    saveBotGame();
    status(botResultText());
    render();
  };
  $("bot-analyze").onclick = $("bot-replay-analyze").onclick = openBotAnalysis;
  $("back-bot-analysis").onclick = event => {
    if (!history.state?.botAnalysis || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    history.back();
  };
  $("bot-eval-toggle").onchange = render;
  $("bot-time").onchange = event => {
    bot.timeChoice = event.target.value;
    if (!bot.moves.length && !bot.busy && !bot.clock?.running && !botOver()) {
      bot.tc = selectedTimeControl();
      bot.clock = makeClock(bot.tc);
    }
    render();
  };
  setInterval(tickClocks, 100);
  window.addEventListener("pagehide", () => saveBotGame(true));
  $("bot-elo-slider").oninput = event => {
    const v = Number(event.target.value);
    bot.nextRating = v >= 2650 ? "max" : v;
    if (!bot.moves.length && !bot.busy) bot.rating = bot.nextRating;
    render();
  };
  for (const button of document.querySelectorAll("#bot-setup-panel .segmented button")) {
    button.onclick = () => {
      bot.sideChoice = button.dataset.color;
      startBotGame();
    };
  }
}
