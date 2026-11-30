"use strict";

let games = [], remaining = [], loadedUser = "", archiveStarted = false, archiveBusy = false, openingGame = false;

function renderGames() {
  $("games").replaceChildren(...games.map(game => {
    const button = element("button", "game-row");
    button.type = "button";
    const date = new Date(game.ended * 1000).toLocaleDateString(undefined, {timeZone:"UTC", month:"short", day:"numeric", year:"numeric"});
    const me = String(game.player || "").toLowerCase();
    const myColor = String(game.white).toLowerCase() === me ? "white" : String(game.black).toLowerCase() === me ? "black" : null;
    const outcome = game.result === "1/2-1/2" ? "draw"
      : !myColor ? "none"
      : (game.result === "1-0") === (myColor === "white") ? "win" : "loss";
    const outcomeTag = element("span", "outcome outcome-" + outcome, {win:"W", loss:"L", draw:"D", none:"·"}[outcome]);
    outcomeTag.title = {win:"Win", loss:"Loss", draw:"Draw", none:""}[outcome];
    const players = element("span", "game-players");
    const whiteName = element("span", "gp" + (myColor === "white" ? " me" : ""));
    whiteName.append(element("span", "side-swatch white"), element("span", "", game.white));
    const blackName = element("span", "gp" + (myColor === "black" ? " me" : ""));
    blackName.append(element("span", "side-swatch black"), element("span", "", game.black));
    players.append(whiteName, element("span", "vs", "vs"), blackName);
    const meta = element("span", "game-meta");
    if (game.time_class) meta.append(element("span", "chip", game.time_class[0].toUpperCase() + game.time_class.slice(1)));
    meta.append(element("span", "game-date", date));
    button.append(outcomeTag, players, meta, element("span", "game-result", game.result === "1/2-1/2" ? "½–½" : game.result.replace("-", "–")));
    button.onclick = () => openGame(game);
    return button;
  }));
  $("older").hidden = !remaining.length;
}

async function loadArchive(older = false) {
  if (archiveBusy) return;
  const username = older ? loadedUser : $("username").value.trim();
  if (!username) return;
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
  $("archive-form").onsubmit = event => { event.preventDefault(); loadArchive(); };
  $("older").onclick = () => loadArchive(true);
}
