"use strict";
const $ = (id) => document.getElementById(id);
// Everything from the server goes in as text, never as HTML.
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };

let view = { day: null, visits: [], before: null, after: null }, shown = [], species = null, at = -1, tab = "days";

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
  if (!r.ok) throw new Error(r.status === 429 ? "Too many at once. Try again later." : "That didn't work. Try again.");
  return r.json();
}
function problem(err) { $("problem").textContent = err ? err.message : ""; $("problem").hidden = !err; }

const local = (day) => { const [y, m, d] = day.split("-").map(Number); return new Date(y, m - 1, d); };
function dayName(day) {
  const back = Math.round((new Date().setHours(0, 0, 0, 0) - local(day)) / 86400000);
  return back === 0 ? "Today" : back === 1 ? "Yesterday" :
    local(day).toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
}
function clock(time) { const [h, m] = time.split(":"); return new Date(2000, 0, 1, h, m).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }); }
const names = (v) => [v.species, ...v.also].join(" and ");

function tile(photo, title, line, onclick) {
  return el("button", { className: "tile", onclick },
    photo ? el("img", { className: "still", src: photo, alt: "", loading: "lazy" }) : el("div", { className: "none", textContent: "🐦" }),
    el("div", { className: "label" }, title, el("span", { textContent: line })));
}
function draw() {
  $("tab-days").classList.toggle("on", tab === "days"); $("tab-birds").classList.toggle("on", tab === "birds");
  document.querySelector(".day").hidden = tab === "birds" || !view.day;
  if (tab === "birds") return;
  $("day-label").textContent = view.day ? dayName(view.day) : "";
  $("before").disabled = !view.before; $("after").disabled = !view.after;
  const counts = {};
  for (const v of view.visits) for (const s of [v.species, ...v.also]) counts[s] = (counts[s] || 0) + 1;
  if (species && !counts[species]) species = null;
  $("chips").replaceChildren(...Object.entries(counts).sort((a, b) => b[1] - a[1]).map(([s, n]) =>
    el("button", { className: "chip" + (s === species ? " on" : ""), ariaPressed: String(s === species),
      onclick: () => { species = s === species ? null : s; draw(); } }, s, " ", el("b", { textContent: n }))));
  shown = view.visits.filter((v) => !species || v.species === species || v.also.includes(species));
  $("grid").replaceChildren(...shown.map((v, i) =>
    tile(v.photo, names(v), clock(v.time) + (v.feeder ? ` · ${v.feeder}` : ""), () => open(i))));
  $("empty").hidden = view.visits.length > 0;
}
async function load(day) {
  try { view = await api("/api/day" + (day ? `?day=${day}` : "")); problem(); draw(); } catch (err) { problem(err); }
}
async function showBirds() {
  tab = "birds"; draw();
  try {
    const { birds } = await api("/api/birds");
    $("chips").replaceChildren();
    $("empty").hidden = birds.length > 0;
    $("grid").replaceChildren(...birds.map((b) => tile(b.photo, b.species,
      `${b.visits} visit${b.visits === 1 ? "" : "s"} · last ${dayName(b.last)}`,
      () => { tab = "days"; species = b.species; load(b.last); })));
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
  $("v-name").textContent = names(v); $("v-time").textContent = `${dayName(v.day)}, ${clock(v.time)}`;
  $("v-prev").disabled = i === 0; $("v-next").disabled = i === shown.length - 1;
  $("v-form").hidden = $("v-msg").hidden = true;
  $("v-close").focus();
}
function close() {
  $("v-video").pause(); $("v-video").removeAttribute("src"); $("v-video").load();
  $("viewer").hidden = true; at = -1;
  if (from) from.focus();
}
let sending = null;
function ask(kind) {
  sending = kind;
  $("v-ask").textContent = kind === "wrong" ? "What do you think it is? (optional)" : "Remove this visit from the site for good?";
  $("v-note").hidden = kind !== "wrong"; $("v-note").value = "";
  $("v-send").textContent = kind === "wrong" ? "Send" : "Remove";
  $("v-form").hidden = false; $("v-msg").hidden = true;
  (kind === "wrong" ? $("v-note") : $("v-cancel")).focus();
}
$("v-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const v = shown[at], kind = sending;
  try {
    await api(`/api/visits/${v.id}/${kind}`, { note: $("v-note").value });
    $("v-form").hidden = true;
    if (kind === "remove") { close(); load(view.day); return; }
    $("v-msg").textContent = "Thanks! Someone will have a look.";
  } catch (err) { $("v-msg").textContent = err.message; }
  $("v-msg").hidden = false;
});
$("v-wrong").onclick = () => ask("wrong");
$("v-remove").onclick = () => ask("remove");
$("v-cancel").onclick = () => { $("v-form").hidden = true; };
$("v-close").onclick = close;
$("v-prev").onclick = () => open(at - 1);
$("v-next").onclick = () => open(at + 1);
addEventListener("keydown", (e) => {
  if (at < 0 || e.target.tagName === "INPUT") return;
  if (e.key === "Escape") close();
  else if (e.key === "ArrowLeft" && at > 0) open(at - 1);
  else if (e.key === "ArrowRight" && at < shown.length - 1) open(at + 1);
});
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
load(from_book.get("day"));
