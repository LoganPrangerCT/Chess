"use strict";

const $ = id => document.getElementById(id);
const files = "abcdefgh";
const names = {k:"king", q:"queen", r:"rook", b:"bishop", n:"knight", p:"pawn"};
const colors = ["#3b82f6", "#38bdf8", "#f59e0b", "#a78bfa"];
const pieceWeights = {q:9, r:5, b:3, n:3, p:1};
const startCounts = {q:1, r:2, b:2, n:2, p:8};
const clsMeta = {
  brilliant: {label:"Brilliant", symbol:"!!", color:"#26c2a3"},
  great:     {label:"Great",     symbol:"!",  color:"#60a5fa"},
  best:      {label:"Best",      symbol:"★",  color:"#7cb342"},
  excellent: {label:"Excellent", symbol:"✓+", color:"#96bc4b"},
  good:      {label:"Good",      symbol:"✓",  color:"#8ca87d"},
  book:      {label:"Book",      symbol:"≡",  color:"#b89066"},
  inaccuracy:{label:"Inaccuracy",symbol:"?!", color:"#f0c15c"},
  mistake:   {label:"Mistake",   symbol:"?",  color:"#e6912c"},
  miss:      {label:"Miss",      symbol:"✕",  color:"#e05252"},
  blunder:   {label:"Blunder",   symbol:"??", color:"#ef4444"}
};
const keyClasses = new Set(["brilliant", "great", "inaccuracy", "mistake", "miss", "blunder"]);
const badMoveClasses = new Set(["inaccuracy", "mistake", "miss", "blunder"]);
const botChipClasses = new Set(["brilliant", "great", "best", ...badMoveClasses]);
const annotationPalette = {amber:"#f59e0b", green:"#22c55e", blue:"#3b82f6", red:"#ef4444"};

const makeView = pos => ({pos, analysis:null, selected:0, ply:0, flipped:false, last:null, revision:0});
let initialPos = null, reviewSeq = 0;
let puz = null, appInfo = {maia:false, maiaRange:[1100, 1900]};
let scanner, review, bot, page = "scanner", selectedSquare = null, editing = false, tool = null;
let moveBusy = false, scanBusy = false, searchRunning = false, pendingSearch = null;

async function api(route, data) {
  const response = await fetch("/api/" + route, data === undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Request failed.");
  return result;
}

const view = () => page === "review" ? review : page === "play" ? bot : page === "puzzles" ? puz : page === "coach" ? coach : scanner;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const status = message => { $("status").textContent = message; };
const otherSide = side => side === "white" ? "black" : "white";
const sideName = side => side === "black" ? "Black" : "White";
const isWhitePiece = piece => piece === piece.toUpperCase();
const pieceColor = piece => isWhitePiece(piece) ? "white" : "black";
const pieceLabel = piece => sideName(pieceColor(piece)) + " " + names[piece.toLowerCase()];
const activeLine = current => current.analysis?.lines[current.selected];

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, val] of Object.entries(attrs)) {
    node.setAttribute(key, String(val));
  }
  return node;
}

function syncGroupAttr(selector, attr, getValue, activeValue) {
  for (const node of document.querySelectorAll(selector)) {
    node.setAttribute(attr, String(getValue(node) === activeValue));
  }
}

function pieceImage(piece) {
  const img = new Image();
  img.alt = "";
  img.draggable = false;
  img.src = "/assets/cburnett/" + (isWhitePiece(piece) ? "w" : "b") + piece.toUpperCase() + ".png";
  return img;
}

// Grades arrive as {grade: {...}} (coach, puzzle checks) or flattened into a record
// (review timeline items, puzzle meta). Both carry the same fields — see ARCHITECTURE.md.
function gradeOf(x) {
  const g = x?.grade || x;
  if (!g?.class) return null;
  return {
    class: g.class,
    label: g.label ?? clsMeta[g.class]?.label ?? "",
    explanation: g.explanation ?? "",
    win_loss: g.win_loss ?? null,
    cp_loss: g.cp_loss ?? null,
    accuracy: g.accuracy ?? null,
    best_move: g.best_move ?? null,
    best_san: g.best_san ?? null,
    engine_best: g.engine_best === true
  };
}

function gradeLabel(grade, cls, move) {
  const label = grade?.label || clsMeta[cls].label;
  if (grade?.engine_best && grade.best_move === move && cls !== "best" && !badMoveClasses.has(cls)) {
    return "Best move · " + label;
  }
  return label;
}

function gradeBadge(cls, {small = false, tag = "span", className} = {}) {
  const meta = clsMeta[cls] || clsMeta.good;
  const base = className || (small ? "rev-mini-badge" : "cls-badge");
  const node = element(tag, base + " cls-" + cls, meta.symbol);
  if (tag === "button") node.type = "button";
  return node;
}

function formatClock(ms) {
  if (ms < 10000) return (Math.floor(ms / 100) / 10).toFixed(1);
  const total = Math.ceil(ms / 1000);
  return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0");
}

function formatShortEval(whiteScoreText) {
  if (!whiteScoreText || whiteScoreText === "Unavailable") return "0.0";
  if (whiteScoreText.startsWith("#")) return whiteScoreText.replace("#+", "M").replace("#-", "M");
  const num = Number(whiteScoreText);
  if (Number.isFinite(num)) return Math.abs(num).toFixed(1);
  return whiteScoreText;
}

function formatContinuationStep(fen, stepIndex, san, turnStart) {
  const fullmoveBase = Number((fen || "").split(" ")[5]) || 1;
  let fullmove = fullmoveBase;
  let side = turnStart;
  for (let i = 0; i < stepIndex; i++) {
    if (side === "black") {
      fullmove++;
      side = "white";
    } else {
      side = "black";
    }
  }
  if (stepIndex === 0) return (side === "white" ? fullmove + "." : fullmove + "...") + san;
  return (side === "white" ? fullmove + "." : "") + san;
}

function ratingLabel(rating) {
  return rating === "max" ? "Max · Full Leela" : "Level " + rating;
}

function isHumanLevel(rating) {
  return Boolean(appInfo.maia && rating !== "max" && rating >= appInfo.maiaRange[0] - 50 && rating <= appInfo.maiaRange[1] + 50);
}

function botLevelLabel(rating) {
  return ratingLabel(rating) + (isHumanLevel(rating) ? " · Human-like" : "");
}

function accuracyLabel(accuracy) {
  return accuracy == null ? "Accuracy unavailable" : accuracy + "% accuracy";
}

function materialSummary(pieces) {
  const counts = {w:{q:0, r:0, b:0, n:0, p:0}, b:{q:0, r:0, b:0, n:0, p:0}};
  let wMat = 0, bMat = 0;
  for (const piece of Object.values(pieces || {})) {
    const type = piece.toLowerCase();
    if (!pieceWeights[type]) continue;
    const color = isWhitePiece(piece) ? "w" : "b";
    counts[color][type]++;
    if (color === "w") wMat += pieceWeights[type];
    else bMat += pieceWeights[type];
  }
  // Pieces each side has taken from the other, most valuable first.
  const taken = {white: [], black: []};
  for (const type of "qrbnp") {
    for (let i = counts.b[type]; i < startCounts[type]; i++) taken.white.push(type);
    for (let i = counts.w[type]; i < startCounts[type]; i++) taken.black.push(type);
  }
  return {taken, diff: wMat - bMat};
}
