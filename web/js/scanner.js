"use strict";

let stream = null, area = null, cropDraft = null, cropStart = null, cropAction = null;
let video = null;
let scannerAnalysisTimer;

function scheduleScannerAnalysis() {
  clearTimeout(scannerAnalysisTimer);
  scannerAnalysisTimer = setTimeout(() => {
    scannerAnalysisTimer = null;
    if (page !== "scanner" || scanner !== scannerHome || $("crop-dialog").open) return;
    if (moveBusy || scanBusy || dragging || rightDrag) scheduleScannerAnalysis();
    else queueAnalysis();
  }, 2000);
}

function remember(current = scanner) {
  current.undo.push({pos:current.pos, capture:current.capture,
    compare:current.compare, flipped:current.flipped, moves:current.moves, last:current.last,
    branchStart:current.branchStart});
  if (current.undo.length > 40) current.undo.shift();
}

function loadPosition(pos, current = scanner) {
  current.pos = pos;
  invalidate(current);
}

async function changePosition(route, data) {
  if (page !== "scanner" || moveBusy || scanBusy) return;
  const current = scanner;
  moveBusy = true;
  render();
  try {
    const result = await api(route, {fen:current.pos.fen, ...data});
    remember(current);
    if (route === "move") {
      if (!current.moves.length) current.branchStart = current.pos;
      current.moves = [...current.moves, result.san];
      current.last = data.move;
      loadPosition(result.position, current);
    } else {
      current.moves = [];
      current.last = current.branchStart = null;
      loadPosition(result, current);
    }
    if (page === "scanner" && scanner === current) {
      status("");
      if (current === scannerHome) scheduleScannerAnalysis();
      else if (route === "move") queueAnalysis();
    }
  } catch (error) {
    if (page === "scanner" && scanner === current) status(error.message);
  } finally {
    moveBusy = false;
    render();
  }
}

function play(uci) { return changePosition("move", {move:uci}); }

function editMode(active) {
  editing = active;
  tool = selectedSquare = null;
  scanner.ply = 0;
  render();
}

function frameSize() { return {w:video.videoWidth, h:video.videoHeight}; }

function stopSharing() {
  stream?.getTracks().forEach(track => track.stop());
  stream = null;
  video.srcObject = null;
  area = null;
}

async function sharing(replace = false) {
  if (stream && !replace) return;
  if (!navigator.mediaDevices?.getDisplayMedia) throw new Error("Screen sharing requires a desktop browser and the local app address.");
  const next = await navigator.mediaDevices.getDisplayMedia({video:true, audio:false, preferCurrentTab:false});
  stopSharing();
  stream = next;
  video.srcObject = next;
  next.getVideoTracks()[0].addEventListener("ended", () => {
    if (stream === next) {
      stopSharing();
      if ($("crop-dialog").open) $("crop-dialog").close();
      if (page === "scanner") status("Screen sharing ended. Select an area to reconnect.");
      render();
    }
  });
  await video.play();
}

function paintCrop() {
  const canvas = $("crop-canvas"), ctx = canvas.getContext("2d");
  ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
  if (!cropDraft) return;
  const {x, y, w, h} = cropDraft;
  ctx.fillStyle = "rgba(0,0,0,.55)";
  ctx.fillRect(0, 0, canvas.width, y);
  ctx.fillRect(0, y+h, canvas.width, canvas.height-y-h);
  ctx.fillRect(0, y, x, h);
  ctx.fillRect(x+w, y, canvas.width-x-w, h);
  ctx.lineWidth = 3;
  ctx.strokeStyle = colors[0];
  ctx.strokeRect(x, y, w, h);
}

function updateCrop() {
  if (!$("crop-dialog").open || !stream) return;
  paintCrop();
  requestAnimationFrame(updateCrop);
}

async function selectArea(action = null, replace = false) {
  try {
    await sharing(replace);
    if (page !== "scanner") return;
    cropAction = action;
    cropStart = null;
    cropDraft = area ? {...area} : null;
    const canvas = $("crop-canvas"), size = frameSize();
    canvas.width = size.w;
    canvas.height = size.h;
    $("save-crop").disabled = !cropDraft;
    $("crop-info").textContent = cropDraft ? cropDraft.w + " × " + cropDraft.h : "";
    const alreadyOpen = $("crop-dialog").open;
    if (!alreadyOpen) {
      $("crop-dialog").showModal();
      updateCrop();
    }
  } catch (error) {
    status(error.name === "NotAllowedError" ? "Screen sharing was canceled." : error.message);
  }
}

function cropPoint(event) {
  const canvas = $("crop-canvas");
  const bounds = canvas.getBoundingClientRect();
  return {x:Math.max(0, Math.min(canvas.width, Math.round((event.clientX - bounds.left) * canvas.width / bounds.width))),
    y:Math.max(0, Math.min(canvas.height, Math.round((event.clientY - bounds.top) * canvas.height / bounds.height)))};
}

async function scanBoard(turn) {
  if (scanBusy || moveBusy) return;
  const current = scanner;
  if (!area || !stream) return selectArea({turn});
  const {w,h} = frameSize();
  if (w !== area.frameW || h !== area.frameH) {
    area = null;
    return selectArea({turn});
  }
  scanBusy = true;
  status("Reading the board…");
  render();
  try {
    const frame = document.createElement("canvas");
    const scale = Math.min(1, 1200 / Math.max(area.w, area.h));
    frame.width = Math.round(area.w * scale);
    frame.height = Math.round(area.h * scale);
    frame.getContext("2d").drawImage(video, area.x, area.y, area.w, area.h, 0, 0, frame.width, frame.height);
    const result = await api("scan", {image:frame.toDataURL("image/png").split(",")[1],
      turn, flipped:current.flipped, theme:$("theme").value});
    remember(current);
    current.capture = result.capture;
    current.flipped = result.flipped;
    current.compare = false;
    current.moves = [];
    current.last = current.branchStart = null;
    loadPosition(result.position, current);
    if (page === "scanner" && scanner === current) {
      clearAnnotations();
      editMode(false);
      status("");
      scheduleScannerAnalysis();
    }
  } catch (error) {
    if (page === "scanner" && scanner === current) status(error.message);
  } finally {
    scanBusy = false;
    render();
  }
}

function selectPalettePiece(piece) {
  tool = tool === piece ? null : piece;
  selectedSquare = null;
  scanner.ply = 0;
  render();
}

function renderScanner() {
  $("side").value = scanner.pos.turn;
  $("side").disabled = moveBusy || scanBusy;
  $("branch-label").textContent = scanner.moves.length ? "What-if · " + scanner.moves.join(" ") : "What-if line";
  $("branch-label").title = $("branch-label").textContent;
  $("undo").disabled = !scanner.undo.length || moveBusy || scanBusy;
  $("reset").disabled = !scanner.moves.length || moveBusy || scanBusy;
  for (const id of ["scan", "select-area", "white", "black"]) $(id).disabled = scanBusy || moveBusy;
  $("remove").setAttribute("aria-pressed", String(tool === "remove"));
  for (const button of $("palette").children) {
    button.disabled = moveBusy || scanBusy;
    button.setAttribute("aria-pressed", String(button.dataset.piece === tool));
  }
}

function wireScanner() {
  video = $("shared-video");
  const canvas = $("crop-canvas");
  canvas.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    cropStart = cropPoint(event);
    cropDraft = null;
    $("save-crop").disabled = true;
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", event => {
    if (!cropStart) return;
    const point = cropPoint(event);
    cropDraft = {x:Math.min(point.x, cropStart.x), y:Math.min(point.y, cropStart.y),
      w:Math.abs(point.x - cropStart.x), h:Math.abs(point.y - cropStart.y)};
    const {w,h} = cropDraft;
    $("save-crop").disabled = Math.min(w,h) < 96 || Math.abs(w-h) > Math.max(w,h) * .2;
    $("crop-info").textContent = w + " × " + h + ($("save-crop").disabled ? " · Select a square board" : "");
  });
  canvas.addEventListener("lostpointercapture", () => { cropStart = null; });

  $("save-crop").onclick = () => {
    const size = frameSize();
    area = {...cropDraft, frameW:size.w, frameH:size.h};
    $("crop-dialog").close();
    if (cropAction) scanBoard(cropAction.turn);
    else { status(""); render(); }
  };
  $("close-crop").onclick = () => $("crop-dialog").close();
  $("crop-dialog").addEventListener("close", () => {
    if (page === "scanner" && scanner === scannerHome && !scanBusy && !scanner.analysis) scheduleScannerAnalysis();
  });
  $("change-source").onclick = () => selectArea(cropAction, true);
  $("select-area").onclick = () => selectArea();
  $("scan").onclick = () => scanBoard(scanner.pos.turn);
  $("white").onclick = () => scanBoard("white");
  $("black").onclick = () => scanBoard("black");
  $("side").onchange = event => changePosition("turn", {turn:event.target.value});
  $("compare").onclick = () => { scanner.compare = !scanner.compare; render(); };
  $("close-capture").onclick = () => { scanner.compare = false; render(); };
  $("undo").onclick = () => {
    if (!scanner.undo.length) return;
    Object.assign(scanner, scanner.undo.pop());
    invalidate(scanner);
    status("");
    render();
    if (scanner === scannerHome) scheduleScannerAnalysis();
  };
  $("reset").onclick = () => {
    if (!scanner.branchStart) return;
    remember();
    loadPosition(scanner.branchStart);
    scanner.moves = [];
    scanner.last = scanner.branchStart = null;
    render();
    if (scanner === scannerHome) scheduleScannerAnalysis();
    else queueAnalysis();
  };
  $("edit-toggle").onclick = () => editMode(!editing);
  $("done-edit").onclick = () => editMode(false);
  $("remove").onclick = () => {
    tool = tool === "remove" ? null : "remove";
    selectedSquare = null;
    render();
  };
  for (const piece of "KQRBNPkqrbnp") {
    const button = element("button");
    button.type = "button";
    button.dataset.piece = piece;
    button.setAttribute("aria-label", "Place " + pieceLabel(piece));
    button.append(pieceImage(piece));
    button.onclick = event => { if (event.detail === 0) selectPalettePiece(piece); };
    $("palette").append(button);
  }
  $("clear").onclick = () => changePosition("position", {fen:"8/8/8/8/8/8/8/8 " + scanner.pos.turn[0] + " - - 0 1"});
  $("fen-form").onsubmit = event => { event.preventDefault(); changePosition("position", {fen:$("fen").value}); };
}
