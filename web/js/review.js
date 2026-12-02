"use strict";

function defaultRetryState() {
  return {active:false, busy:false, trialMove:null, trialPos:null, result:null, error:null};
}

function makeReviewState(firstPos, fields) {
  return {
    ...makeView(firstPos),
    ...fields,
    index: 0,
    tab: "review",
    report: null,
    reviewBusy: false,
    reviewError: null,
    reviewId: ++reviewSeq,
    showMoves: false,
    showBestArrow: false,
    retry: defaultRetryState()
  };
}

function reviewDisplayState() {
  if (!review) return {pos:null, last:null};
  if (review.retry?.active) {
    const preIdx = Math.max(0, review.index - 1);
    if (review.retry.trialPos) return {pos:review.retry.trialPos, last:review.retry.trialMove};
    return {pos:review.nodes[preIdx].position, last:preIdx ? review.nodes[preIdx - 1].played : null};
  }
  if (review.tab === "review" && review.showMoves && review.ply) {
    const step = review.report?.moves?.[review.index]?.pv?.[review.ply - 1];
    if (step) return {pos:step.position, last:step.move};
  }
  if (review.tab === "review" && review.showBestArrow && review.index > 0) {
    return {pos:review.nodes[review.index - 1].position, last:null};
  }
  if (review.tab === "analysis" && review.ply) {
    const step = activeLine(review)?.pv?.[review.ply - 1];
    if (step) return {pos:step.position, last:step.move};
  }
  return {pos:review.pos, last:review.last};
}

function renderReviewEvalBar() {
  if (!review || page !== "review") return;
  const moveInfo = review.report?.moves?.[review.index];
  const scoreText = moveInfo?.white_score || activeLine(review)?.white || "0.00";
  const wp = moveInfo?.white_wp ?? activeLine(review)?.white_wp ?? 50;
  renderEvalBar(wp, scoreText, review.flipped);
}

function renderReviewGraph() {
  const svg = $("review-graph");
  const moves = review.report?.moves;
  if (!moves?.length) {
    svg.replaceChildren();
    return;
  }
  const curCls = gradeOf(moves[review.index])?.class;
  const cursorColor = (curCls && clsMeta[curCls]) ? clsMeta[curCls].color : "#3b82f6";
  const dots = [];
  for (let i = 1; i < moves.length; i++) {
    const cls = gradeOf(moves[i])?.class;
    if (!keyClasses.has(cls)) continue;
    dots.push({index: i, color: clsMeta[cls].color, r: i === review.index ? 4.5 : 2.8});
  }
  drawEvalGraph(svg, moves, {cursor: review.index, cursorColor, dots});
}

function reviewPlayerLabel(report, side) {
  if (report.bot?.side === side) return ratingLabel(report.bot.level);
  const rating = report.recorded_ratings?.[side];
  return rating == null ? "" : "PGN rating " + rating;
}

function renderReviewReport() {
  const report = review.report;
  if (!report) return;
  const {summary, moves} = report;
  const cards = ["white", "black"].map(side => {
    const card = element("div", "rating-card " + side);
    const playerLabel = reviewPlayerLabel(report, side);
    const loss = summary.acpl[side];
    card.append(
      element("span", "rc-name", review[side] || sideName(side)),
      element("div", "rc-value", summary.accuracy[side] == null ? "—" : summary.accuracy[side] + "%"),
      element("span", "rc-acc", summary.accuracy[side] == null ? "Accuracy unavailable" : "Accuracy")
    );
    const estimate = summary.estimate?.[side];
    if (estimate && report.bot?.side !== side) {
      const prefix = estimate.edge === "low" ? "≲" : estimate.edge === "high" ? "≳" : "~";
      const perf = element("div", "rc-perf");
      perf.append(element("span", "", "Played like"), element("strong", "", prefix + estimate.rating + " Lichess"),
        element("span", "", estimate.chesscom != null ? "≈ " + estimate.chesscom + " Chess.com · range " + estimate.low + "–" + estimate.high
          : "range " + estimate.low + "–" + estimate.high));
      perf.title = estimate.method === "maia"
        ? "Estimated from how likely each move is for players of each rating (Maia nets). Based on " + estimate.moves + " moves."
        : "Estimated from accuracy only (too few non-book moves for Maia).";
      card.append(perf);
    } else if (report.bot?.side !== side && summary.estimate && side in summary.estimate) {
      card.append(element("span", "rc-acc", "Too few non-book moves to grade"));
    }
    if (loss != null) card.append(element("span", "rc-acc", "Average loss " + loss + " cp"));
    if (playerLabel) card.append(element("span", "rc-acc", playerLabel));
    return card;
  });
  $("review-ratings-grid").replaceChildren(...cards);
  renderStrength(report);
  const opening = summary.opening;
  $("review-opening").hidden = !opening;
  if (opening) $("review-opening").textContent = opening.eco + " · " + opening.name;

  const jumpToClass = (side, cls) => {
    const found = moves.findIndex(m => m.mover === side && gradeOf(m)?.class === cls);
    if (found > 0) {
      review.tab = "review";
      seek(found);
    }
  };

  const rows = Object.keys(clsMeta).map(cls => {
    const meta = clsMeta[cls];
    const wCount = summary.counts.white[cls] || 0;
    const bCount = summary.counts.black[cls] || 0;
    const row = element("div", "breakdown-row");
    const wBtn = element("button", "breakdown-count" + (wCount ? "" : " zero"), String(wCount));
    wBtn.type = "button";
    wBtn.disabled = !wCount;
    wBtn.onclick = () => jumpToClass("white", cls);
    const badge = gradeBadge(cls);
    const bBtn = element("button", "breakdown-count" + (bCount ? "" : " zero"), String(bCount));
    bBtn.type = "button";
    bBtn.disabled = !bCount;
    bBtn.onclick = () => jumpToClass("black", cls);
    row.append(element("span", "breakdown-label", meta.label), wBtn, badge, bBtn);
    return row;
  });
  $("review-breakdown").replaceChildren(...rows);

  const phaseRows = ["opening", "middlegame", "endgame"].map(phase => {
    const row = element("div", "phase-row");
    const label = element("span", "breakdown-label", phase[0].toUpperCase() + phase.slice(1));
    const wCls = summary.phases.white[phase];
    const bCls = summary.phases.black[phase];
    const wBadge = wCls ? gradeBadge(wCls) : element("span", "subtle", "—");
    const bBadge = bCls ? gradeBadge(bCls) : element("span", "subtle", "—");
    row.append(label, wBadge, element("span", ""), bBadge);
    return row;
  });
  $("review-phases").replaceChildren(...phaseRows);
}

function setReviewCoachBadge(cls) {
  const badge = gradeBadge(cls);
  badge.id = "review-move-badge";
  $("review-move-badge").replaceWith(badge);
}

function renderReviewPanel() {
  if (!review) return;
  syncGroupAttr(".review-tabs button", "aria-selected", btn => btn.dataset.reviewTab, review.tab);
  $("review-loading").hidden = !review.reviewBusy;
  $("review-view-review").hidden = review.tab !== "review";
  $("review-view-report").hidden = review.tab !== "report";
  $("review-view-analysis").hidden = review.tab !== "analysis";

  const report = review.report;
  if (report) {
    renderReviewGraph();
    renderTimeGraph();
    renderReviewReport();
  } else {
    $("review-graph").replaceChildren();
    $("review-ratings-grid").replaceChildren();
    $("review-breakdown").replaceChildren();
    $("review-phases").replaceChildren();
  }

  const moveInfo = report?.moves?.[review.index];
  const retry = review.retry;
  if (retry.active) {
    $("review-retry-banner").hidden = false;
    if (retry.busy) {
      $("review-move-badge").hidden = true;
      $("review-move-title").textContent = "Checking your move…";
      $("review-move-score").textContent = "…";
      $("review-move-desc").textContent = "";
    } else if (retry.result) {
      const r = retry.result;
      const g = gradeOf(r);
      const retryCls = g?.class && clsMeta[g.class] ? g.class : "blunder";
      setReviewCoachBadge(retryCls);
      $("review-move-title").textContent = r.trial_san + " · " + gradeLabel(g, retryCls, r.trial_move);
      $("review-move-score").textContent = r.post_white;
      $("review-move-desc").textContent = g?.explanation || "";
    } else {
      $("review-move-badge").hidden = true;
      $("review-move-title").textContent = "Retry";
      $("review-move-score").textContent = moveInfo ? moveInfo.white_score : "—";
      $("review-move-desc").textContent = retry.error || ("Played " + (moveInfo?.san || "—"));
    }
    $("review-show-wrap").hidden = true;
    $("review-show-moves").disabled = true;
  } else {
    $("review-retry-banner").hidden = true;
    if (moveInfo && review.index > 0) {
      const g = gradeOf(moveInfo);
      const cls = g?.class && clsMeta[g.class] ? g.class : "good";
      setReviewCoachBadge(cls);
      $("review-move-title").textContent = moveInfo.san + " · " + gradeLabel(g, cls, moveInfo.uci);
      $("review-move-score").textContent = moveInfo.white_score;
      $("review-move-desc").textContent = g?.explanation || "";
      renderMoveFacts(moveInfo);
    } else {
      $("review-move-facts").replaceChildren();
      $("review-move-badge").hidden = true;
      $("review-move-title").textContent = review.reviewError ? "Review unavailable" : "Start of game";
      $("review-move-score").textContent = moveInfo?.white_score || "0.00";
      $("review-move-desc").textContent = review.reviewError || "";
    }

    const pv = moveInfo?.pv || [];
    $("review-show-moves").disabled = !pv.length;
    $("review-show-moves").setAttribute("aria-pressed", String(review.showMoves));
    $("review-show-wrap").hidden = !(review.showMoves && pv.length);
    if (review.showMoves && pv.length) {
      const baseFen = review.nodes[Math.max(0, review.index - 1)].position.fen;
      const turnStart = review.nodes[Math.max(0, review.index - 1)].position.turn;
      $("review-pv-moves").replaceChildren(...pv.map((step, idx) => {
        const btn = element("button", "", formatContinuationStep(baseFen, idx, step.san, turnStart));
        btn.type = "button";
        btn.setAttribute("aria-pressed", String(review.ply === idx + 1));
        btn.onclick = () => { review.ply = idx + 1; selectedSquare = null; render(); };
        return btn;
      }));
    }
  }

  $("review-recorded").hidden = !review.ply || !review.showMoves;
  $("review-retry").disabled = review.index === 0 || !report;
  $("review-retry").setAttribute("aria-pressed", String(retry.active));
  $("review-best").disabled = review.index === 0 || !moveInfo?.pv?.length;
  $("review-best").setAttribute("aria-pressed", String(Boolean(review.showBestArrow)));
  $("review-next-key").disabled = review.index >= review.nodes.length - 1;

  // 2-column move list
  const list = $("review-movelist");
  const totalPlies = review.nodes.length - 1;
  const pairs = [];
  for (let i = 1; i <= totalPlies; i += 2) {
    const row = element("div", "rev-move-pair");
    row.append(element("span", "ply-num", Math.ceil(i / 2) + "."));
    for (const p of [i, i + 1]) {
      if (p > totalPlies) {
        row.append(element("span", ""));
        continue;
      }
      const san = review.nodes[p].san;
      const mInfo = report?.moves?.[p];
      const mGrade = gradeOf(mInfo);
      const btn = element("button", "rev-move-btn");
      btn.type = "button";
      if (review.index === p) btn.setAttribute("aria-current", "step");
      btn.append(element("span", "", san));
      if (mGrade?.class && mGrade.class !== "good" && mGrade.class !== "excellent") {
        btn.append(gradeBadge(mGrade.class, {small: true}));
        btn.title = mGrade.explanation;
      }
      btn.onclick = () => seek(p);
      row.append(btn);
    }
    pairs.push(row);
  }
  list.replaceChildren(...pairs);
  const selected = list.querySelector('[aria-current="step"]');
  if (selected && list.clientHeight) {
    const bounds = list.getBoundingClientRect();
    const row = selected.getBoundingClientRect();
    if (row.top < bounds.top) list.scrollTop += row.top - bounds.top - 4;
    else if (row.bottom > bounds.bottom) list.scrollTop += row.bottom - bounds.bottom + 4;
  }

  $("review-ply").textContent = review.index + " / " + totalPlies;
  $("rev-first").disabled = review.index === 0;
  $("rev-prev").disabled = review.index === 0;
  $("rev-prev-key").disabled = review.index === 0;
  $("rev-next").disabled = review.index >= totalPlies;
  $("rev-next-key").disabled = review.index >= totalPlies;
  $("rev-last").disabled = review.index >= totalPlies;
}

function exitRetry() {
  if (!review?.retry) return;
  review.retry = defaultRetryState();
  selectedSquare = null;
}

function enterRetry() {
  if (!review || review.index === 0) return;
  review.showMoves = false;
  review.showBestArrow = false;
  review.ply = 0;
  review.retry = {...defaultRetryState(), active: true};
  selectedSquare = null;
  render();
}

async function playRetryMove(uci) {
  if (!review?.retry?.active || review.retry.busy) return;
  const preIdx = Math.max(0, review.index - 1);
  const retry = review.retry;
  retry.busy = true;
  retry.trialMove = uci;
  retry.result = null;
  retry.error = null;
  selectedSquare = null;
  render();
  try {
    const prevMove = review.report?.moves?.[preIdx];
    const mover = review.nodes[preIdx].position.turn;
    const result = await api("coach", {
      previous_win_loss: prevMove?.win_loss || 0,
      player_rating: review.report?.summary?.estimate?.[mover]?.rating ?? null,
      start_fen: review.nodes[0].position.fen,
      moves: review.nodes.slice(0, preIdx).map(node => node.played),
      move: uci
    });
    if (review?.retry !== retry) return;
    retry.trialPos = result.trial_position;
    retry.result = result;
  } catch (error) {
    if (review?.retry !== retry) return;
    retry.trialMove = null;
    retry.trialPos = null;
    retry.error = error.message;
  } finally {
    if (review?.retry === retry) {
      retry.busy = false;
      render();
    }
  }
}

function seek(index) {
  if (page !== "review" || !review) return;
  const target = Math.max(0, Math.min(index, review.nodes.length - 1));
  exitRetry();
  review.showMoves = false;
  review.showBestArrow = false;
  if (target === review.index) {
    review.ply = 0;
    render();
    return;
  }
  review.index = target;
  review.pos = review.nodes[target].position;
  review.last = target ? review.nodes[target - 1].played : null;
  invalidate(review);
  render();
  if (review.tab === "analysis") queueAnalysis();
}

function findKeyMove(dir) {
  if (!review) return;
  const moves = review.report?.moves;
  if (!moves?.length) return seek(review.index + dir);
  for (let i = review.index + dir; i >= 1 && i < moves.length; i += dir) {
    if (keyClasses.has(gradeOf(moves[i])?.class)) return seek(i);
  }
  seek(dir > 0 ? review.nodes.length - 1 : 0);
}

async function startGameReview(targetReview, payload) {
  const rid = targetReview.reviewId;
  targetReview.reviewBusy = true;
  targetReview.reviewError = null;
  if (page === "review" && review === targetReview) render();
  try {
    const report = await api("review-game", payload);
    if (!review || review.reviewId !== rid) return;
    targetReview.report = report;
    targetReview.reviewBusy = false;
    if (page === "review") {
      status("");
      render();
    }
  } catch (error) {
    if (!review || review.reviewId !== rid) return;
    targetReview.reviewBusy = false;
    targetReview.reviewError = error.message;
    if (page === "review") {
      status(error.message);
      render();
    }
  }
}

// ---------------------------------------------------------------------------
// Review extras: Maia strength estimate, move facts, time-per-move chart
// ---------------------------------------------------------------------------

function renderStrength(report) {
  const box = $("review-strength");
  const estimates = report.summary.estimate || {};
  const sides = ["white", "black"].filter(side => estimates[side]?.curve?.length && report.bot?.side !== side);
  box.hidden = !sides.length;
  if (!sides.length) return;
  const rows = sides.map(side => {
    const est = estimates[side];
    const row = element("div", "strength-row");
    const head = element("div", "strength-head");
    const prefix = est.edge === "low" ? "≲" : est.edge === "high" ? "≳" : "~";
    head.append(element("span", "side-swatch " + side), element("strong", "", review[side] || sideName(side)),
      element("span", "subtle", prefix + est.rating + " · " + est.moves + " moves judged"));
    const bars = element("div", "strength-bars");
    const top = Math.max(...est.curve.map(point => point.weight)) || 1;
    for (const point of est.curve) {
      const bar = element("span", "strength-bar");
      bar.style.setProperty("--h", Math.max(4, Math.round(point.weight / top * 100)) + "%");
      bar.classList.toggle("peak", point.weight === top);
      bar.title = point.rating + ": " + Math.round(point.weight * 100) + "% match";
      bar.append(element("i"), element("small", "", String(point.rating).slice(0, 2)));
      bars.append(bar);
    }
    row.append(head, bars);
    return row;
  });
  box.replaceChildren(element("h3", "", "Human match by rating (Maia)"), ...rows);
}

function renderMoveFacts(moveInfo) {
  const facts = [];
  const human = moveInfo.human;
  if (human) {
    const pct = Math.round(human.prob * 100);
    let text = pct + "% of ~" + human.level + " players play " + moveInfo.san;
    if (human.top !== moveInfo.uci) text += " · most play " + human.top_san;
    facts.push({text, cls: "fact-human", title: "Maia " + human.level + " policy"});
  }
  if (moveInfo.tablebase) {
    const tb = moveInfo.tablebase;
    const word = value => value[0].toUpperCase() + value.slice(1);
    facts.push({text: "Tablebase: " + word(tb.before) + (tb.before === tb.after ? "" : " → " + word(tb.after)),
      cls: tb.before === tb.after ? "fact-good" : "fact-bad", title: "Exact result from the 7-piece Syzygy tablebase"});
  }
  const spent = review.moveTimes?.[review.index - 1];
  if (spent != null) facts.push({text: "Spent " + (spent / 1000).toFixed(spent < 10000 ? 1 : 0) + "s", cls: "fact-time"});
  $("review-move-facts").replaceChildren(...facts.map(fact => {
    const chip = element("span", "fact " + fact.cls, fact.text);
    if (fact.title) chip.title = fact.title;
    return chip;
  }));
}

function renderTimeGraph() {
  const svg = $("review-time-graph");
  const times = review.moveTimes;
  svg.hidden = !times?.length;
  if (!times?.length) return;
  const W = 400, H = 30;
  const n = Math.max(1, review.nodes.length - 1);
  const max = Math.max(...times.filter(Number.isFinite), 1000);
  const width = Math.max(1, W / n - 1);
  const nodes = [];
  times.forEach((ms, i) => {
    if (!Number.isFinite(ms)) return;
    const h = Math.max(1.5, Math.sqrt(ms / max) * (H - 3));
    nodes.push(svgEl("rect", {
      x: ((i + 0.5) / n * W - width / 2).toFixed(1),
      y: (H - h).toFixed(1),
      width: width.toFixed(1),
      height: h.toFixed(1),
      fill: i % 2 === 0 ? "#dce4f0" : "#64748b",
      opacity: i === review.index - 1 ? "1" : ".55"
    }));
  });
  svg.replaceChildren(...nodes);
}

function wireReview() {
  for (const tabBtn of document.querySelectorAll(".review-tabs button")) {
    tabBtn.onclick = () => {
      if (!review) return;
      review.tab = tabBtn.dataset.reviewTab;
      exitRetry();
      review.showMoves = review.showBestArrow = false;
      review.ply = 0;
      render();
      if (review.tab === "analysis" && !review.analysis) queueAnalysis();
    };
  }
  const graphSvg = $("review-graph");
  function seekFromGraphEvent(event) {
    if (!review?.report?.moves?.length) return;
    const rect = graphSvg.getBoundingClientRect();
    const frac = Math.max(0, Math.min(1, (event.clientX - rect.left) / Math.max(1, rect.width)));
    seek(Math.round(frac * (review.report.moves.length - 1)));
  }
  let graphDragging = false;
  graphSvg.addEventListener("pointerdown", event => {
    if (event.button !== 0 || !review?.report?.moves?.length) return;
    graphDragging = true;
    graphSvg.setPointerCapture(event.pointerId);
    seekFromGraphEvent(event);
  });
  graphSvg.addEventListener("pointermove", event => { if (graphDragging) seekFromGraphEvent(event); });
  graphSvg.addEventListener("pointerup", () => { graphDragging = false; });
  graphSvg.addEventListener("lostpointercapture", () => { graphDragging = false; });

  $("review-show-moves").onclick = () => {
    if (!review) return;
    review.showBestArrow = false;
    review.showMoves = !review.showMoves;
    review.ply = review.showMoves ? 1 : 0;
    selectedSquare = null;
    render();
  };
  $("review-retry").onclick = () => {
    if (!review) return;
    if (review.retry.active) { exitRetry(); render(); }
    else enterRetry();
  };
  $("review-recorded").onclick = () => seek(review.index);
  $("review-retry-exit").onclick = () => { exitRetry(); render(); };
  $("review-best").onclick = () => {
    if (!review || review.index === 0) return;
    exitRetry();
    review.showBestArrow = !review.showBestArrow;
    review.showMoves = false;
    review.ply = 0;
    render();
  };
  $("review-next-key").onclick = () => findKeyMove(1);
  $("rev-first").onclick = () => seek(0);
  $("rev-prev-key").onclick = () => findKeyMove(-1);
  $("rev-prev").onclick = () => seek(review.index - 1);
  $("rev-next").onclick = () => seek(review.index + 1);
  $("rev-next-key").onclick = () => findKeyMove(1);
  $("rev-last").onclick = () => review && seek(review.nodes.length - 1);
}
