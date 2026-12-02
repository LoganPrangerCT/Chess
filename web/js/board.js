"use strict";

let dragging = null, rightDrag = null;
let userArrows = [], userMarks = new Map();

const pickAnnotationColor = event => event.shiftKey ? "green" : event.ctrlKey || event.metaKey ? "blue" : event.altKey ? "red" : "amber";

function clearAnnotations() {
  userArrows = [];
  userMarks.clear();
  rightDrag = null;
}

function toggleUserArrow(from, to, color) {
  const move = from + to;
  const idx = userArrows.findIndex(item => item.move === move && item.color === color);
  if (idx >= 0) userArrows.splice(idx, 1);
  else userArrows.push({move, color});
}

function toggleUserMark(square, color) {
  if (userMarks.get(square) === color) userMarks.delete(square);
  else userMarks.set(square, color);
}

const shownPosition = current => {
  if (current === bot) return botDisplayState().pos;
  if (current === review) return reviewDisplayState().pos;
  return current.ply ? activeLine(current)?.pv[current.ply - 1]?.position || current.pos : current.pos;
};

function canMoveOnBoard() {
  if (page === "scanner") return !moveBusy && !scanBusy && !scanner.ply;
  if (page === "review") return Boolean(review?.retry?.active && !review.retry.busy && !review.retry.trialMove);
  if (page === "play") return bot.replay === null && !$("board").hasAttribute("data-bot-preview") && !botOver();
  if (page === "puzzles") return puzzleCanMove();
  if (page === "coach") return coachCanMove();
  return false;
}

function isPremoveMode() {
  return page === "play" && bot && bot.replay === null && !botOver() && (bot.busy || bot.pos.turn !== bot.playerColor);
}

function canPickPiece(pos, piece) {
  if (!piece) return false;
  if (page === "play") return pieceColor(piece) === bot.playerColor;
  if ((page === "review" && review?.retry?.active) || page === "puzzles" || page === "coach") return pieceColor(piece) === pos.turn;
  return true;
}

function resolveCastleUci(pos, source, target) {
  const piece = pos.pieces[source];
  if (piece === "K" && source === "e1") {
    if (target === "h1") return "e1g1";
    if (target === "a1") return "e1c1";
  } else if (piece === "k" && source === "e8") {
    if (target === "h8") return "e8g8";
    if (target === "a8") return "e8c8";
  }
  return source + target;
}

function legalMovesFromTo(pos, source, target) {
  const direct = pos.legal.filter(m => m.uci.startsWith(source + target));
  if (direct.length) return direct;
  const castleUci = resolveCastleUci(pos, source, target);
  if (castleUci !== source + target) {
    return pos.legal.filter(m => m.uci === castleUci);
  }
  return [];
}

function premoveTargets(pos, fromSq, color) {
  const piece = pos.pieces[fromSq];
  if (!piece) return new Set();
  const isWhite = isWhitePiece(piece);
  if ((color === "white") !== isWhite) return new Set();
  const f = files.indexOf(fromSq[0]);
  const r = Number(fromSq[1]);
  const type = piece.toLowerCase();
  const out = new Set();
  const add = (nf, nr) => {
    if (nf >= 0 && nf < 8 && nr >= 1 && nr <= 8) {
      const sq = files[nf] + nr;
      if (sq !== fromSq) out.add(sq);
    }
  };
  if (type === "p") {
    const dir = isWhite ? 1 : -1;
    const startRank = isWhite ? 2 : 7;
    add(f, r + dir);
    if (r === startRank) add(f, r + 2 * dir);
    add(f - 1, r + dir);
    add(f + 1, r + dir);
  } else if (type === "n") {
    for (const [df, dr] of [[1,2],[2,1],[2,-1],[1,-2],[-1,-2],[-2,-1],[-2,1],[-1,2]]) add(f + df, r + dr);
  } else if (type === "k") {
    for (let df = -1; df <= 1; df++) for (let dr = -1; dr <= 1; dr++) if (df || dr) add(f + df, r + dr);
    if (f === 4 && r === (isWhite ? 1 : 8)) {
      add(6, r); add(2, r);
      const rookChar = isWhite ? "R" : "r";
      if (pos.pieces["h" + r] === rookChar) add(7, r);
      if (pos.pieces["a" + r] === rookChar) add(0, r);
    }
  } else {
    const dirs = [];
    if (type === "r" || type === "q") dirs.push([1,0],[-1,0],[0,1],[0,-1]);
    if (type === "b" || type === "q") dirs.push([1,1],[1,-1],[-1,1],[-1,-1]);
    for (const [df, dr] of dirs) {
      for (let step = 1; step < 8; step++) add(f + df * step, r + dr * step);
    }
  }
  return out;
}

function renderBoard(current, position, botPreview = null) {
  const board = $("board");
  board.toggleAttribute("data-bot-preview", Boolean(botPreview));
  const focused = board.contains(document.activeElement) ? document.activeElement.dataset.square : null;
  const enabledEdit = page === "scanner" && editing;
  const premoving = isPremoveMode();
  const canHighlightTargets = !enabledEdit && !current.ply && selectedSquare &&
    (page === "scanner" ||
      (page === "review" && review.retry?.active && !review.retry.busy && !review.retry.trialMove) ||
      (page === "play" && canMoveOnBoard()) ||
      (page === "puzzles" && puzzleCanMove()) || (page === "coach" && coachCanMove()));
  let targets = new Set();
  if (canHighlightTargets) {
    if (premoving) {
      targets = premoveTargets(position, selectedSquare, bot.playerColor);
    } else {
      targets = new Set(position.legal.filter(m => m.uci.startsWith(selectedSquare)).map(m => m.uci.slice(2, 4)));
    }
  }
  const checkSquare = position.check_square;
  const lastMove = current === bot ? botPreview?.trial_move ?? botDisplayState().last : current === review ? reviewDisplayState().last : current.last;
  const playingLive = page === "play" && bot.replay === null && !botPreview;
  const premove = playingLive ? bot.premove : null;
  const bestPly = page === "play" ? bot.replay ?? bot.moves.length : null;
  const botVerdict = page === "play" && bot.insights.active ? botPreview ?? bot.insights.verdicts.get(bestPly) : null;
  const botVerdictCls = gradeOf(botVerdict)?.class || null;
  const showBotBadge = Boolean(
    botVerdictCls &&
    clsMeta[botVerdictCls] &&
    (bot.replay !== null || botVerdict.trial_move === lastMove) &&
    (bot.replay !== null || botChipClasses.has(botVerdictCls))
  );
  const botVerdictDest = showBotBadge ? lastMove?.slice(2, 4) : null;
  const revMove = (page === "review" && !review.retry?.active && !review.ply && review.index > 0)
    ? review.report?.moves?.[review.index] : null;
  const revGrade = gradeOf(revMove);
  const revCls = revGrade?.class || null;
  const revDest = revMove?.uci?.slice(2, 4);
  const revFrom = revMove?.uci?.slice(0, 2);
  const squares = [];
  for (let row = 0; row < 8; row++) {
    for (let col = 0; col < 8; col++) {
      const file = files[current.flipped ? 7 - col : col];
      const rank = String(current.flipped ? row + 1 : 8 - row);
      const square = file + rank;
      const piece = position.pieces[square];
      const isRevSquare = Boolean(revCls && (square === revFrom || square === revDest));
      const isPremoveSq = Boolean(premove && (square === premove.from || square === premove.to));
      const squareButton = element("button", "square " + ((row + col) % 2 ? "dark" : "light"));
      squareButton.type = "button";
      squareButton.dataset.square = square;
      squareButton.classList.toggle("selected", !botPreview && selectedSquare === square);
      squareButton.classList.toggle("target", targets.has(square));
      squareButton.classList.toggle("occupied", Boolean(piece));
      squareButton.classList.toggle("in-check", checkSquare === square);
      const isBotVerdictSquare = Boolean(botVerdictDest && square === botVerdictDest);
      if (isPremoveSq) {
        squareButton.classList.add("premove");
      } else if (isRevSquare || isBotVerdictSquare) {
        squareButton.classList.add("review-tint", "cls-" + (isBotVerdictSquare ? botVerdictCls : revCls));
      } else {
        squareButton.classList.toggle("last", Boolean(lastMove && (lastMove.slice(0, 2) === square || lastMove.slice(2, 4) === square)));
      }
      squareButton.setAttribute("aria-label", square + (piece ? ", " + pieceLabel(piece) : ", empty"));
      const hintColor = page === "coach" && coach.hint?.hint === square ? "amber" : null;
      const markColor = (!botPreview && userMarks.get(square)) || (page === "puzzles" ? puzzleMarkFor(square) : hintColor);
      if (markColor) squareButton.append(element("span", "user-mark mark-" + markColor));
      if (piece) squareButton.append(pieceImage(piece));
      const badgeClass = isBotVerdictSquare ? botVerdictCls : square === revDest && revCls;
      if (clsMeta[badgeClass]) {
        const badge = gradeBadge(badgeClass, {className: "move-cls-badge"});
        squareButton.setAttribute("aria-label", squareButton.getAttribute("aria-label") + ", " + clsMeta[badgeClass].label + " move");
        badge.setAttribute("aria-hidden", "true");
        squareButton.append(badge);
      }
      if (!col) squareButton.append(element("span", "coord rank", rank));
      if (row === 7) squareButton.append(element("span", "coord file", file));
      squares.push(squareButton);
    }
  }
  board.replaceChildren(...squares);
  if (focused) board.querySelector('[data-square="' + focused + '"]')?.focus({preventScroll:true});
  const arrowItems = [];
  if (page === "scanner" && $("arrows-toggle").checked && !current.ply) {
    arrowItems.push(...getAnalysisArrowItems(current));
  } else if (page === "review") {
    const retry = review.retry?.result;
    const beforeMove = review.tab === "review" && review.showBestArrow;
    const hints = moveHintArrows(revMove ?? retry, beforeMove);
    if (review.tab === "analysis" && $("arrows-toggle").checked && !review.ply) {
      arrowItems.push(...getAnalysisArrowItems(current).filter(arrow => !hints.some(hint => hint.move === arrow.move)));
    }
    if (retry?.responses?.length && !retry.mate_line?.length) {
      arrowItems.push({move:retry.responses[0].move, color:"#ef4444", width:18, opacity:".82"});
    }
    arrowItems.push(...hints);
  } else if (page === "puzzles") {
    arrowItems.push(...puzzleArrowItems());
  } else if (page === "coach") {
    arrowItems.push(...coachArrowItems());
  } else if (page === "play" && !playingLive) {
    arrowItems.push(...moveHintArrows(botVerdict));
  } else if (playingLive && bot.insights.active && bot.insights.ctrlHeld && !bot.busy && !botOver() && bot.pos.turn === bot.playerColor && bot.insights.top3Fen === bot.pos.fen && bot.insights.top3Lines?.length) {
    arrowItems.push(...getInsightsTop3ArrowItems());
  }
  if (!botPreview) {
    for (const ua of userArrows) {
      arrowItems.push({move:ua.move, color:annotationPalette[ua.color] || annotationPalette.amber, width:18, opacity:".88"});
    }
    if (rightDrag && rightDrag.from !== rightDrag.to) {
      arrowItems.push({move:rightDrag.from + rightDrag.to, color:annotationPalette[rightDrag.color] || annotationPalette.amber, width:18, opacity:".55"});
    }
  }
  drawBoardArrows(board, current, arrowItems);
}

function moveHintArrows(verdict, beforeMove = false) {
  const grade = gradeOf(verdict);
  const played = verdict?.uci ?? verdict?.trial_move;
  const arrows = [];
  if (grade?.best_move && (beforeMove || (badMoveClasses.has(grade.class) && grade.best_move !== played))) {
    arrows.push({move:grade.best_move, color:"#7cb342", width:20, opacity:".86"});
  }
  if (!beforeMove) {
    for (const move of verdict?.mate_line ?? []) {
      arrows.push({move, color:"#ef4444", width:18, opacity:".82"});
    }
  }
  return arrows;
}

function drawBoardArrows(board, current, items) {
  board.querySelector("svg.board-arrows")?.remove();
  if (!items.length) return;
  const svg = svgEl("svg", {class:"board-arrows", viewBox:"0 0 800 800", "aria-hidden":"true"});
  const coordOf = square => {
    const x = files.indexOf(square[0]), y = 8 - Number(square[1]);
    return [current.flipped ? 7 - x : x, current.flipped ? 7 - y : y];
  };
  const centerOf = ([gx, gy]) => [gx * 100 + 50, gy * 100 + 50];
  for (const {move, color, width, opacity} of items) {
    const g1 = coordOf(move.slice(0, 2)), g2 = coordOf(move.slice(2, 4));
    const [x1, y1] = centerOf(g1), [x2, y2] = centerOf(g2);
    const dx = x2 - x1, dy = y2 - y1;
    const dist = Math.hypot(dx, dy);
    if (dist < 10) continue;

    const grp = svgEl("g", {opacity});
    const shaftW = width || 18;
    const headLen = Math.min(34, Math.max(22, shaftW * 1.65));
    const headHalf = shaftW * 1.15 + 5;
    const dc = Math.abs(g2[0] - g1[0]), dr = Math.abs(g2[1] - g1[1]);
    const isKnight = (dc === 1 && dr === 2) || (dc === 2 && dr === 1);

    let tipX, tipY, baseX, baseY, ux, uy, pathD;
    if (isKnight) {
      // L-shape: longer 2-square leg first, then 90-degree turn for 1-square leg.
      const cx = dc === 2 ? x2 : x1;
      const cy = dc === 2 ? y1 : y2;
      const u1x = Math.sign(cx - x1), u1y = Math.sign(cy - y1);
      const u2x = Math.sign(x2 - cx), u2y = Math.sign(y2 - cy);
      const sx = x1 + u1x * 24, sy = y1 + u1y * 24;
      tipX = x2 - u2x * 12;
      tipY = y2 - u2y * 12;
      baseX = tipX - u2x * headLen;
      baseY = tipY - u2y * headLen;
      ux = u2x; uy = u2y;
      pathD = `M ${sx} ${sy} L ${cx} ${cy} L ${baseX} ${baseY}`;
    } else {
      ux = dx / dist; uy = dy / dist;
      const startOff = Math.min(24, dist * 0.22);
      const tipOff = Math.min(12, dist * 0.14);
      const sx = x1 + ux * startOff, sy = y1 + uy * startOff;
      tipX = x2 - ux * tipOff;
      tipY = y2 - uy * tipOff;
      const clampedHead = Math.min(headLen, Math.max(16, (dist - startOff - tipOff) * 0.55));
      baseX = tipX - ux * clampedHead;
      baseY = tipY - uy * clampedHead;
      pathD = `M ${sx.toFixed(1)} ${sy.toFixed(1)} L ${baseX.toFixed(1)} ${baseY.toFixed(1)}`;
    }

    const shaft = svgEl("path", {
      d: pathD, fill: "none", stroke: color, "stroke-width": shaftW,
      "stroke-linejoin": "round", "stroke-linecap": "butt"
    });
    const px = -uy, py = ux;
    const head = svgEl("polygon", {
      points:
        `${tipX.toFixed(1)},${tipY.toFixed(1)} ` +
        `${(baseX + px * headHalf).toFixed(1)},${(baseY + py * headHalf).toFixed(1)} ` +
        `${(baseX - px * headHalf).toFixed(1)},${(baseY - py * headHalf).toFixed(1)}`,
      fill: color
    });

    grp.append(shaft, head);
    svg.append(grp);
  }
  board.append(svg);
}

function getAnalysisArrowItems(current) {
  const lines = (current.analysis?.lines || []).map((line, index) => ({move:line.move, index}));
  const played = page === "review" ? review.nodes[review.index].played : null;
  if (played && !lines.some(line => line.move === played)) lines.push({move:played, index:3});
  return lines.reverse().map(({move, index}) => ({
    move,
    color: colors[index],
    width: index === current.selected ? 20 : 15,
    opacity: index === current.selected ? ".9" : ".62"
  }));
}

function candidateList(lines, {selected = null, onPick} = {}) {
  return (lines || []).map((item, index) => {
    const gap = index && item.gap !== null ? -item.gap / 100 : null;
    const btn = element("button", "candidate line-" + (index + 1));
    btn.type = "button";
    if (selected !== null && selected !== undefined) {
      btn.setAttribute("aria-pressed", String(selected === index));
    }
    btn.append(
      element("span", "rank-tag", String(index + 1)),
      element("strong", "", item.san),
      element("span", "gap", gap === null ? "" : `${gap < 0 ? "−" : gap > 0 ? "+" : ""}${Math.abs(gap).toFixed(2)} gap`),
      element("span", "line-score", item.score)
    );
    if (onPick) btn.onclick = () => onPick(item, index);
    return btn;
  });
}

function renderAnalysis(current) {
  const result = current.analysis;
  const line = activeLine(current);
  $("evaluation-label").textContent = current.selected ? "Candidate " + (current.selected + 1) : "Best move";
  $("best").textContent = line?.san || (result && !result.detail ? result.summary : "—");
  $("white-score").textContent = line?.white || "—";
  $("balance").value = line?.white_wp ?? 50;
  const candidates = candidateList(result?.lines, {
    selected: current.selected,
    onPick: (_, index) => { current.selected = index; current.ply = 0; render(); }
  });
  if (!candidates.length && result) candidates.push(element("p", "empty", "No candidate moves."));
  else if (!candidates.length) candidates.push(element("p", "empty", searchRunning ? "Leela is thinking…" : "No analysis yet"));
  $("candidates").replaceChildren(...candidates);
  $("insight").hidden = !result?.detail;
  $("insight-title").textContent = result?.summary || "";
  $("insight-detail").textContent = result?.detail || "";
  const next = page === "review" ? review.nodes[review.index + 1] : null;
  $("played").hidden = !next;
  $("played").textContent = next ? "Played " + next.san + (result?.played_score ? " · " + result.played_score + " mover evaluation" : "") : "";
  $("variation").hidden = !line;
  $("variation-moves").replaceChildren(...(line?.pv || []).map((ply, index) => {
    const btn = element("button", "", ply.san);
    btn.setAttribute("aria-pressed", String(current.ply === index + 1));
    btn.onclick = () => { current.ply = index + 1; selectedSquare = null; render(); };
    return btn;
  }));
  $("pv-back").disabled = !current.ply;
  $("pv-next").disabled = !line || current.ply >= line.pv.length;
  $("pv-reset").disabled = !current.ply;
}

function renderEvalBar(wp, scoreText, flipped) {
  const wrap = $("eval-bar-wrap");
  if (!Number.isFinite(wp)) wp = 50;
  wrap.classList.toggle("flipped", flipped);
  wrap.title = "White evaluation " + (scoreText || "0.00");
  const clampedWp = Math.max(3, Math.min(97, wp));
  const whiteH = (clampedWp / 100) * 400;
  const whiteRect = $("eval-bar-white");
  if (flipped) {
    whiteRect.setAttribute("y", "0");
    whiteRect.setAttribute("height", whiteH.toFixed(1));
  } else {
    whiteRect.setAttribute("y", (400 - whiteH).toFixed(1));
    whiteRect.setAttribute("height", whiteH.toFixed(1));
  }
  const label = formatShortEval(scoreText);
  const whiteAhead = wp >= 50;
  if (flipped) {
    $("eval-bar-top").textContent = whiteAhead ? label : "";
    $("eval-bar-bot").textContent = whiteAhead ? "" : label;
  } else {
    $("eval-bar-top").textContent = whiteAhead ? "" : label;
    $("eval-bar-bot").textContent = whiteAhead ? label : "";
  }
}

function drawEvalGraph(svg, points, {cursor = null, cursorColor = "#3b82f6", dots = []} = {}) {
  if (!points?.length) {
    svg.replaceChildren();
    return;
  }
  const W = 400, H = 84, mid = 42;
  const n = Math.max(1, points.length - 1);
  const xAt = idx => points.length === 1 ? W : (idx / n) * W;
  const yAt = wp => Math.max(4, Math.min(H - 4, H - ((Number.isFinite(wp) ? wp : 50) / 100) * (H - 8) - 4));
  const wpOf = pt => pt.wp ?? pt.white_wp;

  const pts = points.length === 1
    ? [`0,${yAt(wpOf(points[0])).toFixed(1)}`, `${W},${yAt(wpOf(points[0])).toFixed(1)}`]
    : points.map((pt, idx) => `${xAt(idx).toFixed(1)},${yAt(wpOf(pt)).toFixed(1)}`);
  const areaPts = `0,${H} ${pts.join(" ")} ${W},${H}`;

  const nodes = [
    svgEl("rect", {x:0, y:0, width:W, height:H, fill:"#131720"}),
    svgEl("polygon", {points:areaPts, fill:"#dce4f0"}),
    svgEl("line", {x1:0, x2:W, y1:mid, y2:mid, stroke:"#64748b", "stroke-opacity":"0.55", "stroke-width":1})
  ];

  if (cursor !== null && cursor !== undefined) {
    const curX = xAt(cursor).toFixed(1);
    nodes.push(svgEl("line", {x1:curX, x2:curX, y1:0, y2:H, stroke:cursorColor, "stroke-width":2}));
  }

  for (const dot of dots) {
    nodes.push(svgEl("circle", {
      cx: xAt(dot.index).toFixed(1),
      cy: yAt(wpOf(points[dot.index])).toFixed(1),
      r: dot.r,
      fill: dot.color,
      stroke: "#0f1115",
      "stroke-width": 1
    }));
  }
  svg.replaceChildren(...nodes);
}

function playerStripInfo(color) {
  if (page === "play") {
    const isYou = color === bot.playerColor;
    return {name: isYou ? "You" : "Leela bot", sub: isYou ? sideName(color) : botLevelLabel(bot.rating), bot: !isYou, clock: Boolean(bot.clock)};
  }
  if (page === "review" && review) {
    const report = review.report;
    const parts = [];
    if (report) parts.push(accuracyLabel(report.summary.accuracy[color]));
    const estimate = report?.summary?.estimate?.[color];
    if (estimate && report.bot?.side !== color) {
      parts.push("played like ~" + (review.fromBot || estimate.chesscom == null ? estimate.rating : estimate.chesscom));
    }
    const rating = report ? reviewPlayerLabel(report, color) : "";
    if (rating) parts.push(rating);
    return {name: review[color] || sideName(color), sub: parts.join(" · ") || sideName(color), bot: report?.bot?.side === color};
  }
  return null;
}

function buildPlayerStrip(node, color, position, material) {
  const info = playerStripInfo(color);
  node.hidden = !info;
  if (!info) return;
  node.classList.toggle("to-move", position.turn === color && !position.outcome?.over);
  const avatar = element("span", "avatar " + color);
  avatar.append(pieceImage(color === "white" ? (info.bot ? "N" : "K") : (info.bot ? "n" : "k")));
  const who = element("div", "who");
  who.append(element("strong", "", info.name), element("small", "", info.sub));
  const taken = element("div", "captured");
  taken.setAttribute("aria-label", "Captured: " + (material.taken[color].map(type => names[type]).join(", ") || "nothing"));
  for (const type of material.taken[color]) {
    const img = pieceImage(color === "white" ? type : type.toUpperCase());
    img.className = "cap-" + type;
    taken.append(img);
  }
  const adv = color === "white" ? material.diff : -material.diff;
  if (adv > 0) taken.append(element("span", "adv", "+" + adv));
  node.replaceChildren(avatar, who, taken);
  if (info.clock) {
    const left = clockLeft(color);
    const clock = element("span", "clock", formatClock(left));
    clock.dataset.color = color;
    clock.classList.toggle("running", bot.clock.running === color);
    clock.classList.toggle("low", left < Math.min(20000, bot.clock.base * 0.2));
    clock.classList.toggle("flagged", bot.clock.flagged === color);
    node.append(clock);
  }
}

function renderPlayerStrips(current, position) {
  const show = page === "play" || page === "review";
  $("player-top").hidden = $("player-bottom").hidden = !show;
  if (!show) return;
  const material = materialSummary(position.pieces);
  const bottom = current.flipped ? "black" : "white";
  const top = otherSide(bottom);
  buildPlayerStrip($("player-top"), top, position, material);
  buildPlayerStrip($("player-bottom"), bottom, position, material);
}

function renderLegal() {
  const current = view();
  const moves = shownPosition(current).legal;
  $("legal").replaceChildren(...moves.map(move => {
    const button = element("button", "", move.san);
    button.disabled = page !== "scanner" || editing || Boolean(current.ply);
    button.onclick = () => play(move.uci);
    return button;
  }));
  if (!moves.length) $("legal").textContent = "No legal moves";
}

function invalidate(current) {
  current.revision++;
  current.analysis = null;
  current.selected = current.ply = 0;
  if (view() === current) selectedSquare = null;
}

function queueAnalysis() {
  if (page === "games" || page === "play") return;
  const current = view();
  if (page === "scanner" && current === scannerHome) {
    clearTimeout(scannerAnalysisTimer);
    scannerAnalysisTimer = null;
  }
  const input = {fen:current.pos.fen, speed:$("speed").value,
    played:current === review ? review.nodes[review.index].played : null};
  pendingSearch = {current, revision:current.revision, input};
  if (!searchRunning) processAnalysis();
}

async function processAnalysis() {
  searchRunning = true;
  while (pendingSearch) {
    const {current, revision, input} = pendingSearch;
    pendingSearch = null;
    if (current.revision !== revision) continue;
    if ((page === "scanner" || page === "review") && view() === current) {
      status("Analyzing for " + sideName(current.pos.turn) + "…");
      render();
    }
    try {
      const result = await api("analyze", input);
      if (current.revision !== revision) continue;
      current.analysis = result;
      current.selected = current.ply = 0;
      if ((page === "scanner" || page === "review") && view() === current) {
        status(result.lines.length ? "" : result.summary + ".");
      }
    } catch (error) {
      if (current.revision === revision && (page === "scanner" || page === "review") && view() === current) {
        status(error.message);
      }
    }
  }
  searchRunning = false;
  render();
}

function playMoveChoice(uci) {
  clearAnnotations();
  if (page === "play") return playBotUserMove(uci);
  if (page === "puzzles") return playPuzzleMove(uci);
  if (page === "coach") return playCoachMove(uci);
  if (page === "review" && review?.retry?.active) return playRetryMove(uci);
  return play(uci);
}

function tryMove(source, target) {
  if (source === target) return;
  if (page === "scanner" && editing) {
    selectedSquare = null;
    return changePosition("edit", {source, target});
  }
  if (isPremoveMode()) return queuePremove(source, target);
  const current = view();
  const pos = shownPosition(current);
  const legal = legalMovesFromTo(pos, source, target);
  if (!legal.length) {
    status("Choose a legal destination.");
    return;
  }
  if (legal.length === 1) return playMoveChoice(legal[0].uci);
  const dialog = $("promotion");
  $("promotion-pieces").replaceChildren(...legal.map(move => {
    const piece = move.uci[4];
    const name = names[piece];
    const choice = element("button", "promotion-choice");
    choice.type = "button";
    choice.autofocus = piece === "q";
    choice.append(pieceImage(pos.turn === "white" ? piece.toUpperCase() : piece),
      element("span", "", name[0].toUpperCase() + name.slice(1)));
    choice.onclick = () => { dialog.close(); playMoveChoice(move.uci); };
    return choice;
  }));
  dialog.showModal();
}

function selectSquare(square) {
  if (!canMoveOnBoard()) return;
  const current = view();
  const pos = shownPosition(current);
  const piece = pos.pieces[square];
  const premoving = isPremoveMode();
  if (page === "scanner" && tool) {
    const chosen = tool;
    tool = null;
    changePosition("edit", {target:square, piece:chosen === "remove" ? null : chosen});
  } else if (selectedSquare && selectedSquare !== square && (
    (page === "scanner" && (editing || !piece)) ||
    (premoving && premoveTargets(pos, selectedSquare, bot.playerColor).has(square)) ||
    (!premoving && legalMovesFromTo(pos, selectedSquare, square).length > 0)
  )) {
    tryMove(selectedSquare, square);
  } else {
    if (piece && !canPickPiece(pos, piece)) {
      selectedSquare = null;
      render();
      return;
    }
    selectedSquare = selectedSquare !== square && piece ? square : null;
    render();
  }
}

function flipBoard() {
  view().flipped = !view().flipped;
  selectedSquare = null;
  render();
}

function wireBoard() {
  const board = $("board");
  const stage = board.parentElement;
  board.addEventListener("click", event => {
    const square = event.target.closest("[data-square]")?.dataset.square;
    if (square && event.detail === 0) selectSquare(square);
  });
  board.addEventListener("contextmenu", event => {
    event.preventDefault();
  });
  stage.addEventListener("pointerdown", event => {
    if (board.hasAttribute("data-bot-preview")) return;
    const square = event.target.closest("[data-square]")?.dataset.square;
    const piece = event.target.closest("#palette button")?.dataset.piece;
    if (!square && !piece) return;
    if (event.button === 2 && square) {
      event.preventDefault();
      rightDrag = {from: square, to: square, color: pickAnnotationColor(event), pointer: event.pointerId};
      stage.setPointerCapture(event.pointerId);
      return;
    }
    if (event.button === 0 && !dragging) {
      if (userArrows.length || userMarks.size) {
        clearAnnotations();
        render();
      }
      if (piece ? page !== "scanner" || moveBusy || scanBusy : !canMoveOnBoard()) return;
      dragging = {square, piece, page, current:view(), x:event.clientX, y:event.clientY, pointer:event.pointerId, ghost:null};
      stage.setPointerCapture(event.pointerId);
    }
  });
  stage.addEventListener("pointermove", event => {
    if (rightDrag && rightDrag.pointer === event.pointerId) {
      const hovered = document.elementFromPoint(event.clientX, event.clientY)?.closest("[data-square]")?.dataset.square;
      if (hovered && hovered !== rightDrag.to) {
        rightDrag.to = hovered;
        render();
      }
      return;
    }
    if (!dragging || dragging.pointer !== event.pointerId || dragging.page !== page || dragging.current !== view()) return;
    const current = view();
    const pos = shownPosition(current);
    const piece = dragging.piece || pos.pieces[dragging.square];
    if (!canPickPiece(pos, piece)) return;
    if (!dragging.ghost && Math.hypot(event.clientX - dragging.x, event.clientY - dragging.y) > 5) {
      dragging.ghost = pieceImage(piece);
      dragging.ghost.className = "drag-ghost";
      dragging.ghost.width = board.clientWidth / 8;
      document.body.append(dragging.ghost);
    }
    if (dragging.ghost) {
      dragging.ghost.style.left = event.clientX + "px";
      dragging.ghost.style.top = event.clientY + "px";
    }
  });
  stage.addEventListener("pointerup", event => {
    if (page === "scanner" && scanner === scannerHome && scannerAnalysisTimer) scheduleScannerAnalysis();
    if (rightDrag && rightDrag.pointer === event.pointerId) {
      const {from, to, color} = rightDrag;
      rightDrag = null;
      if (from === to) {
        if (isPremoveMode() && bot.premove) {
          bot.premove = null;
          status("");
        } else {
          toggleUserMark(from, color);
        }
        tool = selectedSquare = null;
      } else {
        toggleUserArrow(from, to, color);
      }
      render();
      return;
    }
    if (!dragging || dragging.pointer !== event.pointerId) return;
    const {square, piece, ghost, page:startedPage, current} = dragging;
    dragging = null;
    ghost?.remove();
    if (startedPage !== page || current !== view()) return;
    const hovered = document.elementFromPoint(event.clientX, event.clientY);
    const target = hovered?.closest("[data-square]")?.dataset.square;
    if (ghost && target && target !== square) {
      if (page === "scanner" && (piece || scanner === scannerHome)) {
        tool = selectedSquare = null;
        changePosition("edit", piece ? {target, piece} : {source:square, target});
      } else {
        tryMove(square, target);
      }
    } else if (!ghost && piece && hovered?.closest("#palette button")?.dataset.piece === piece) {
      selectPalettePiece(piece);
    } else if (!ghost && target && target === square) {
      selectSquare(square);
    }
  });
  stage.addEventListener("lostpointercapture", event => {
    if (dragging?.pointer === event.pointerId) {
      dragging.ghost?.remove();
      dragging = null;
    }
    if (rightDrag?.pointer === event.pointerId) {
      rightDrag = null;
      render();
    }
  });

  $("board-flip").onclick = flipBoard;
  $("analyze").onclick = queueAnalysis;
  $("pv-back").onclick = () => { view().ply--; render(); };
  $("pv-next").onclick = () => { view().ply++; render(); };
  $("pv-reset").onclick = () => { view().ply = 0; render(); };
  $("copy-line").onclick = async () => {
    try {
      await navigator.clipboard.writeText(activeLine(view()).pv.map(ply => ply.san).join(" "));
      status("");
    } catch { status("The browser could not copy this line."); }
  };
  $("legal-toggle").onclick = () => {
    const list = $("legal");
    list.hidden = !list.hidden;
    $("legal-toggle").setAttribute("aria-expanded", String(!list.hidden));
    $("legal-toggle").textContent = list.hidden ? "Show legal moves" : "Hide legal moves";
    if (!list.hidden) renderLegal();
  };
  $("arrows-toggle").onchange = render;
}
