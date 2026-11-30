"use strict";

function setPage() {
  if (!scanner) return;
  const route = location.hash.slice(1);
  if (route === "review" && !review) {
    // Nothing loaded to review (refresh, back/forward, or a review still running): show the game list.
    history.replaceState(null, "", "#games");
    return setPage();
  }
  page = route === "games" ? "games" : route === "review" ? "review" : route === "scanner" ? "scanner"
    : route === "puzzles" ? "puzzles" : "play";
  if (page !== "review" && review?.retry?.busy) exitRetry();
  selectedSquare = null;
  clearAnnotations();
  status("");
  $("workspace").hidden = page === "games";
  $("library").hidden = page !== "games";
  const navKey = page === "review" ? "games" : page;
  for (const link of document.querySelectorAll("[data-page]")) {
    if (link.dataset.page === navKey) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (page === "games") {
    enterLibrary();
  } else {
    render();
    if (page === "scanner" && scanner.autoAnalyze) {
      scanner.autoAnalyze = false;
      queueAnalysis();
    } else if (page === "review" && review.tab === "analysis" && !review.analysis) queueAnalysis();
    else if (page === "puzzles") enterPuzzles();
  }
  window.scrollTo(0, 0);
}

function render() {
  if (!scanner || page === "games") return;
  const current = view();
  const reviewing = page === "review";
  const playing = page === "play";
  const scanning = page === "scanner";
  const puzzling = page === "puzzles";
  const position = shownPosition(current);
  const replaying = playing && bot.replay !== null;
  $("status").hidden = replaying;
  document.body.dataset.mode = page;

  if (reviewing) {
    $("heading").textContent = review.title;
    $("subtitle").textContent = review.result === "*" ? "In progress" : "Result " + review.result;
  } else if (playing) {
    $("heading").textContent = "Play Bot";
    const moveNo = Math.floor(bot.moves.length / 2) + 1;
    $("subtitle").textContent = (bot.moves.length ? "Move " + moveNo : "New game") + " · You play " + sideName(bot.playerColor)
      + (bot.tc ? " · " + bot.tc.label : "");
  } else if (puzzling) {
    $("heading").textContent = "Puzzles";
    $("subtitle").textContent = "";
  } else {
    $("heading").textContent = "Scanner";
    $("subtitle").textContent = area ? "Capture area " + area.w + " × " + area.h : "No capture area";
  }
  $("subtitle").hidden = !$("subtitle").textContent;
  $("heading").title = $("heading").textContent;

  $("back-games").hidden = !reviewing;
  if (reviewing) {
    const toPlay = review.fromBot && !review.fromLibrary;
    $("back-games").href = toPlay ? "#play" : "#games";
    $("back-games").textContent = toPlay ? "← Back to game" : "← Back to games";
  }
  $("select-area").hidden = $("scan").hidden = !scanning;
  $("new-bot-game").hidden = !playing;
  $("scan-panel").hidden = !scanning;
  $("edit-panel").hidden = !scanning || !editing;
  $("edit-toggle").setAttribute("aria-pressed", String(editing));
  $("bot-setup-panel").hidden = !playing;
  $("coach-section").hidden = !playing;
  $("bot-insights-panel").hidden = !(playing && bot.insights.active);
  $("bot-moves-panel").hidden = !playing;
  $("bot-insights").hidden = !playing;
  $("bot-insights").setAttribute("aria-checked", String(playing && bot.insights.active));
  $("eval-bar-wrap").hidden = !(reviewing || (playing && $("bot-eval-toggle").checked));
  $("review-panel").hidden = !reviewing;
  for (const id of ["puzzle-mode-panel", "puzzle-card", "puzzle-progress", "puzzle-library", "puzzle-footer"]) $(id).hidden = !puzzling;
  $("rush-panel").hidden = !(puzzling && puz.mode === "rush");
  $("opening-panel").hidden = !(puzzling && puz.mode === "openings");
  const showAnalysis = scanning || (reviewing && review.tab === "analysis");
  const analysisHost = reviewing ? $("review-view-analysis") : $("analysis-home");
  if ($("analysis-group").parentElement !== analysisHost) analysisHost.append($("analysis-group"));
  $("analysis").hidden = !showAnalysis;
  $("options").hidden = !showAnalysis;
  $("branch").hidden = !scanning;
  $("review-transport").hidden = !reviewing;
  $("bot-replay").hidden = !replaying;
  $("play-footer").hidden = !playing || replaying;
  $("compare").hidden = !scanning || !scanner.capture;
  $("capture-panel").hidden = !scanning || !scanner.compare || !scanner.capture;
  if (scanner.capture && $("capture").getAttribute("src") !== scanner.capture) $("capture").src = scanner.capture;

  if (playing) {
    $("turn-label").textContent = replaying ? "Move replay" : botResultText();
  } else if (puzzling) {
    $("turn-label").textContent = puzzleTurnText(position);
  } else if (reviewing && review.retry?.active) {
    $("turn-label").textContent = review.retry.busy ? "Checking retry…" : "Retry · " + sideName(position.turn) + " to move";
  } else {
    $("turn-label").textContent = (current.ply ? "Preview · " : "") + sideName(position.turn) + " to move";
  }
  $("turn-dot").classList.toggle("black", position.turn === "black");
  $("check-badge").hidden = !position.in_check;

  renderScanner();
  $("analyze").disabled = scanBusy || moveBusy;
  if (document.activeElement !== $("fen")) $("fen").value = current.pos.fen;

  renderBoard(current, position);
  renderPlayerStrips(current, position);
  if (playing) {
    renderBotPanels();
  } else if (reviewing) {
    renderReviewEvalBar();
    renderReviewPanel();
    if (review.tab === "analysis") {
      renderAnalysis(current);
      if (!$("legal").hidden) renderLegal();
    }
  } else if (puzzling) {
    renderPuzzlePanels();
  } else {
    renderAnalysis(current);
    if (!$("legal").hidden) renderLegal();
  }
  $("progress").hidden = !(scanBusy || searchRunning || (playing && (bot.busy || (bot.insights.active && (bot.insights.verdictBusy || bot.insights.top3Busy)))) || (reviewing && (review.reviewBusy || review.retry?.busy)) || (puzzling && (puz.busy || puz.status === "loading")));
}

async function engineState() {
  try {
    const result = await api("status");
    $("engine").dataset.status = result.status;
    $("engine").querySelector("span").textContent = result.label;
  } catch { $("engine").querySelector("span").textContent = "Local engine offline"; }
  $("engine").title = $("engine").textContent;
}

function wireApp() {
  window.addEventListener("hashchange", setPage);
  document.addEventListener("keydown", event => {
    if (!scanner || $("crop-dialog").open || $("promotion").open) return;
    const inInput = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName || "");
    if (event.key === "Control" && !event.repeat && page === "play" && bot?.insights.active && bot.replay === null && !inInput) {
      bot.insights.ctrlHeld = true;
      if (!bot.busy && !botOver() && bot.pos.turn === bot.playerColor && bot.insights.top3Fen !== bot.pos.fen) {
        fetchInsightsTop3(bot.pos.fen);
      }
      render();
      return;
    }
    const shortcut = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    if (!inInput && shortcut && page === "play" && (key === "y" || (key === "z" && event.shiftKey))) {
      event.preventDefault();
      if (bot.replay === null) redoPlayBot();
      return;
    }
    if (!inInput && shortcut && key === "z") {
      event.preventDefault();
      if (page === "scanner") $("undo").click();
      else if (page === "play" && bot.replay === null) undoPlayBot();
      else if (page === "review" && review?.retry?.active) {
        exitRetry();
        render();
      }
      return;
    }
    if (event.key === "Escape" && page === "play" && bot.replay !== null) {
      showBotReplay(null);
      return;
    }
    if (page === "puzzles" && !inInput && event.key === "Enter" && puz && ["solved", "failed"].includes(puz.status)) {
      event.preventDefault();
      $("puzzle-next").click();
      return;
    }
    if (event.key === "Escape" && (page === "scanner" || page === "play")) {
      tool = selectedSquare = null;
      clearAnnotations();
      if (page === "play" && bot?.premove) bot.premove = null;
      if (page === "scanner") scanner.ply = 0;
      render();
    } else if (page === "review" && review && !inInput) {
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        if (review.showMoves && review.ply > 0) { review.ply--; render(); }
        else seek(review.index - 1);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        const pvLen = review.report?.moves?.[review.index]?.pv?.length || 0;
        if (review.showMoves && review.ply < pvLen) { review.ply++; render(); }
        else seek(review.index + 1);
      } else if (event.key === "Escape" && (review.retry?.active || review.showMoves)) {
        exitRetry();
        review.showMoves = false;
        review.ply = 0;
        render();
      }
    }
  });
  document.addEventListener("keyup", event => {
    if (event.key === "Control" && bot?.insights.ctrlHeld) {
      bot.insights.ctrlHeld = false;
      if (page === "play") render();
    }
  });
  window.addEventListener("blur", () => {
    if (bot?.insights.ctrlHeld) {
      bot.insights.ctrlHeld = false;
      if (page === "play") render();
    }
  });
}

async function init() {
  wireBoard();
  wireScanner();
  wireReview();
  wirePlay();
  wirePuzzles();
  wireLibrary();
  wireApp();
  try {
    const initial = await api("initial");
    initialPos = initial.position;
    appInfo = {maia: Boolean(initial.maia), maiaRange: initial.maia_range || [1100, 1900]};
    puz = makePuzzleState();
    scanner = {...makeView(initial.position), moves:[], undo:[], capture:null, compare:false};
    bot = makeBotState(initial.position);
    for (const theme of initial.themes) $("theme").append(element("option", "", theme));
    setPage();
  } catch (error) { status(error.message); }
  engineState();
  setInterval(engineState, 3000);
}
init();
