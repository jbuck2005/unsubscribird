"use strict";
// The collection book: a sticker for every bird found that year, and blanks for the ones still to find.
const $ = (id) => document.getElementById(id);
// Everything from the server goes in as text, never as HTML.
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const start = new URLSearchParams(location.hash.slice(1));
let pages = [], year = Number(start.get("year")), feeder = start.get("feeder");      // feeder null: all of them

const day = (d) => { const [y, m, n] = d.split("-").map(Number); return new Date(y, m - 1, n).toLocaleDateString([], { month: "long", day: "numeric" }); };

function sticker(b) {
  const inside = [b.picture ? el("img", { src: b.picture, alt: "", loading: "lazy" }) : el("div", { className: "q", textContent: "🐦" }),
    el("div", { className: "name", textContent: b.species }),
    el("div", { className: "when", textContent: `First seen ${day(b.first)} · ${b.visits} visit${b.visits === 1 ? "" : "s"}` })];
  // A link to its first visit here. Older ones may be only in the book.
  return b.day ? el("a", { className: "sticker", href: "/#" + new URLSearchParams({ day: b.day, species: b.species }) }, ...inside)
    : el("div", { className: "sticker" }, ...inside);
}
function blank(name) {
  const q = el("div", { className: "q", textContent: "?" });
  q.setAttribute("aria-hidden", "true");
  return el("div", { className: "sticker blank" }, q, el("div", { className: "name", textContent: name }),
    el("div", { className: "when", textContent: "Still to find" }));
}

function draw() {
  const years = [...new Set(pages.map((p) => p.year))].sort((a, b) => a - b), newest = years.at(-1);
  if (!years.includes(year)) year = newest;
  const names = pages.filter((p) => p.year === year && p.feeder !== null).map((p) => p.feeder);
  if (!names.includes(feeder)) feeder = null;
  const at = years.indexOf(year), page = pages.find((p) => p.year === year && p.feeder === feeder);
  document.querySelector(".day").hidden = !page;
  if (!page) { $("book").replaceChildren(el("p", { className: "empty", textContent: "The collection book isn't here yet. The station sends it." })); return; }
  $("year").textContent = year;
  $("before").disabled = at === 0; $("after").disabled = at === years.length - 1;
  const go = (y, f) => () => {
    year = y; feeder = f;
    const p = new URLSearchParams();
    if (year !== newest) p.set("year", year);
    if (feeder !== null) p.set("feeder", feeder);
    history.replaceState(null, "", location.pathname + (String(p) ? "#" + p : ""));
    draw();
  };
  $("before").onclick = go(years[at - 1], feeder); $("after").onclick = go(years[at + 1], feeder);
  $("feeders").replaceChildren(...(names.length ? [null, ...names] : []).map((f) =>
    el("button", { className: "chip" + (f === feeder ? " on" : ""), ariaPressed: String(f === feeder), onclick: go(year, f),
      textContent: f === null ? "All feeders" : f })));
  $("subtitle").textContent = `${page.found.length} of ${page.found.length + page.to_find.length} birds found` +
    (year === new Date().getFullYear() ? " so far this year" : ` in ${year}`);
  const stickers = [...page.found.map(sticker), ...(year === newest ? page.to_find.map(blank) : [])];
  $("book").replaceChildren(...(stickers.length ? stickers : [el("p", { className: "empty", textContent: "No birds yet." })]));
}

(async () => {
  try {
    const r = await fetch("/api/book");
    if (r.status === 401) { location.href = "/login"; return; }
    if (!r.ok) throw new Error();
    pages = (await r.json()).pages;
    draw();
  } catch { $("problem").textContent = "That didn't work. Try again."; $("problem").hidden = false; }
})();
