# Release log

A narrative history of un-subscribird releases. Each release is the code tagged `v<version>` on `main`, built
into the images `ghcr.io/jbuck2005/unsubscribird:<version>` (and `:latest` for the newest). The short, bullet
form of every change is in [`addon/CHANGELOG.md`](addon/CHANGELOG.md); this file is the readable story behind
each version — what it is for and what changed in your day-to-day use. The bird portal has its own versions and its own
[release log](portal/RELEASES.md).

How versions move:

- Work merges into `edge` and is published as `:edge` (shown on the pages as `v<version>-edge`) as soon as its
  tests pass. This is the newest, least-tried code.
- A release promotes `edge` into `main` with the version bumped. Pushing the tag `v<version>` on `main`
  publishes the `:<version>` and `:latest` images and drafts a GitHub Release for it, which is published by hand.
  At most one release a day. The steps are in the README's "Releasing".

---

## 0.32.0 — 2026-12-27

More than one feeder, and more than one household. The station now tells its feeders apart, two stations can run side
by side, and a station can send its birds to a small private site for somebody else. It also gives you more say over
what shows without a login, and a private label for people.

**When you update**

- **Log in once more.** Old login cookies stop working.
- **Behind an HTTPS proxy,** the proxy has to send `X-Forwarded-Proto`, as the README's example does, or
  `UNSUB_PUBLIC_URL` has to be set. Otherwise the station refuses your changes.
- **Relabel people as Person.** If you filed people as "Other animal", those visits can show without a login.
- **Scripts that read `/api/public/*`** find a visit's random `id` there now, and no `trace_id`.

**New in this release**

- **Every visit names its feeder**, on the home page, Review and Gallery, with a filter for one feeder or all. Totals
  stay combined, with a count per feeder. Names come from the camera bridge, or type your own on Settings. They show
  on the home page without a login; serial numbers never do. A replaced camera counts as a second feeder. With one
  feeder nothing changes.
- **Each feeder is its own device in Home Assistant**, with its last bird, visits today, photo and a Quiet sensor. A
  busy feeder no longer hides an empty one.
- **Two stations side by side.** Choose which feeders a station collects, and give the other one its own site,
  password and species list. The README's "Two stations" has the steps.
- **The bird portal.** A station can send its named visits to a small private site on a rented server, for viewers who
  each have a login. The station only makes outgoing connections. It's off unless you set it up, and it has its own
  releases: see the [portal's guide](https://github.com/jbuck2005/unsubscribird/blob/main/portal/README.md).
- **Person: a label that stays private.** Press **Human (h)** on Review when somebody is at the feeder. The visit
  never shows without a login, never goes to a portal, and loses its clip like an Empty one.
- **Choose what shows without a login:** recognised visits (as before), only visits you have confirmed, or nothing.
- **Quicker reviewing.** More visits load as you scroll, and a filter hides the uncertain ones or shows only those.

**Safer**

- Changes are only accepted from the station's own pages. Logging out, or a new password, now ends sessions on the
  station itself.
- Public pages know a visit by a random id instead of the camera service's own.
- Requests, pictures and CSV files are checked more strictly, and private pages aren't kept by browsers or proxies.
- transformers 5.25.0. Finding birds held steady on real visits. Its security fix is for a part this project never
  runs ([SECURITY.md](https://github.com/jbuck2005/unsubscribird/blob/main/SECURITY.md)).

**New, but not yet proven**

- **A second species in a visit, found by itself.** Every bird in every frame now gets its own name. A second species
  seen in two frames counts without asking, and one seen clearly in a single frame is only suggested. Too few real
  visits with two species have come in to say how often it is right, so check them on Review: **+ species ×** takes a
  wrong one off. It can't be turned off. Visits from before the update keep their result.
- **The new options in the Home Assistant add-on**, for feeders and the portal, are covered by tests only. The
  features themselves have run with Docker.
- **The Quiet sensor per feeder** hasn't met a real quiet spell yet.
- **Relabelling a visit as Person after it went to a portal** should take it off there at the next pass. That has only
  been tested with made-up visits.

---

## 0.31.0 — 2026-12-03

The first release with an outside contribution: clips from a Home Assistant that only answers HTTPS. It also brings
a way to choose a bird's picture in the collection book, exact frame picking on Review, fewer Empty visits to
review, and a home page that shows every visit of the day.

**🎉 Thank you, [@sh4dgun](https://github.com/sh4dgun)!** This release carries the project's first pull request
from outside, [#75](https://github.com/jbuck2005/unsubscribird/pull/75), which landed as
[#76](https://github.com/jbuck2005/unsubscribird/pull/76). They found that a Home Assistant on HTTPS refused every
clip, a gap I had missed, and sent the fix with thorough tests. Thank you for making this a better project.

**New in this release**

- **Clips from a Home Assistant on HTTPS** (by @sh4dgun). The add-on always fetched clips from
  `http://homeassistant:8123`, so on a Home Assistant that only answers HTTPS every clip failed and visits fell
  back to the small snapshot. Two new add-on options: **Home Assistant address for clips** (`ha_url`) and **Home
  Assistant CA certificate** (`ha_ca_cert`, the PEM of your own CA, pasted). In Docker, `UNSUB_HA_CA_CERT` names a
  PEM file. Leave both empty and nothing changes.
- **Collection book: choose a bird's picture.** When the station picks the wrong frame, log in and press 🖼 on the
  bird's sticker, then tap the frame you want. It becomes the bird's picture in the book, on its card and on that
  visit's home page tile. **Automatic** goes back to the station's pick.
- **Review: pick the exact frame.** ◀ and ▶ beside each frame step 1 s back or forward in the clip (Shift+click:
  0.2 s), and **🎞 Pick a frame from the clip** lets you scrub to the frame you want. Made for very short visits.
- **Fewer Empty visits to review.** Visits that every signal calls Empty go to a new **Filed Empty** queue instead
  of To review. A few each morning come back as training negatives. Settings can turn this off.
- **Home shows every visit of the day.** Visits without a clip now show too, with their best frame as a picture,
  and count on the chips, the cards and the collection book.
- **"Wrong bird?" names the bird.** The box on the home page offers the same species autocomplete as Review.
- **Pin the models** (optional): `UNSUB_OWL_REVISION` and `UNSUB_BIOCLIP_REVISION` fix each model to a Hugging
  Face commit.

**Fixed and hardened**

- After logging in you only ever go to a page on this site, and wrong passwords are limited to 10 per address in
  5 minutes. The public "Wrong bird?" button is limited to 30 flags per address an hour.
- Newer libraries: fastapi, uvicorn, pydantic, numpy, python-multipart and transformers.
- A contributor guide, a security policy with private reporting, and issue and pull request templates.

**Not yet proven**

- **HTTPS clips** have only had a short trial on a test system so far.
- **Pasting the CA certificate in the add-on options** is covered by tests only. It hasn't been tried in a real
  Home Assistant add-on yet. If it doesn't work for you, please open an issue.

---

## 0.30.0 — 2026-11-17

A small release of fixes you see on the pages: better training frames on Review, pages that refresh properly on
phones after an update, and colour dots on the kids' page that look the same everywhere.

**New in this release**

- **Review: only bird frames start ticked.** On an unconfirmed visit labelled as a bird, only the frames where the
  detector boxed a bird (the yellow box) start ticked for training. Frames with only a moving region (dashed blue)
  or no box start unticked; click one to add it. If the detector found no bird anywhere in the visit, LM Studio's
  per-frame answers decide as before. Saved labels keep their frames.

**Fixed**

- **Stale pages on phones.** Scripts, styles and icons are now versioned by their content, not the version number,
  so a phone picks up changed files right away instead of using old cached copies.
- **Kids' page colour dots.** Species dots are drawn in CSS in a fixed colour instead of emoji, so a species looks
  the same on its chip, its card and the big player on every platform. Mystery birds get a dashed ring.

---

## 0.29.0 — 2026-11-14

The release that gathers up the autumn's feature work (the trading cards, the Patterns page's eBird export, the
outdoor-temperature tie-in, the clip re-fetch, and the `UNSUB_` settings rename) under one version, and adds the
pre-release **edge channel** so the newest work can be tried before it is released.

**New in this release**

- **Edge channel.** Every change merged to `edge` is published as `ghcr.io/jbuck2005/unsubscribird:edge` a few
  minutes after its tests pass, before it is released. Its pages show the version with `-edge.<commit>` on the end
  (for example `v0.29.0-edge.da495c4`) so a pre-release build and its commit are obvious at a glance. Point
  `UNSUB_IMAGE` at `:edge` in `deploy/.env` to follow it; releases still come only from `main`. See the README's
  "Published images".
- **Delete old models (Model tab).** Every trained model except the active one has a **Delete** button that removes
  it and its file; the active model is protected (switch to another first).
- **Admin pages on a phone.** On a narrow screen the nine page links and the version fold into a **☰** menu that
  names the page you're on, the Review queues become one row of chips that scrolls sideways, and the keyboard
  help is hidden. Each visit shows its frames first, two to a row, then the lead guess, with the other guesses
  behind a **+N** button. Desktop layout is unchanged.
- **Release guard rails.** At most one tagged release a day (a second `v*` tag that day is refused before any
  image is built), and the workflow only drafts the GitHub Release, so publishing stays a manual step.

- **Count only (Review).** A checkbox next to Confirm (key `o`) keeps a visit in the counts, FeederWatch and
  eBird, but out of training: for a bird too hidden or blurry to learn from.
- **Small birds behind the feeder.** "Nothing moved" no longer hides a small bird moving inside or behind the
  feeder; the last week's quiet visits are looked at again on start-up.
- **Deploy health check.** `/healthz?deep=1` runs OWL-ViT and BioCLIP once and answers 503 if either fails, so a
  station that follows `:edge` can roll back a broken image by itself.
- **Newer libraries.** torch 2.15, transformers 5 and open_clip 4, among others. OWL-ViT was adapted to
  transformers 5, and every image build now runs both models once before it can be published.
- **Python 3.15** in the image (was 3.12).

**Carried into the release from the preceding feature work**

- **Bird trading cards.** Ctrl-click (Cmd-click on a Mac) a clip, or press **🃏 Card** in the player, for a
  species' card: its picture, visits today/this week/this year/all time, first seen, favourite time, most at
  once, rank this year, days in a row, two or three fun facts, and links to read more. Every starting species has
  fun facts.
- **Wrong bird? flag.** **⚑ Wrong bird?** in the player, with an optional "What do you think it is?", sends the
  visit to a new **Flagged** queue on the Review page; labelling it there answers the flag.
- **eBird checklists.** The Patterns page builds one checklist a day — every bird the camera saw, with the most
  seen at once — as a file for eBird's *Import data* (eBird Record Format, Extended). Uncounted birds go in as X;
  nothing is sent from here. New eBird settings: location, province/state, country, and protocol.
- **Outdoor temperature.** The home page shows the temperature now, from the sensor named in Settings, and the
  Patterns page charts it (saying "collecting…" until it has an hour of readings).
- **Clips that grew are fetched again.** When the bridge saved a clip before the whole video was uploaded and
  replaced it later, the longer clip is picked up: the last 45 minutes are checked every 5 minutes, and **Fetch
  clips again** on the Status page does the last hours (up to 48) on demand. Unlabelled visits get new frames;
  labelled visits keep theirs.
- **`UNSUB_` settings.** The `.env` settings are now named `UNSUB_...` instead of `WBS_...`. The old names still
  work (through the app and the compose file) and the log says which to rename. Add-on users have nothing to do.
- Smaller touches: the species chip toggles its filter off on a second click; log names and the browser's saved
  choices move to `unsub.` keys on their own.

**Fixed**

- The species-card test no longer fails in the first hour after midnight (it borrowed an hour across the date
  line, which pushed a fixture three days back and broke the day-streak check). This also unblocks the `:edge`
  image build during that hour.

---

## 0.28.0 — 2026-11-12

The kids' **collection book** (a sticker for every bird found this year), the **Patterns** page with a Project
FeederWatch count and a quiet-feeder sensor, **How many?** on Review, **Also seen** for a second species sharing
a clip, and **Retrain every N days**.

## 0.27.0 — 2026-11-11

No waiting on LM Studio when the local model is already sure of the species.

## 0.26.1 — 2026-11-11

Catches still birds that barely move, and shows the running version on the home page.

## 0.26.0 — 2026-11-11

Species autocomplete and a best-guess prefill on the Review page.

## 0.25.3 — 2026-11-09

Clip downloads are retried for 15 minutes, for visits whose video the cloud finishes late.

## 0.25.2 — 2026-11-09

Warns at start-up when the machine has too little memory to run the model well.

## 0.25.1 — 2026-11-09

Gives way to Home Assistant when both share a computer.

## 0.25.0 — 2026-11-09

Add-on configuration drops the options that only repeated the defaults.

---

For releases before 0.25.0, see [`addon/CHANGELOG.md`](addon/CHANGELOG.md).
