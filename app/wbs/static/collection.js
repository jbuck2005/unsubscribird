"use strict";
const BASE = document.documentElement.dataset.base || "";   // set when a proxy serves the app under a path
// The collection book: a sticker for every bird found this year, with its first visit; blanks for the rest.
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const thisYear = new Date().getFullYear();
let year = parseInt(new URLSearchParams(location.search).get("year"), 10) || thisYear;
let feeder = parseInt(new URLSearchParams(location.search).get("feeder"), 10) || 0;   // 0 = every feeder
const ADMIN = document.body.dataset.admin === "1";   // logged in: each sticker gets 🖼 to choose its picture
const fmtDay = (ts) => new Date(ts * 1000).toLocaleDateString(undefined, { month: "long", day: "numeric" });

function setUrl() {
  const p = new URLSearchParams();
  if (year !== thisYear) p.set("year", year);
  if (feeder) p.set("feeder", feeder);
  history.replaceState(null, "", location.pathname + (p.toString() ? "?" + p : ""));
}

// One chip per feeder; the API sends none for a single feeder, and then nothing shows.
function renderFeeders(feeders) {
  $("#feeders").innerHTML = feeders.length ? [{ id: 0, name: "All feeders" }, ...feeders].map((f) =>
    `<button class="chip ${f.id === feeder ? "on" : ""}" data-feeder="${f.id}">${esc(f.name)}</button>`).join("") : "";
  document.querySelectorAll("#feeders .chip").forEach((c) => c.addEventListener("click", () => {
    feeder = +c.dataset.feeder === feeder ? 0 : +c.dataset.feeder; setUrl(); load(); }));
}

async function load() {
  const res = await fetch(`${BASE}/api/public/collection?year=${year}${feeder ? `&feeder=${feeder}` : ""}`);
  if (res.status === 404 && feeder) { feeder = 0; setUrl(); return load(); }   // an old link to a feeder that's gone
  const r = await res.json();
  if (!r.feeders.length) feeder = 0;
  renderFeeders(r.feeders);
  const total = r.found.length + r.to_find.length;
  $("#year-label").textContent = year;
  $("#prev-year").disabled = year <= r.first_year;
  $("#next-year").disabled = year >= thisYear;
  $("#subtitle").textContent = `${r.found.length} of ${total} birds found${year === thisYear ? " so far this year" : ` in ${year}`}`;
  const found = r.found.map((b) => `
    <a class="sticker" href="${BASE}/?species=${encodeURIComponent(b.species)}&day=${new Date(b.first * 1000 - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10)}${feeder ? `&feeder=${feeder}` : ""}">
      ${ADMIN ? `<button class="pick-btn" data-species="${esc(b.species)}" title="Choose this bird's picture" aria-label="Choose ${esc(b.species)}'s picture">🖼</button>` : ""}
      <img loading="lazy" src="${BASE}${esc(b.portrait)}" alt="">
      <div class="name">${esc(b.species)}</div>
      <div class="when">First seen ${esc(fmtDay(b.first))} · ${b.visits} visit${b.visits === 1 ? "" : "s"}</div>
    </a>`).join("");
  const blanks = year === thisYear ? r.to_find.map((n) => `
    <div class="sticker blank"><div class="q" aria-hidden="true">?</div><div class="name">${esc(n)}</div>
      <div class="when">Still to find</div></div>`).join("") : "";
  $("#book").innerHTML = found + blanks || '<p class="empty">No birds yet.</p>';
}

// Choosing a bird's picture (grown-ups only): every kept frame of this year's visits with the bird, newest first.
let picking = null;
async function openPicker(species) {
  picking = species;
  $("#pick-title").textContent = `Choose a picture: ${species}`;
  $("#pick-msg").textContent = "Loading frames…";
  $("#pick-grid").innerHTML = "";
  $("#picker").hidden = false;
  const res = await fetch(`${BASE}/api/species-portrait?species=${encodeURIComponent(species)}&year=${year}`);
  if (!res.ok) { $("#pick-msg").textContent = res.status === 401 ? "Log in again to choose pictures." : "Couldn't load the frames."; return; }
  const r = await res.json();
  $("#pick-msg").textContent = r.frames.length ? "Tap the frame that shows this bird best." : "No frames to choose from.";
  $("#pick-auto").disabled = r.chosen === null;
  $("#pick-grid").innerHTML = r.frames.map((f) => `
    <button class="pick-frame${f.id === r.chosen ? " on" : ""}" data-id="${f.id}" title="${esc(new Date(f.ts * 1000).toLocaleString())}">
      <img loading="lazy" src="${BASE}${esc(f.thumb)}" alt="">
    </button>`).join("");
  $("#pick-grid .on")?.focus();
}
async function choose(frameId) {
  $("#pick-msg").textContent = "Saving…";
  const res = await fetch(`${BASE}/api/species-portrait`, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ species: picking, frame_id: frameId }) });
  if (!res.ok) { $("#pick-msg").textContent = "Couldn't save that picture."; return; }
  closePicker();
  load();
}
function closePicker() { $("#picker").hidden = true; picking = null; }
if (ADMIN) {
  $("#book").addEventListener("click", (e) => {
    const b = e.target.closest(".pick-btn");
    if (!b) return;
    e.preventDefault();   // the button sits on the sticker's link
    openPicker(b.dataset.species);
  });
  $("#pick-grid").addEventListener("click", (e) => {
    const f = e.target.closest(".pick-frame");
    if (f) choose(parseInt(f.dataset.id, 10));
  });
  $("#pick-auto").addEventListener("click", () => choose(null));
  $("#pick-close").addEventListener("click", closePicker);
  $("#picker").addEventListener("click", (e) => { if (e.target.id === "picker") closePicker(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && picking) closePicker(); });
}

$("#prev-year").addEventListener("click", () => { year--; setUrl(); load(); });
$("#next-year").addEventListener("click", () => { year++; setUrl(); load(); });
load();
