"use strict";
// The birds of a day, all birds so far, and the big player. Uses common.js and the station's species-ac.js.
let view = { day: null, visits: [], before: null, after: null }, shown = [], species = null, feeder = null, at = -1, tab = "days";
let sort = "new", about = { species: [], cards: [], choosable: [] }, withCard = false;
try { sort = localStorage.getItem("portal.sort") || sort; } catch { /* no storage */ }
const MYSTERY = "Mystery bird";
// Each bird's colour for the day, in the order they came.
const COLOURS = ["blue", "green", "orange", "purple", "yellow", "red", "brown", "black", "white"];
const dot = (s, dots) => dots[s] ? [el("span", { className: `dot dot-${dots[s]}`, ariaHidden: "true" })] : [];

function tile(v, title, line, onclick) {
  const still = v.photo ? el("img", { className: "still", src: v.photo, alt: "", loading: "lazy" }) : el("div", { className: "none", textContent: "🐦" });
  const e = el("button", { className: "tile", onclick }, still, ...(v.clip ? [el("span", { className: "play", textContent: "▶" })] : []),
    el("div", { className: "label" }, el("div", {}, ...title), el("span", { textContent: line })));
  if (v.clip) {     // the mouse over a tile plays it, without sound
    let clip = null;
    e.addEventListener("mouseenter", () => {
      clip = el("video", { muted: true, loop: true, playsInline: true, poster: v.photo || "", src: v.clip });
      still.replaceWith(clip);
      clip.play().catch(() => {});
    });
    e.addEventListener("mouseleave", () => { if (clip) { clip.pause(); clip.replaceWith(still); clip.removeAttribute("src"); clip.load(); clip = null; } });
  }
  return e;
}
function count(list, of) {
  const n = {};
  for (const v of list) for (const s of of(v)) n[s] = (n[s] || 0) + 1;
  return n;
}
function chips(box, all, counts, chosen, pick, dots = {}) {
  const chip = (name, ...kids) => el("button", { className: "chip" + (name === chosen ? " on" : ""), ariaPressed: String(name === chosen),
    onclick: () => { pick(name === chosen ? null : name); draw(); } }, ...kids);      // a second click turns it off again
  const list = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  box.replaceChildren(...(list.length > 1 || chosen ? [chip(null, all), ...list.map(([s, n]) => chip(s, ...dot(s, dots), s, " ", el("b", { textContent: n })))] : []));
}
const cardOf = (s) => about.cards.find((c) => c.species === s && c.feeder === feeder) || about.cards.find((c) => c.species === s && c.feeder === null);
const links = (c) => Object.entries(c?.links || {}).flatMap(([site, url], i) =>
  [...(i ? [" · "] : []), el("a", { href: url, target: "_blank", rel: "noopener noreferrer", textContent: site })]);

function draw() {
  const days = tab === "days";
  $("tab-days").classList.toggle("on", days); $("tab-birds").classList.toggle("on", !days);
  document.querySelector(".day").hidden = !days || !view.day;
  $("sort").hidden = !days || view.visits.length < 2;
  for (const b of $("sort").children) { b.classList.toggle("on", b.dataset.sort === sort); b.ariaPressed = String(b.dataset.sort === sort); }
  $("about").hidden = true;
  if (!days) return;
  $("day-label").textContent = view.day ? dayName(view.day) : "";
  $("before").disabled = !view.before; $("after").disabled = !view.after;
  const w = view.weather;
  $("temp-now").hidden = !w || view.day === null || dayName(view.day) !== "Today";
  if (w) $("temp-now").textContent = `🌡️ ${Math.round(w.temp)} ${w.unit}`;

  const feeders = count(view.visits, (v) => v.feeder ? [v.feeder] : []);
  if (feeder && !feeders[feeder]) feeder = null;
  chips($("feeders"), "All feeders", feeders, feeder, (f) => { feeder = f; });
  const here = view.visits.filter((v) => !feeder || v.feeder === feeder);
  $("subtitle").textContent = here.length ? visits(here.length) + (dayName(view.day) === "Today" ? " so far today" : "") : "Who came to the feeder?";
  const both = (v) => [v.species, ...v.also], counts = count(here, both), dots = {};
  for (const v of [...view.visits].reverse()) for (const s of both(v)) dots[s] ||= COLOURS[Object.keys(dots).length % COLOURS.length];
  if (species && !counts[species]) species = null;
  chips($("chips"), "All birds", counts, species, (s) => { species = s; }, dots);
  const more = species ? links(cardOf(species)) : [];
  $("about").hidden = !more.length;
  $("about").replaceChildren(`Learn about the ${species}: `, ...more);

  // A visit with two birds is under both chips, named by the one it was found by.
  shown = here.filter((v) => !species || both(v).includes(species))
    .map((v) => ({ ...v, first: species || v.species, others: both(v).filter((s) => s !== (species || v.species)), dots }));
  if (sort === "old") shown.reverse();
  // By bird: the rarest visitor of the day first, each bird's visits newest first.
  if (sort === "bird") shown.sort((a, b) => counts[a.first] - counts[b.first] || a.first.localeCompare(b.first));
  $("grid").replaceChildren(...shown.map((v, i) => {
    const t = tile(v, title(v), clock(v.time) + (v.feeder ? ` · ${v.feeder}` : ""), null);
    t.onclick = (e) => { withCard = e.ctrlKey || e.metaKey; open(i); };
    return t;
  }));
  $("empty").hidden = view.visits.length > 0;
}
const title = (v) => [...dot(v.first, v.dots), v.first, ...(v.others.length ? [" ", el("small", { textContent: "+ " + v.others.join(", ") })] : [])];
async function load(day) {
  try { view = await api("/api/day" + (day ? `?day=${day}` : "")); problem(); draw(); } catch (err) { problem(err); }
}
async function showBirds() {
  tab = "birds"; draw();
  try {
    const { birds } = await api("/api/birds");
    $("chips").replaceChildren(); $("feeders").replaceChildren();
    $("subtitle").textContent = "Every bird so far";
    $("empty").hidden = birds.length > 0;
    $("grid").replaceChildren(...birds.map((b) => tile(b, [b.species],
      `${visits(b.visits)} · last ${dayName(b.last)}`,
      () => { tab = "days"; species = b.species; feeder = null; load(b.last); })));
    problem();
  } catch (err) { problem(err); }
}

// ---- the big player
let from = null;
function open(i) {
  if (at < 0) from = document.activeElement;
  at = i;
  const v = shown[i];
  $("viewer").hidden = false;
  $("v-video").hidden = !v.clip; $("v-photo").hidden = !!v.clip;
  if (v.clip) { $("v-video").poster = v.photo || ""; $("v-video").src = v.clip; } else $("v-photo").src = v.photo || "";
  $("v-name").replaceChildren(...title(v)); $("v-time").textContent = `${dayName(v.day)}, ${clock(v.time)}`;
  $("v-count").textContent = `${i + 1} / ${shown.length}`;
  $("v-prev").disabled = i === 0; $("v-next").disabled = i === shown.length - 1;
  $("v-form").hidden = $("v-msg").hidden = true;
  $("v-close").focus();
  card();
}

// ---- the bird's card: its picture, numbers and fun facts, as the station has them
function card() {
  const bird = shown[at].first, c = cardOf(bird), box = $("v-card");
  $("v-card-btn").hidden = !about.cards.length;
  $("viewer").classList.toggle("with-card", withCard);
  $("v-card-btn").classList.toggle("on", withCard); $("v-card-btn").ariaPressed = String(withCard);
  box.hidden = !withCard;
  if (!withCard) return;
  const name = el("div", { className: "bc-name", textContent: bird });
  if (!c) { box.replaceChildren(name, el("p", { className: "bc-note", textContent: bird === MYSTERY ? "Nobody knows yet!" : "No card yet." })); return; }
  const line = (cls, text) => text ? [el("div", { className: cls, textContent: text })] : [];
  const facts = [
    c.first && ["First seen", local(c.first).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })],
    c.busiest_hour !== null && ["Favourite time", `around ${new Date(2000, 0, 1, c.busiest_hour).toLocaleTimeString([], { hour: "numeric" })}`],
    c.most_at_once && ["Most at once", c.most_at_once],
    c.rank && ["Rank this year", `#${c.rank} of ${c.ranked}`],
    ["Days seen this year", c.days_this_year],
    c.streak > 1 && ["Visits in a row", `${c.streak} days`]].filter(Boolean);
  const canChoose = about.choosable.includes(bird);
  box.replaceChildren(
    el("div", { className: "bc-top" }, c.picture ? el("img", { src: c.picture, alt: "" }) : el("div", { className: "bc-q", textContent: "?" }),
      ...(canChoose ? [el("button", { className: "pick-btn", textContent: "🖼", title: "Choose this bird's picture", ariaLabel: `Choose ${bird}'s picture`,
        onclick: () => picker.open(bird, async () => { await loadAbout(); if (at >= 0) card(); }) })] : [])),
    name, ...line("bc-sci", c.scientific), ...line("bc-sci", c.feeder && `at ${c.feeder}`),
    el("div", { className: "bc-stats" }, ...[[c.today, "today"], [c.week, "this week"], [c.year, "this year"], [c.all_time, "all time"]].map(([n, label]) =>
      el("div", { className: "bc-stat" }, el("b", { textContent: n }), el("span", { textContent: label })))),
    el("dl", { className: "bc-facts" }, ...facts.flatMap(([k, v]) => [el("dt", { textContent: k }), el("dd", { textContent: v })])),
    ...(c.facts.length ? [el("div", { className: "bc-fun" }, el("b", { textContent: "Fun facts" }), el("ul", {}, ...c.facts.map((f) => el("li", { textContent: f }))))] : []),
    ...line("bc-note", c.note), el("div", { className: "bc-links" }, ...links(c)));
}
async function loadAbout() { try { about = await api("/api/about"); } catch { /* the page works without */ } }
$("v-card-btn").onclick = () => { withCard = !withCard; card(); };
function close() {
  $("v-video").pause(); $("v-video").removeAttribute("src"); $("v-video").load();
  $("viewer").hidden = true; at = -1;
  if (from) from.focus();
}
// The species picker of the station's own pages: "chick" or "bcc" finds Black-capped Chickadee. Other words are sent as typed.
Autocomplete.attach($("v-note"), { species: () => about.species,
  hints: () => Object.entries(count(view.visits, (v) => [v.species, ...v.also])).sort((a, b) => b[1] - a[1]).map(([s]) => s).filter((s) => s !== shown[at]?.species) });
let sending = null;
function ask(kind) {
  sending = kind;
  $("v-ask").textContent = kind === "wrong" ? "What do you think it is? (optional)" : "Hide this visit for everybody now, and ask for its removal?";
  $("v-note").hidden = kind !== "wrong"; $("v-why").hidden = kind === "wrong"; $("v-note").value = $("v-why").value = "";
  $("v-send").textContent = kind === "wrong" ? "Send" : "Flag for removal";
  $("v-form").hidden = false; $("v-msg").hidden = true;
  $("v-note").placeholder = about.species.length ? "Start typing a bird" : "";
  $(kind === "wrong" ? "v-note" : "v-why").focus();
}
$("v-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const v = shown[at], kind = sending;
  try {
    await api(`/api/visits/${v.id}/${kind}`, { note: $(kind === "wrong" ? "v-note" : "v-why").value });
    $("v-form").hidden = true;
    if (kind === "remove") {
      close(); await load(view.day);
      $("done").textContent = "Thanks! It is hidden now, and somebody will decide whether it stays off."; $("done").hidden = false;
      setTimeout(() => { $("done").hidden = true; }, 10000);
      return;
    }
    $("v-msg").textContent = "Thanks! Someone will have a look.";
  } catch (err) {
    // Refused before anything was done: whoever wants it gone must know that everybody still sees it.
    $("v-msg").textContent = kind !== "remove" ? err.message :
      err.status === 429 ? "Too many at once. This visit is still up. Try again later." :
      [403, 422].includes(err.status) ? "The flag was refused, so this visit is still up. Try again with other words, or without a note." : err.message;
  }
  $("v-msg").hidden = false;
});
$("v-wrong").onclick = () => ask("wrong");
$("v-remove").onclick = () => ask("remove");
$("v-cancel").onclick = () => { $("v-form").hidden = true; };
$("v-close").onclick = close;
$("v-prev").onclick = () => open(at - 1);
$("v-next").onclick = () => open(at + 1);
addEventListener("keydown", (e) => {
  if (at < 0 || picker.bird || e.target.tagName === "INPUT") return;
  if (e.key === "Escape") close();
  else if (e.key === "ArrowLeft" && at > 0) open(at - 1);
  else if (e.key === "ArrowRight" && at < shown.length - 1) open(at + 1);
});
let touch = null;     // swipe left or right on a phone
$("viewer").addEventListener("touchstart", (e) => { touch = e.touches[0]; }, { passive: true });
$("viewer").addEventListener("touchend", (e) => {
  const end = e.changedTouches[0], x = touch && end.clientX - touch.clientX, y = touch && end.clientY - touch.clientY;
  touch = null;
  if (Math.abs(x) < 60 || Math.abs(y) > Math.abs(x)) return;
  const to = at + (x < 0 ? 1 : -1);
  if (to >= 0 && to < shown.length) open(to);
});
$("viewer").addEventListener("click", (e) => { if (e.target.id === "viewer") close(); });
$("sort").onclick = (e) => {
  if (!e.target.dataset.sort) return;
  sort = e.target.dataset.sort;
  try { localStorage.setItem("portal.sort", sort); } catch { /* private window */ }
  draw();
};
$("before").onclick = () => load(view.before);
$("after").onclick = () => load(view.after);
$("tab-days").onclick = () => { tab = "days"; load(view.day); };
$("tab-birds").onclick = showBirds;
// New visits appear by themselves on the newest day, unless a clip is open.
setInterval(() => { if (at < 0 && tab === "days" && !view.after && !document.hidden) load(); }, 60000);
// From the collection book: #day=2026-01-31&species=Blue+Jay
const from_book = new URLSearchParams(location.hash.slice(1));
if (location.hash) history.replaceState(null, "", "/");
species = from_book.get("species");
loadAbout().then(() => load(from_book.get("day")));
