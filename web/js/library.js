"use strict";

let games = [], remaining = [], loadedUser = "", archiveStarted = false, archiveBusy = false, openingGame = false;
let botGames = [];
const USERNAME_KEY = "chesscom-username";

function gameRow({white, black, result, myColor, chips, ended, utc, onOpen}) {
  const button = element("button", "game-row");
  button.type = "button";
  const outcome = result === "1/2-1/2" ? "draw"
    : !myColor || result === "*" ? "none"
    : (result === "1-0") === (myColor === "white") ? "win" : "loss";
  const outcomeTag = element("span", "outcome outcome-" + outcome, {win:"W", loss:"L", draw:"D", none:"·"}[outcome]);
  outcomeTag.title = {win:"Win", loss:"Loss", draw:"Draw", none:result === "*" ? "Unfinished" : ""}[outcome];
  const players = element("span", "game-players");
  const whiteName = element("span", "gp" + (myColor === "white" ? " me" : ""));
  whiteName.append(element("span", "side-swatch white"), element("span", "", white));
  const blackName = element("span", "gp" + (myColor === "black" ? " me" : ""));
  blackName.append(element("span", "side-swatch black"), element("span", "", black));
  players.append(whiteName, element("span", "vs", "vs"), blackName);
  const meta = element("span", "game-meta");
  for (const chip of chips) meta.append(element("span", "chip", chip));
  const dateOptions = {month:"short", day:"numeric", year:"numeric", ...(utc ? {timeZone:"UTC"} : {})};
  meta.append(element("span", "game-date", new Date(ended * 1000).toLocaleDateString(undefined, dateOptions)));
  const resultText = result === "1/2-1/2" ? "½–½" : result === "*" ? "—" : result.replace("-", "–");
  button.append(outcomeTag, players, meta, element("span", "game-result", resultText));
  button.onclick = onOpen;
  return button;
}

function renderGames() {
  $("games").replaceChildren(...games.map(game => {
    const me = String(game.player || "").toLowerCase();
    const myColor = String(game.white).toLowerCase() === me ? "white" : String(game.black).toLowerCase() === me ? "black" : null;
    return gameRow({
      white:game.white, black:game.black, result:game.result, myColor, ended:game.ended, utc:true,
      chips:game.time_class ? [game.time_class[0].toUpperCase() + game.time_class.slice(1)] : [],
      onOpen:() => openGame(game)
    });
  }));
  $("older").hidden = !remaining.length;
}

function botLabel(game) {
  return game.bot_rating ? "Bot " + game.bot_rating : "Leela";
}

function renderBotGames() {
  $("bot-archive").hidden = !botGames.length;
  $("bot-games").replaceChildren(...botGames.map(game => {
    const bot = botLabel(game);
    const chips = [];
    if (game.time_control) chips.push(game.time_control);
    if (game.accuracy != null) chips.push(game.accuracy.toFixed(1) + "%");
    return gameRow({
      white:game.player_color === "white" ? "You" : bot,
      black:game.player_color === "black" ? "You" : bot,
      result:game.result, myColor:game.player_color, chips, ended:game.played_at,
      onOpen:() => openBotGame(game)
    });
  }));
  $("bot-games-status").textContent = botGames.length + (botGames.length === 1 ? " game" : " games");
}

async function loadBotGames() {
  try {
    botGames = (await api("games/bot")).games;
  } catch {
    botGames = [];
  }
  renderBotGames();
}

async function openBotGame(game) {
  if (openingGame) return;
  openingGame = true;
  $("bot-games-status").textContent = "Reviewing…";
  try {
    const bot = botLabel(game);
    const full = await api("review-game", {
      moves:game.moves,
      white:game.player_color === "white" ? "You" : bot,
      black:game.player_color === "black" ? "You" : bot,
      flipped:game.player_color === "black",
      result:game.result,
      bot_rating:game.bot_rating,
      player_color:game.player_color,
      game_key:game.key,
      time_control:game.time_control,
      times:game.times,
      include_nodes:true
    });
    renderBotGames();
    if (page !== "games") return;
    review = makeReviewState(full.nodes[0].position, {
      fromBot:true, fromLibrary:true, moveTimes:game.times.slice(), title:full.title, white:full.white,
      black:full.black, result:full.result, flipped:full.flipped, nodes:full.nodes
    });
    review.report = full;
    location.hash = "review";
  } catch (error) {
    $("bot-games-status").textContent = error.message;
  } finally {
    openingGame = false;
  }
}

function enterLibrary() {
  loadBotGames();
  if (!archiveStarted) loadArchive();
}

async function loadArchive(older = false) {
  if (archiveBusy) return;
  const username = older ? loadedUser : $("username").value.trim();
  if (!username) {
    $("archive-status").textContent = "Enter your Chess.com username";
    return;
  }
  try { localStorage.setItem(USERNAME_KEY, username); } catch {}
  archiveStarted = archiveBusy = true;
  $("load-games").disabled = $("older").disabled = true;
  $("archive-status").textContent = "Loading games…";
  try {
    const result = await api("archive", {username, months:older ? remaining : null});
    loadedUser = username;
    games = older ? [...games, ...result.games] : result.games;
    remaining = result.remaining;
    renderGames();
    const record = {win:0, loss:0, draw:0};
    for (const node of $("games").querySelectorAll(".outcome")) {
      const kind = [...node.classList].find(c => c.startsWith("outcome-"))?.slice(8);
      if (kind in record) record[kind]++;
    }
    $("archive-status").textContent = games.length
      ? games.length + " games · " + loadedUser + " · " + record.win + "W " + record.loss + "L " + record.draw + "D"
      : "No finished standard games";
  } catch (error) {
    $("archive-status").textContent = error.message;
  } finally {
    archiveBusy = $("load-games").disabled = $("older").disabled = false;
  }
}

async function openGame(game) {
  if (openingGame) return;
  openingGame = true;
  const previousStatus = $("archive-status").textContent;
  $("archive-status").textContent = "Opening " + game.title + "…";
  try {
    const result = await api("replay", game);
    $("archive-status").textContent = previousStatus;
    if (page !== "games") return;
    review = makeReviewState(result.nodes[0].position, result);
    location.hash = "review";
    startGameReview(review, game);
  } catch (error) {
    $("archive-status").textContent = error.message;
  } finally { openingGame = false; }
}

function wireLibrary() {
  try { $("username").value = localStorage.getItem(USERNAME_KEY) || ""; } catch {}
  $("archive-form").onsubmit = event => { event.preventDefault(); loadArchive(); };
  $("older").onclick = () => loadArchive(true);
}
