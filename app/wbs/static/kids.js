"use strict";
const BASE = document.documentElement.dataset.base || "";   // set when a proxy serves the app under a path
// Kids' page: the day's bird clips. Hover plays a tile silently; click opens a big player with ◀ ▶.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// Species colour markers: the API sends an emoji per species (Home Assistant shows those as text), but emoji
// look different on every platform and font (Android drew one as a circle on a chip and a square on a card).
// The page draws its own round dot in a fixed colour for each one instead.
const DOT_COLOURS = { "🔵": "blue", "🟢": "green", "🟠": "orange", "🟣": "purple", "🟡": "yellow", "🔴": "red",
                      "🟤": "brown", "⚫": "black", "⚪": "white", "❔": "unknown" };
const dot = (e) => DOT_COLOURS[e] ? `<span class="dot dot-${DOT_COLOURS[e]}" aria-hidden="true"></span>` : (e ? esc(e) + " " : "");
const store = { get(k, d) { try { return localStorage.getItem(k) ?? d; } catch (e) { return d; } },
                set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } } };

const params = new URLSearchParams(location.search);
const localToday = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const state = { day: params.get("day") || localToday(), species: params.get("species") || "",
                feeder: parseInt(params.get("feeder"), 10) || 0, feeders: [],   // 0 = every feeder
                sort: store.get("unsub.kidsSort", document.body.dataset.sort || "new"), visits: [], shown: [], open: -1,
                card: false, flagged: {} };

const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const shiftDay = (day, n) => { const d = new Date(day + "T12:00:00"); d.setDate(d.getDate() + n); return d.toISOString().slice(0, 10); };
function dayLabel(day) {
  const today = localToday();
  if (day === today) return "Today";
  if (day === shiftDay(today, -1)) return "Yesterday";
  return new Date(day + "T12:00:00").toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
}

function sortVisits(visits, how) {
  const v = [...visits];
  if (how === "old") return v.sort((a, b) => a.ts - b.ts);
  // By bird: the rarest visitor of the day first, then the next rarest; each bird's visits newest first.
  const n = (sp) => state.counts?.[sp] || 0;
  if (how === "bird") return v.sort((a, b) => n(a.species) - n(b.species) || a.species.localeCompare(b.species) || b.ts - a.ts);
  return v.sort((a, b) => b.ts - a.ts);   // newest first (default)
}

function setUrl() {
  const p = new URLSearchParams();
  if (state.day !== localToday()) p.set("day", state.day);
  if (state.species) p.set("species", state.species);
  if (state.feeder) p.set("feeder", state.feeder);
  history.replaceState(null, "", `${BASE}/` + (p.toString() ? "?" + p : ""));
}

async function load(keepPlaying = false) {
  const q = new URLSearchParams({ day: state.day });
  const r = await fetch(`${BASE}/api/public/day?${q}`);
  const data = await r.json();
  state.visits = data.visits.map((v) => ({ ...v, clip: v.clip && BASE + v.clip, poster: v.poster && BASE + v.poster,
    posters: Object.fromEntries(Object.entries(v.posters || {}).map(([s, p]) => [s, p && BASE + p])) }));
  state.dayCounts = data.counts;
  state.feeders = data.feeders || [];   // empty with a single feeder: then nothing below mentions feeders
  if (!state.feeders.some((f) => f.id === state.feeder)) state.feeder = 0;
  state.dots = data.dots || {};
  const w = data.weather;   // outdoor temperature now (today only, and only while the sensor is reporting)
  $("#temp-now").hidden = !w;
  if (w) {
    $("#temp-now").textContent = `🌡️ ${w.temp} ${w.unit}`;
    $("#temp-now").title = `Outside now (${new Date(w.ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })})`;
  }
  state.about = data.about || {};
  render(keepPlaying);
}

const feederName = (id) => state.feeders.find((f) => f.id === id)?.name || "";

// How many visits each bird made to the chosen feeder; a visit with two species counts for both, as in the day's counts.
function speciesCounts(visits) {
  const n = {};
  for (const v of visits) for (const sp of [v.species, ...(v.also || [])]) n[sp] = (n[sp] || 0) + 1;
  return Object.fromEntries(Object.entries(n).sort((a, b) => b[1] - a[1]));
}

// One chip per feeder that had visits, once a second feeder had some too (or while one is chosen).
function renderFeeders() {
  const busy = state.feeders.filter((f) => f.visits || f.id === state.feeder);
  $("#feeders").innerHTML = busy.length > 1 || state.feeder
    ? `<button class="chip ${state.feeder ? "" : "on"}" data-feeder="0">All feeders</button>` + busy.map((f) =>
        `<button class="chip ${f.id === state.feeder ? "on" : ""}" data-feeder="${f.id}">${esc(f.name)}<b>${f.visits}</b></button>`).join("")
    : "";
  $$("#feeders .chip").forEach((c) => c.addEventListener("click", () => {
    state.feeder = +c.dataset.feeder === state.feeder ? 0 : +c.dataset.feeder; setUrl(); render(); }));
}

function render(keepPlaying) {
  const visits = state.visits.filter((v) => !state.feeder || v.feeder === state.feeder);
  state.counts = state.feeder ? speciesCounts(visits) : state.dayCounts;
  renderFeeders();
  $("#day-label").textContent = dayLabel(state.day);
  $("#next-day").disabled = state.day >= localToday();
  const total = visits.length;   // a visit with two species counts once here
  $("#subtitle").textContent = total ? `${total} visit${total === 1 ? "" : "s"} ${state.day === localToday() ? "so far today" : ""}` : "Who came to the feeder?";
  $$(".sort button").forEach((b) => b.classList.toggle("on", b.dataset.sort === state.sort));
  // species chips (filter)
  const dots = { ...state.dots, ...Object.fromEntries(visits.map((v) => [v.species, v.dot])) };
  $("#chips").innerHTML = Object.keys(state.counts || {}).length > 1 || state.species
    ? `<button class="chip ${state.species ? "" : "on"}" data-sp="">All birds</button>` +
      Object.entries(state.counts).map(([sp, n]) =>
        `<button class="chip ${sp === state.species ? "on" : ""}" data-sp="${esc(sp)}">${dot(dots[sp])}${esc(sp)}<b>${n}</b></button>`).join("")
    : "";
  const about = state.about[state.species];
  $("#about").hidden = !about;
  $("#about").replaceChildren(...(about ? [`Learn about the ${state.species}: `, ...Object.entries(about).flatMap(([site, url], i) => {
    const a = Object.assign(document.createElement("a"), { href: url, target: "_blank", rel: "noopener noreferrer", textContent: site });
    return i ? [" · ", a] : [a];   // outside sites: full URLs, so no BASE
  })] : []));
  // A second click on the chip that is on turns the filter off again.
  $$("#chips .chip").forEach((c) => c.addEventListener("click", () => {
    state.species = c.dataset.sp === state.species ? "" : c.dataset.sp; setUrl(); render(); }));

  // A visit with two species (say a jay and a squirrel) is under both chips, named by the chip it was found by.
  const list = visits.filter((v) => !state.species || v.species === state.species || (v.also || []).includes(state.species))
    .map((v) => !state.species || v.species === state.species ? v
      : { ...v, species: state.species, dot: dots[state.species] || "", poster: v.posters[state.species] || v.poster,
          also: [v.species, ...v.also.filter((s) => s !== state.species)] });
  state.shown = sortVisits(list, state.sort);
  if (keepPlaying && state.open >= 0) return;          // don't reshuffle under an open clip
  $("#empty").hidden = state.shown.length > 0;
  const isToday = state.day === localToday();
  $("#empty-text").textContent = isToday ? "The feeder is quiet. No birds yet today!" : "No birds came to the feeder this day.";
  $("#see-yesterday").hidden = !isToday;
  $("#grid").innerHTML = state.shown.map((v, i) => `
    <article class="tile" data-i="${i}" tabindex="0" aria-label="${esc(v.species)} at ${esc(fmtTime(v.ts))}">
      ${v.clip ? `<video muted loop playsinline preload="none" ${v.poster ? `poster="${esc(v.poster)}"` : ""} data-src="${esc(v.clip)}"></video>
      <span class="play">▶</span>` : `<img class="still" loading="lazy" alt="" data-src="${esc(v.poster || "")}">`}
      <div class="label"><span>${dot(v.dot)}${esc(v.species)}${(v.also || []).length ? ` <small>+ ${esc(v.also.join(", "))}</small>` : ""}${v.lens ? " <small>lens covered</small>" : ""}</span><span class="time">${esc([fmtTime(v.ts), feederName(v.feeder)].filter(Boolean).join(" · "))}</span></div>
    </article>`).join("");
  $$("#grid .tile").forEach((t) => {
    const vid = $("video", t), still = $("img.still", t);
    if (still?.dataset.src) still.src = still.dataset.src;   // poster: BASE added at load
    t.addEventListener("mouseenter", () => {
      if (!vid) return;   // no clip: the tile is a still picture
      if (!vid.src) vid.src = vid.dataset.src;
      vid.currentTime = 0;
      vid.play().catch(() => {});
    });
    t.addEventListener("mouseleave", () => vid?.pause());
    // Ctrl-click (Cmd on a Mac): the player with the bird's card beside it.
    t.addEventListener("click", (e) => openViewer(+t.dataset.i, e.ctrlKey || e.metaKey));
    t.addEventListener("keydown", (e) => { if (e.key === "Enter") openViewer(+t.dataset.i); });
  });
}

// ---- big player ---------------------------------------------------------------------
const viewer = $("#viewer"), player = $("#v-video"), photo = $("#v-photo");
function openViewer(i, withCard = false) {
  $$("#grid video").forEach((v) => v.pause());
  state.open = i;
  state.card = withCard;
  showClip();
  viewer.hidden = false;
}
function showClip() {
  const v = state.shown[state.open];
  if (!v) return closeViewer();
  // A visit without a clip shows its best frame instead of the player.
  player.hidden = !v.clip;
  photo.hidden = !!v.clip;
  if (v.clip) {
    player.src = v.clip;
    player.poster = v.poster || "";
    player.muted = false;
    player.play().catch(() => { player.muted = true; player.play().catch(() => {}); });
  } else {
    player.pause();
    player.removeAttribute("src");
    if (v.poster) photo.src = v.poster; else photo.removeAttribute("src");
  }
  $("#v-name").innerHTML = `${dot(v.dot)}${esc(v.species)}${(v.also || []).length ? " + " + esc(v.also.join(", ")) : ""}`;
  $("#v-time").textContent = [fmtTime(v.ts), feederName(v.feeder)].filter(Boolean).join(" · ");
  $("#v-count").textContent = `${state.open + 1} / ${state.shown.length}`;
  $("#v-prev").disabled = state.open === 0;
  $("#v-next").disabled = state.open === state.shown.length - 1;
  $("#v-flag").hidden = true;
  $("#v-flag-msg").hidden = true;
  $("#v-flag-btn").disabled = !!state.flagged[v.id];
  showCard();
}

// ---- the bird's card: a trading card with its stats (public visits only) -----------------
const cards = {};   // "feeder|species" -> card data, fetched once per page load
const hourName = (h) => new Date(2000, 0, 1, h).toLocaleTimeString([], { hour: "numeric" });
const fmtDate = (ts) => new Date(ts * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
async function showCard() {
  const box = $("#v-card");
  viewer.classList.toggle("with-card", state.card);
  box.hidden = !state.card;
  $("#v-card-btn").classList.toggle("on", state.card);
  if (!state.card) return;
  const sp = state.shown[state.open].species, key = `${state.feeder}|${sp}`;   // the chosen feeder's numbers, or all
  if (sp === "Mystery bird") { box.innerHTML = '<div class="bc-name">Mystery bird</div><p class="bc-note">Nobody knows yet!</p>'; return; }
  if (!cards[key]) {
    box.innerHTML = '<p class="bc-note">Loading…</p>';
    const r = await fetch(`${BASE}/api/public/species-card?species=${encodeURIComponent(sp)}${state.feeder ? `&feeder=${state.feeder}` : ""}`);
    cards[key] = r.ok ? await r.json() : { species: sp, missing: true };
  }
  if (state.shown[state.open]?.species !== sp || !state.card) return;   // moved on while loading
  const c = cards[key];
  if (c.missing) { box.innerHTML = `<div class="bc-name">${esc(sp)}</div>`; return; }
  const stat = (n, label) => `<div class="bc-stat"><b>${n ?? "–"}</b><span>${esc(label)}</span></div>`;
  const facts = [
    c.first_seen && ["First seen", fmtDate(c.first_seen)],
    c.busiest_hour !== null && ["Favourite time", `around ${hourName(c.busiest_hour)}`],
    c.most_at_once && ["Most at once", c.most_at_once],
    c.rank && ["Rank this year", `#${c.rank} of ${c.ranked}`],
    ["Days seen this year", c.days_this_year],
    c.streak > 1 && ["Visits in a row", `${c.streak} days`],
  ].filter(Boolean);
  box.innerHTML = `
    <div class="bc-top">${c.portrait ? `<img src="${BASE}${esc(c.portrait)}" alt="">` : '<div class="bc-q">?</div>'}</div>
    <div class="bc-name">${esc(c.species)}</div>
    ${c.scientific ? `<div class="bc-sci">${esc(c.scientific)}</div>` : ""}
    ${state.feeder ? `<div class="bc-sci">at ${esc(feederName(state.feeder))}</div>` : ""}
    <div class="bc-stats">${stat(c.today, "today")}${stat(c.week, "this week")}${stat(c.year, "this year")}${stat(c.all_time, "all time")}</div>
    <dl class="bc-facts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    ${(c.facts || []).length ? `<div class="bc-fun"><b>Fun facts</b><ul>${c.facts.map((f) => `<li>${esc(f)}</li>`).join("")}</ul></div>` : ""}
    ${c.note ? `<p class="bc-note">${esc(c.note)}</p>` : ""}
    <div class="bc-links"></div>`;
  $(".bc-links", box).replaceChildren(...Object.entries(c.about || {}).flatMap(([site, url], i) => {
    const a = Object.assign(document.createElement("a"), { href: url, target: "_blank", rel: "noopener noreferrer", textContent: site });
    return i ? [" · ", a] : [a];   // outside sites: full URLs, so no BASE
  }));
}
$("#v-card-btn").addEventListener("click", () => { state.card = !state.card; showCard(); });

// ---- "Wrong bird?": into the grown-ups' Flagged queue --------------------------------
// The same species picker as the grown-ups' review page (species-ac.js): type "chick" or "bcc" for Black-capped
// Chickadee. Anything else typed is still sent as the note.
let flagSpecies = [];
const flagNote = $("#v-flag-note");
Autocomplete.attach(flagNote, { species: () => flagSpecies,
  // empty field: the day's other birds, most seen first (not the one this clip is already called)
  hints: () => Object.entries(state.counts || {}).sort(([, a], [, b]) => b - a).map(([sp]) => sp)
    .filter((sp) => sp !== state.shown[state.open]?.species) });
async function loadFlagSpecies() {
  if (flagSpecies.length) return;
  try { const r = await fetch(`${BASE}/api/public/species`); if (r.ok) flagSpecies = await r.json(); } catch { /* note only */ }
}
$("#v-flag-btn").addEventListener("click", async () => {
  $("#v-flag").hidden = false;
  await loadFlagSpecies();
  flagNote.focus();
});
$("#v-flag-cancel").addEventListener("click", () => { $("#v-flag").hidden = true; flagNote.value = ""; });
$("#v-flag").addEventListener("submit", async (e) => {
  e.preventDefault();
  const v = state.shown[state.open];
  const r = await fetch(`${BASE}/api/public/flag/${encodeURIComponent(v.id)}`, { method: "POST",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify({ note: $("#v-flag-note").value }) });
  $("#v-flag").hidden = true;
  $("#v-flag-note").value = "";
  const msg = $("#v-flag-msg");
  msg.hidden = false;
  msg.textContent = r.ok ? "Thanks! A grown-up will check this bird." : "Sorry, that didn't work.";
  if (r.ok) { state.flagged[v.id] = true; $("#v-flag-btn").disabled = true; }
});
function step(n) {
  const i = state.open + n;
  if (i >= 0 && i < state.shown.length) { state.open = i; showClip(); }
}
function closeViewer() {
  player.pause();
  player.removeAttribute("src");
  player.load();
  viewer.hidden = true;
  state.open = -1;
  render();
}
$("#v-prev").addEventListener("click", () => step(-1));
$("#v-next").addEventListener("click", () => step(1));
$("#v-close").addEventListener("click", closeViewer);
viewer.addEventListener("click", (e) => { if (e.target === viewer) closeViewer(); });
document.addEventListener("keydown", (e) => {
  if (viewer.hidden || e.target.tagName === "INPUT") return;
  if (e.key === "ArrowLeft") step(-1);
  else if (e.key === "ArrowRight") step(1);
  else if (e.key === "Escape") closeViewer();
  else return;
  e.preventDefault();
});
let touchX = null;   // swipe left/right on phones
viewer.addEventListener("touchstart", (e) => { touchX = e.touches[0].clientX; }, { passive: true });
viewer.addEventListener("touchend", (e) => {
  if (touchX === null) return;
  const dx = e.changedTouches[0].clientX - touchX;
  if (Math.abs(dx) > 60) step(dx < 0 ? 1 : -1);
  touchX = null;
});

// ---- controls -----------------------------------------------------------------------
$$(".sort button").forEach((b) => b.addEventListener("click", () => {
  state.sort = b.dataset.sort; store.set("unsub.kidsSort", state.sort); render();
}));
$("#prev-day").addEventListener("click", () => { state.day = shiftDay(state.day, -1); setUrl(); load(); });
$("#see-yesterday").addEventListener("click", () => { state.day = shiftDay(localToday(), -1); setUrl(); load(); });
$("#next-day").addEventListener("click", () => { if (state.day < localToday()) { state.day = shiftDay(state.day, 1); setUrl(); load(); } });

load();
setInterval(() => { if (state.day === localToday()) load(true); }, 60000);   // new visits appear by themselves
