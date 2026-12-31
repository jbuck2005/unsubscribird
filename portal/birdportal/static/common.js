"use strict";
// What the portal's pages share: small helpers, and the window for choosing a bird's picture.
const $ = (id) => document.getElementById(id);
// Everything from the server goes in as text, never as HTML.
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
  if (!r.ok) throw Object.assign(new Error(r.status === 429 ? "Too many at once. Try again later." : "That didn't work. Try again."), { status: r.status });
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
const visits = (n) => `${n} visit${n === 1 ? "" : "s"}`;

// ---- choosing a bird's picture: every kept frame of its visits here, newest first
const picker = {
  bird: null, from: null, done: null,
  async open(bird, done) {
    this.bird = bird; this.done = done; this.from = document.activeElement;
    $("pick-title").textContent = `Choose a picture: ${bird}`;
    $("pick-msg").textContent = "Loading pictures…";
    $("pick-auto").disabled = true;
    $("pick-grid").replaceChildren();
    $("picker").hidden = false;
    $("pick-close").focus();
    try {
      const r = await api("/api/pictures?" + new URLSearchParams({ species: bird }));
      if (this.bird !== bird) return;
      $("pick-msg").textContent = r.frames.length ? "Tap the picture that shows this bird best. Everybody sees it, on the station too." : "No pictures to choose from.";
      $("pick-auto").disabled = r.chosen === null;
      $("pick-grid").replaceChildren(...r.frames.map((f) => {
        const when = `${dayName(f.day)}, ${clock(f.time)}`;
        return el("button", { className: "pick-frame" + (f.frame === r.chosen ? " on" : ""), title: when, ariaPressed: String(f.frame === r.chosen),
          onclick: () => this.choose(f.frame) }, el("img", { src: f.picture, alt: when, loading: "lazy" }));
      }));
    } catch (err) { $("pick-msg").textContent = err.message; }
  },
  async choose(frame) {
    $("pick-msg").textContent = "Saving…";
    try { await api("/api/pictures", { species: this.bird, frame }); } catch (err) { $("pick-msg").textContent = err.message; return; }
    const done = this.done;
    this.close();
    done(frame);
  },
  close() { $("picker").hidden = true; this.bird = null; if (this.from?.isConnected) this.from.focus(); },
};
$("pick-auto").onclick = () => picker.choose(null);
$("pick-close").onclick = () => picker.close();
$("picker").addEventListener("click", (e) => { if (e.target.id === "picker") picker.close(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && picker.bird) { picker.close(); e.stopImmediatePropagation(); } });
