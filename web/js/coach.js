"use strict";

let coach;
const coachThemes = {
  allowMate:"Preventing mate", hangPiece:"Keeping pieces safe", allowFork:"Preventing forks", pin:"Pins",
  mateIn1:"Mate in one", mateIn2:"Mate in two", mateIn3:"Mate in three", fork:"Forks",
  hangingPiece:"Undefended pieces", promotion:"Promotion", castling:"Castling",
  development:"Piece development", center:"Center control"
};

let coachRefresh;

function enterCoach(gameKey) {
  clearTimeout(coachRefresh);
  if (coach.gameKey !== gameKey) {
    Object.assign(coach, {gameKey, lesson:null, feedback:null, spar:null, progress:null,
      pos:initialPos, last:null, flipped:false, hint:null, error:"", explain:false, past:[], future:[]});
  }
  if (!coach.lesson) loadCoachLesson();
  else render();
}

function coachCanMove() {
  if (!coach.lesson || coach.busy) return false;
  if (coach.spar) return !coach.pos.outcome.over && coach.pos.turn === coach.lesson.color;
  return !coach.feedback;
}

function coachTurnText() {
  if (!coach.lesson) return "Practice board";
  if (coach.spar && coach.pos.outcome.over) return coach.pos.outcome.reason;
  if (coach.spar && coach.pos.turn !== coach.lesson.color) return "Bot to move";
  if (coach.feedback && !coach.spar) return "Coach’s line";
  return sideName(coach.pos.turn) + " to move";
}

function coachArrowItems() {
  if (!coach.explain || coach.spar || !coach.feedback) return [];
  const entry = coach.feedback.line[Math.max(0, coach.step - 1)];
  if (!entry) return [];
  const arrows = coach.step ? entry.arrows || [] : [];
  return [{move:entry.move, color:"#22c55e", width:18, opacity:".9"},
    ...arrows.map(move => ({move, color:"#60a5fa", width:14, opacity:".88"}))];
}

function renderCoachPanels() {
  const {lesson, feedback, progress, busy, spar, error} = coach;
  const reviewed = Boolean(feedback && !spar);
  const botTurn = spar && !coach.pos.outcome.over && coach.pos.turn !== lesson.color;
  const title = spar ? (spar.blind ? "Pattern test" : "Play it out")
    : lesson ? (lesson.source === "game" ? "From your games" : "Related practice") : "Practice queue";
  $("coach-lesson-title").textContent = title;
  const badge = reviewed && coachThemes[lesson.theme] || (lesson?.due ? "Spaced review" : "");
  $("coach-lesson-kind").hidden = !badge || Boolean(spar);
  $("coach-lesson-kind").textContent = badge;
  $("coach-source").hidden = lesson?.source !== "game" || spar;
  $("coach-source").textContent = lesson?.title || "";

  let message = "Play the move you would choose in a game.";
  if (spar) {
    message = coach.pos.outcome.over ? coach.pos.outcome.reason + (coach.pos.outcome.winner === "draw"
      ? " · Draw" : " · " + sideName(coach.pos.outcome.winner) + " wins")
      : (spar.blind ? "Your first move counts as a test. Finish the game or choose End test for feedback. · " : "Bot difficulty · ") + ratingLabel(spar.rating);
  } else if (reviewed) {
    message = feedback.attempted ? feedback.attempted + (feedback.clean ? " works here." : feedback.accepted
      ? " works with a hint. You’ll revisit this soon." : " misses the strongest idea.") : "Solution revealed.";
    if (feedback.played) message += " In your game you played " + feedback.played + ".";
  } else if (coach.hint) {
    message = coach.hint.message;
    if (coach.hint.repeated) message += " You played the same move in your game.";
  } else if (coach.recallStep) {
    message = "Now find the follow-up after " + coach.replySan + ".";
  } else if (!lesson) {
    message = progress?.game_status === "pending" ? "Reviewing this game. Its practice positions will appear here."
      : progress?.game_status === "failed" ? "The game review failed. Open Game Review to try again."
      : progress?.game_status === "reviewed" ? "No practice positions are due from this game."
      : progress?.pending ? "Game reviews are still running. Check back as they finish."
      : progress?.saved ? "You’re caught up on your practice positions."
      : "Finish or review a game to turn your mistakes into practice positions.";
  }
  $("coach-message").textContent = error || (busy ? (botTurn ? "Bot is thinking…" : "Working…") : message);
  $("coach-prompt").hidden = !coach.hint || busy;
  $("coach-prompt").textContent = coach.hint?.prompt || "";
  $("coach-insight").hidden = !reviewed;
  $("coach-insight").textContent = reviewed ? feedback.insight : "";
  const lineLength = reviewed ? feedback.line.length : 0;
  $("coach-transport").hidden = !lineLength;
  $("coach-line-back").disabled = busy || coach.step === 0;
  $("coach-line-forward").disabled = busy || coach.step >= lineLength;
  $("coach-line-step").textContent = coach.step && lineLength
    ? `${feedback.line[coach.step - 1].san} · ${coach.step}/${lineLength}` : `Start · 0/${lineLength}`;
  $("coach-explain").disabled = busy;
  $("coach-explain").setAttribute("aria-pressed", String(Boolean(coach.explain)));
  const explaining = Boolean(lineLength && coach.explain);
  $("coach-explainer").hidden = !explaining;
  $("coach-move-reason").textContent = explaining
    ? feedback.line[Math.max(0, coach.step - 1)].explanation || feedback.insight : "";
  $("coach-key-move").hidden = !explaining || !feedback.key_step || feedback.key_step === coach.step;
  $("coach-key-move").disabled = busy;

  const line = $("coach-line");
  line.hidden = !reviewed;
  if (reviewed) {
    const focusedStep = line.contains(document.activeElement) ? document.activeElement.dataset.step : undefined;
    const buttons = ["Position", ...feedback.line.map(move => move.san)].map((label, step) => {
      const button = element("button", "", label);
      button.type = "button";
      button.dataset.step = step;
      button.setAttribute("aria-pressed", String(step === coach.step));
      button.onclick = () => seekCoachLine(step);
      return button;
    });
    line.replaceChildren(...buttons);
    if (focusedStep !== undefined) buttons[Number(focusedStep)]?.focus({preventScroll:true});
  }

  $("coach-reveal").hidden = !lesson || reviewed || Boolean(spar);
  $("coach-previous").hidden = Boolean(spar) || !coach.past?.length;
  $("coach-next").hidden = Boolean(spar) || Boolean(lesson && !reviewed && !coach.future?.length);
  $("coach-next").textContent = lesson || coach.future?.length ? "Next position" : "Refresh practice";
  $("coach-related").hidden = !reviewed || !lesson.theme;
  $("coach-test").hidden = !reviewed || !lesson.theme;
  $("coach-spar").hidden = !reviewed;
  $("coach-stop").hidden = !spar;
  $("coach-stop").textContent = spar?.blind ? "End test" : "Back to lesson";
  $("coach-retry").hidden = !botTurn || !error;
  for (const id of ["coach-reveal", "coach-previous", "coach-next", "coach-related", "coach-test", "coach-spar", "coach-stop", "coach-retry"]) {
    $(id).disabled = busy;
  }
  $("coach-play").hidden = Boolean(lesson || progress?.saved || progress?.pending || busy || !progress);
  $("coach-all").hidden = !coach.gameKey;
  $("coach-progress").textContent = progress ? `${progress.ready} personal positions ready · ${progress.saved} saved`
    + (progress.next_due ? " · Next review " + new Date(progress.next_due * 1000).toLocaleString([], {month:"short", day:"numeric", hour:"numeric", minute:"2-digit"}) : "") : "";
  $("coach-focus").replaceChildren(...(progress?.focus || []).map(item =>
    element("span", "badge", `${coachThemes[item.theme]} · ${item.from_games} positions`)));
  const tested = progress?.game_patterns || [];
  $("coach-game-patterns").hidden = !tested.length;
  $("coach-game-patterns").replaceChildren(...tested.map(item => element("li", "",
    `${coachThemes[item.theme]} in this game: ${item.found} found, ${item.missed} missed`)));
}

function coachLessonSnapshot() {
  const {lesson, feedback, pos, last, flipped, step, recallStep, replySan, hint, assisted, explain} = coach;
  return {lesson, feedback, pos, last, flipped, step, recallStep, replySan, hint, assisted, explain};
}

function moveCoachHistory(from, to) {
  if (coach.busy || coach.spar || !from.length) return;
  to.push(coachLessonSnapshot());
  Object.assign(coach, from.pop(), {error:""});
  selectedSquare = null;
  clearAnnotations();
  render();
}

async function loadCoachLesson(theme = null, blind = false) {
  if (coach.busy) return;
  clearTimeout(coachRefresh);
  const gameKey = coach.gameKey;
  coach.busy = true;
  coach.error = "";
  render();
  try {
    const {lesson, progress} = await api("coach/next", {theme, game_key:theme ? null : gameKey, fresh:blind});
    if (gameKey !== coach.gameKey) return;
    if (!theme) coach.progress = progress;
    if (theme && !lesson) {
      coach.error = "No similar position is ready yet.";
      return;
    }
    if (coach.lesson && coach.lesson.id !== lesson?.id) {
      coach.past.push(coachLessonSnapshot());
      coach.future.length = 0;
    }
    Object.assign(coach, {lesson, feedback:null, spar:blind ? {moves:[], rating:bot.nextRating, blind:true} : null,
      step:0, last:null, recallStep:0, hint:null, assisted:false, explain:false,
      pos:lesson?.position || initialPos, flipped:lesson?.color === "black"});
    if (progress.game_status === "pending") {
      coachRefresh = setTimeout(() => {
        if (page === "coach" && coach.gameKey === gameKey) loadCoachLesson();
      }, 2500);
    }
    if (page === "coach") {
      selectedSquare = null;
      clearAnnotations();
    }
  } catch (error) {
    coach.error = error.message;
  } finally {
    coach.busy = false;
    if (page === "coach") {
      if (coach.gameKey !== gameKey) loadCoachLesson();
      else render();
    }
  }
}

async function answerCoach(uci) {
  if (!coachCanMove() || coach.spar) return;
  coach.busy = true;
  const lesson = coach.lesson;
  coach.error = "";
  selectedSquare = null;
  render();
  try {
    const result = await api("coach/answer", {id:lesson.id, move:uci, step:coach.recallStep,
      retry:Boolean(coach.hint), assisted:coach.assisted});
    if (coach.lesson !== lesson) return;
    if (result.state === "retry") {
      coach.hint = result;
      coach.assisted = true;
      return;
    }
    coach.hint = null;
    if (result.state === "continue") {
      Object.assign(coach, {recallStep:result.step, pos:result.reply.position, last:result.reply.move, replySan:result.reply.san});
      return;
    }
    Object.assign(coach, {feedback:result, pos:lesson.position, last:null});
    if (coach.lesson.source === "game") {
      coach.progress.ready = Math.max(0, coach.progress.ready - 1);
      coach.progress.next_due = Math.min(coach.progress.next_due ?? Infinity, coach.feedback.next_due);
    }
  } catch (error) {
    coach.error = error.message;
  } finally {
    coach.busy = false;
    if (page === "coach") {
      if (!coach.lesson) loadCoachLesson();
      else render();
    }
  }
}

function seekCoachLine(step) {
  if (coach.busy || !coach.feedback || step < 0 || step > coach.feedback.line.length) return;
  const entry = coach.feedback.line[step - 1];
  Object.assign(coach, {step, pos:entry?.position || coach.lesson.position, last:entry?.move || null, error:""});
  selectedSquare = null;
  clearAnnotations();
  render();
}

async function playCoachMove(uci) {
  if (!coachCanMove()) return;
  if (!coach.spar) return answerCoach(uci);
  return playCoachSpar(uci);
}

async function playCoachSpar(uci = null) {
  if (coach.busy || !coach.spar) return;
  const {moves, rating} = coach.spar;
  const spar = coach.spar;
  const lesson = coach.lesson;
  coach.busy = true;
  coach.error = "";
  selectedSquare = null;
  render();
  try {
    const start_fen = lesson.position.fen;
    if (uci) {
      const result = await api("move", {start_fen, moves, move:uci});
      if (coach.spar !== spar) return;
      if (spar.blind && moves.length === 0) {
        const feedback = await api("coach/answer", {id:lesson.id, move:uci, game_test:true});
        if (coach.spar !== spar) return;
        coach.feedback = feedback;
      }
      moves.push(uci);
      coach.pos = result.position;
      coach.last = uci;
      if (page === "coach") render();
    }
    if (!coach.pos.outcome.over && coach.pos.turn !== lesson.color) {
      const result = await api("bot-move", {start_fen, moves, rating});
      if (coach.spar !== spar) return;
      moves.push(result.move);
      coach.pos = result.position;
      coach.last = result.move;
    }
  } catch (error) {
    coach.error = error.message;
  } finally {
    coach.busy = false;
    if (page === "coach") {
      if (!coach.lesson) loadCoachLesson();
      else render();
    }
  }
}

function wireCoach() {
  $("coach-reveal").onclick = () => answerCoach(null);
  $("coach-previous").onclick = () => moveCoachHistory(coach.past, coach.future);
  $("coach-next").onclick = () => coach.future.length ? moveCoachHistory(coach.future, coach.past) : loadCoachLesson();
  $("coach-line-back").onclick = () => seekCoachLine(coach.step - 1);
  $("coach-line-forward").onclick = () => seekCoachLine(coach.step + 1);
  $("coach-explain").onclick = () => {
    coach.explain = !coach.explain;
    if (coach.explain && coach.step === 0) seekCoachLine(1);
    else render();
  };
  $("coach-key-move").onclick = () => seekCoachLine(coach.feedback.key_step);
  $("coach-related").onclick = () => loadCoachLesson(coach.lesson.theme);
  $("coach-test").onclick = () => loadCoachLesson(coach.lesson.theme, true);
  $("coach-spar").onclick = () => {
    coach.spar = {moves:[], rating:bot.nextRating};
    seekCoachLine(0);
  };
  $("coach-stop").onclick = () => {
    coach.spar = null;
    if (coach.feedback) seekCoachLine(0);
    else render();
  };
  $("coach-retry").onclick = () => playCoachSpar();
}
