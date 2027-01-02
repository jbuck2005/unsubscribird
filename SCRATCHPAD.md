# Scratchpad

My working log for un-subscribird, newest first. This branch is a scratch pad for sharing progress between my
sessions. It is never merged into `main` or `edge`.

---

## 2027-01-02: Pillow 13.1.0 (Dependabot alert 2)

- Pillow 13.1.0 came out today with the fix for CVE-2026-137940. The station never used the affected feature, but the release fixes other image flaws too, so I want it in the next station release.
- Checked: the advisory's example no longer crashes, the test suite passes, and sample pictures come out identical on the old and new versions.
- Status: merged into edge as PR 130. Not proven on real bird visits yet.
- Next: the alert closes when edge reaches main.

## 2027-01-01: unsubscribird: Auto-confirm high-confidence visits

- Visits my model was sure of still waited in To review, because LM Studio named another bird. It gets close-ups wrong a lot.
- BioCLIP's own answer now counts as the second opinion too. If both disagree with the model, the visit still waits for me.
- Spot check results are saved when I label them, so a later model can't change the score.
- Status: merged into edge as PR 129, tested with made-up visits and checked against my saved labels.
- Next: see whether To review stays short, and how the spot checks score.

## 2026-12-31: Removal notes and the portal's firewall

**Changed:** `dev/portal-flag-note`. The firewall refused a removal flag when its note looked like code, and the visit stayed up. It now skips that one field, and the page says when a flag was refused and the visit is still up.
**Checked:** the full test suite, 30 made-up notes through the firewall with blocking on, and the dialog in a browser. Merged into edge as PR 126. Not on a live server yet.
**Next:** update the portal. The station doesn't need it.

## 2026-12-31: Auto-confirm high-confidence visits

- I was confirming a lot of visits the station already had right, so sure ones now skip To review and go to a new Auto-confirmed queue.
- Sure means: model at 95 % or more, LM Studio agrees, the detector boxed an animal, the species has 10 training visits, and no second species, covered lens or flag.
- They count, but they save no label: no training on them, and they aren't "confirmed" for what shows without a login. Two a day come back as a spot check.
- Status: merged into edge as PR 125, tested with made-up visits only.
- Next: watch the first days on edge, and see how many spot checks were right.

## 2026-12-31: Flag portal images for removal

**Changed:** `dev/portal-flag-removal`. Remove on the portal is now "Flag for removal", with an optional note. The visit is hidden at once on the portal and on the station's pages without a login, and it comes first in Review, in a red Removal tab. I decide there: Keep it off or Show it again.
**Checked:** the full test suite, and the whole path in a browser with made-up visits. Merged into edge as PR 124. Not on a real station and portal yet.
**Next:** update the portal, then flag one real visit to try it.

## 2026-12-31: Visits without a yellow box start as Count only

**Changed:** `dev/unboxed-count-only`. In Review, a visit named as a bird, squirrel or chipmunk without a yellow box in any frame now starts with Count only ticked, also for Confirm all. I can untick it. Empty, Person, Other animal and saved labels stay as they were.
**Checked:** 486 tests pass, and I tried the Review page with made-up visits. Merged into edge as PR 123. Not watched on a station yet.
**Next:** watch whether some species get too few new training pictures.

## 2026-12-31: Birds in visits called Empty

**Changed:** `dev/birds-called-empty`. A clip that seems empty is now checked frame by frame. The clearest moment where something is in view is added to the visit, which usually becomes Uncertain and waits in To review. Confirm all skips it, and only that frame starts ticked. A clip that gets longer later is checked again.
**Checked:** 470 tests pass, and the search was tried on copies of real clips, with no false alarms there. Merged into edge as PR 122. Not watched on a station yet.
**Next:** watch for empty visits that turn Uncertain in wind, moving shadows or snow; the 0.35% limit may need to change.

## 2026-12-29: Clip names with a covered lens

**Changed:** `dev/lens-clip-name`. An Uncertain visit with a covered lens still had LM Studio's guess in its clip name. It is "unidentified" now, until I name the bird myself. Saved visits change too, since the name is made when the page asks for it.
**Checked:** 451 tests pass. Not on a station yet.
**Next:** Merged into edge (#121). Then look at the covered visits in Review.

## 2026-12-29: Wrong bird note wording

**Changed:** `dev/wrong-bird-wording`. The thank-you note and the button's tooltip on the home page say "somebody" instead of "a grown-up". The portal already said "someone".
**Checked:** 450 tests pass.
**Next:** Merged into edge (#120), after the lens-covered one.

## 2026-12-29: Snow or ice on the lens

**Changed:** `dev/lens-covered`. When much of a camera's usual view has lost its detail, a bird is shown with its picture and "lens covered" instead of a species, and Review starts with Count only. No setup and no training: each camera is compared with its own usual view.
**Checked:** 450 tests pass. On saved clips it found every covered lens and flagged no clear one, buried feeders included. The limits come from those same few examples. Not on a station yet.
**Next:** Merged into edge (#119). Then watch what it marks at the next snowfall.

## 2026-12-28: Short bird visits called Empty

**Changed:** `dev/short-visit-not-empty`. Three empty frames outvote a bird that was there for one, and when LM Studio named another bird in that frame the visit became Empty. If the detector boxed an animal and the model is sure of it, the visit is now Uncertain with that animal as the guess.
**Checked:** 442 tests pass, with made-up visits. Not on a station yet.
**Next:** Merged into edge (#118). Then watch the new station's short visits in To review.

## 2026-12-28: Empty frames named after a bird

**Changed:** `dev/empty-frame-labels`. A new station's model hadn't learned Empty yet, so it named empty frames after a bird, which added a second species and could outvote the real one. Such a model now only counts for frames with a box, and LM Studio's "no bird" blocks a name in an unboxed frame. Also fixed on Review: notes that looked struck through, and buttons on top of them.
**Checked:** 440 tests pass, and Review in Chromium with made-up visits. Not on a station yet.
**Next:** Merged into edge (#117). Then retrain the new station's model so it learns Empty, and watch a few real visits.

## 2026-12-28: Visits that reach the cloud late

**Changed:** `dev/late-visits`. The station reads the bridge's new `late` list, and a late visit waits half an hour for its clip from when it arrived instead of from when it happened.
**Checked:** 435 tests pass, with made-up visits. Not on the station yet.
**Next:** PR into edge together with the bridge's 0.5.1-dev.2, then watch for a real late visit.

---

## 2026-12-27: Five small hardening changes

**Changed:** `dev/audit-lows`. On the station, Human (h) on Review saves at once, Log out is a button, and a portrait fetched with a login is kept by the browser only. On the portal, the station's right key always gets in, the sign-in check uses the routed path, and starlette is pinned.
**Checked:** 434 tests pass. Log out and Human (h) work in Chromium on a local station with made-up visits. Not on the station or the portal yet.
**Next:** Merged into edge (#113). Then try Log out and Human (h) on the station, and update the portal.

---

## 2026-12-27: Pages only get a rough place

**Changed:** `dev/station-rough-place`. The pages had my latitude and longitude as typed in Settings, for light and dark by sunrise and sunset. They now get them to the nearest 2 degrees. The theme still follows the sun, a few minutes off at most here.
**Checked:** 430 tests pass. The theme script works in Chromium with the new attribute. Not on the station yet.
**Next:** Merged into edge (#112). Then look at the theme button's times on the station. Add the changelog line when the next version is staged.

---

## 2026-12-27: Portal sign-in limits and the collection book

**Changed:** `dev/portal-signin-book`. A device I signed in on before keeps its own count of wrong passwords, so wrong tries by others with my username don't keep me out there. A visit the station takes back loses its picture in the collection book at once.
**Checked:** 430 tests pass, two of them new. Not tried in a real browser on the server yet.
**Next:** Merged into edge (#111). Then update the portal on the server and sign in once on each device, before tagging portal-v0.1.0.

---

## 2026-12-27: Dependency updates (PRs 108 and 109)
- Checked both Dependabot PRs. 108 (portal: fastapi, uvicorn, python-multipart) is sound.
- 109 (station) went into edge as it was, so the Dockerfile fix followed in #110: the torch version was written in two places, so the image would have ended up with the GPU build. The Dockerfile now reads it from requirements-ml.txt.
- Old and new versions give matching detections and embeddings with the same test weights, and an older trained model still loads with the same answers.
- Status: merged into edge (#108, #109, #110), not part of 0.32.0. The image has the CPU build of torch 2.16.0. Next: watch real visits on edge, since the updates aren't proven on those yet. Later: move training off scikit-learn's deprecated `C` setting before 1.14.

## 2026-12-27: Stricter email check on portal invitations

**Changed:** `dev/portal-email-check`. The invitation form refuses addresses with two dots in a row or a dot at the end of the domain. Nothing else changes.
**Checked:** 428 tests pass.
**Next:** Merged into edge (#107). Then the 0.32.0 merge into main can go on.

---

## 2026-12-27: Staged 0.32.0 and the portal's 0.1.0

**Changed:** `dev/release-0.32.0`. Version bump, changelog and release notes for the station, and finished notes for the first portal release. No change in behaviour.
**Checked:** 427 tests pass. Both stations run the current edge build without errors in the log, and finding birds held steady after the transformers update. The notes list what isn't proven yet, above all finding a second species by itself: too few real visits with two species so far.
**Next:** Merged into edge (#105). Then edge into main, then tag `v0.32.0`. Tag `portal-v0.1.0` after that. Label some visits with two species to see how often the station is right.

---

## 2026-12-27: Checked every login page with password managers

**Changed:** `dev/password-manager-fields`. When I change my password on the portal, password managers now know which login to update: the username was in a hidden-type field, which they pass over. The People page's password prompt has the username too, and "Password now" is "Current password". The station's login was fine as it is.
**Checked:** 427 tests pass. Firefox's own password manager offers to update the right login, where it offered a nameless new one before. Bitwarden's published rules accept every page in Firefox and Chromium. Not proven yet: the Bitwarden extension itself on these pages, and Chrome's own password manager.
**Next:** Merged into edge (#104). Update the portal, then change a password once with Bitwarden.

---

## 2026-12-27: Let Bitwarden offer the portal's sign-in code

**Changed:** `dev/portal-code-autofill`. Firefox hides `autocomplete="one-time-code"` from extensions, so Bitwarden saw the portal's code field as plain text. The code fields now have the id `totp`, which Bitwarden knows.
**Checked:** all tests pass, and Bitwarden's own rule for code fields accepts the new page in Firefox and not the old one. Not proven yet: the extension itself on the live portal.
**Next:** Merged into edge (#103). Update the portal, then sign in once with Bitwarden.

---

## 2026-12-27: Portal catches up with the station's pages
- A bird's picture can now be chosen on the portal, in the book or on the bird's card. The station takes it over and crops it.
- Added what else was missing: the birds' cards, sort buttons, feeder filter, colour dots, "Learn about" links, visit count, temperature, light/dark button, name suggestions for "Wrong bird?", and the station's own name.
- The station sends small copies of the other kept frames for visits on the portal. They are deleted with their visit.
- 425 tests pass, and the real containers passed the Portal workflow with the firewall blocking. Not tried yet with real visits, in Firefox or on an iPhone.
- Merged into edge (#102). Next: update the station that feeds the portal and the portal on the server.

## 2026-12-26: Human button on Review

**Changed:** `dev/review-human-button`. The Unknown bird button on a Review card is now Human (h). It sets the private Person label. Unknown bird is still in the species box, and old labels stay as they are. Bird-boxed frames no longer start ticked for a Person visit.
**Checked:** 418 tests pass, and I tried it in a browser with made-up visits. Not tried on a real visit with a person in it yet.
**Next:** merged into edge (#101). Try it on a real visit with a person in it.

## 2026-12-26: Collection book on the portal
- The portal now has the same collection book as the station: stickers for the birds found, blanks for the ones still to find, earlier years and a filter per feeder.
- The station makes the book and sends it when it changes, so it also counts birds from before the portal existed. Pictures are still chosen on the station.
- Removing a visit on the portal takes its picture out of the book at once.
- 416 tests pass, and the real containers passed the Portal workflow with the firewall blocking. Not tried yet with real visits or on an iPhone.
- Merged into edge (#100). Next: update the portal on the server.

## 2026-12-26: Portal gets its own version
- The bird portal now has its own version number, changelog, release notes and releases, starting at 0.1.0. The code stays in this repo.
- A `portal-v*` tag publishes only the portal, and a `v*` tag only the station. One release a day is counted for each.
- Fixed a wrong error name in the portal guide's table of problems.
- All tests pass. The new release workflow hasn't run yet, since it needs a tag.
- Merged into edge (#99). Next: tag `portal-v0.1.0` from main when I want the first portal release.

## 2026-12-26: Portal images and setup guide
- The bird portal now gets ready-made images on GitHub, like the station does. A server no longer needs a checkout or a build.
- Rewrote the portal guide as nine steps, with a table for the problems I ran into on the first real setup.
- Added a backup and restore for the logins and the station's key. The birds come from the station again.
- 402 tests pass, and I tried switching a built portal to the new images and back. Publishing and a real download are still to be proven.
- Merged into edge (#98). Next: make the two new packages public on GitHub, then switch my own server over.

## 2026-12-26: Portal admin and invitation links
- Dropped emailing from the server, so no mail password is needed. I make an admin on the server, and the admin invites people from a People page.
- The portal writes the invitation and opens it in my own email app. The link fills in a temporary login, which the viewer swaps for their own.
- Tightened the login limits, added a change-password form, and shortened how long an unused sign-in lasts.
- 378 tests pass, and the real containers passed the Portal workflow. Not tried yet with a real authenticator app or on an iPhone.
- Merged into edge (#97). Next: update the portal on the server, make the first admin and send the first invitation.

## 2026-12-26: Person label and request hardening
- Added a built-in Person label. A visit with a person in it never shows without a login, never goes to the portal, and loses its clip like an Empty one.
- Public pages now use a random id per visit. Old clip links redirect.
- Added a request size limit, a stricter own-site check, a real log out, no-cache headers on private answers, bounded page sizes, a short cache for the public counts, a picture check on snapshots and safe CSV cells.
- 380 tests pass. Checked the real server and both pages in a browser with made-up visits. Not tried yet on my station, the add-on or behind my proxy.
- Merged into edge (#96). Next: log in again, relabel any people I filed as Other animal, and check the portal drops them.

## 2026-12-26: Portal invites by email and two-step login
- Invites are now a temporary username and password sent by email. The viewer has to swap both for their own at the first sign-in.
- A separate short-lived container sends the email, so the portal itself still has no internet access.
- Added optional two-step login (TOTP) with recovery codes.
- 369 tests pass, and the real containers passed the extended workflow with the firewall blocking. Not tried yet with a real mail provider or authenticator app.
- Next: merged into edge (#95). Update the portal on the server, set up the mailbox and send myself the first invite.

## 2026-12-26: Set up the portal on a rented server
- Wrote the setup process for the portal's two containers behind an existing web server. Not run on a server yet.
- Found that the update command in `portal/README.md` failed, because `docker compose up` needs a value after `--pull`. Fixed in edge (#94).
- Next: look at the server read-only to see which web server is in front, then pick the subdomain and start the portal.

## 2026-12-26: A private viewing portal for a rented server

- What: `portal/` is a small site with a login per person behind a web application firewall. It fits next to other sites on a server, on its own subdomain. A station sends its named visits there when `UNSUB_PORTAL_URL` and `UNSUB_PORTAL_KEY` are set. Clips go without sound by default.
- Status: merged into edge (#93). 359 tests pass, and the whole path ran with made-up visits through nginx and the firewall. Off unless set up. Not proven on a real server or with real visits.
- Next: set up the subdomain, then a few days with the firewall only logging before it blocks.

## 2026-12-25: Every bird in every frame

- What: a visit only got one species because its frames were averaged. Now each animal in each kept frame is named on its own. A second species seen in two frames counts; one clear in a single frame is only suggested. Review comes with the frame tags or Also seen filled in, and one press takes a wrong one off.
- Status: merged into edge (#92). 337 tests pass. I set the rules on labelled visits. Not proven in normal running yet, and two species in the same frame is the least proven part. Old visits keep their result.
- Next: watch how often the suggestions are right.

## 2026-12-25: Two stations side by side, each with its own feeders

- What: `UNSUB_FEEDERS` picks which feeders a station collects. The MQTT client id and login cookie follow `UNSUB_HA_ID`, so two stations no longer disconnect each other or log each other out. The README has a "Two stations" section.
- Status: merged into edge (#91). 322 tests pass, and two stations ran side by side on one test broker with made-up visits. Empty setting = no change. Not proven with real cameras.
- Next: try a second station with a real feeder.

## 2026-12-25: Review loads more on scroll, and can hide uncertain visits

- What: the next 50 visits load by themselves near the end of the Review page, with none skipped or repeated when I label some in between. To review has a filter: All visits, Hide uncertain, Only uncertain. Confirm all only saves what the filter shows, and leaves out auto-loaded visits until they have been on screen.
- Status: merged into edge (#90). 318 tests pass, and it works in a browser with made-up visits. Not proven with real visits yet.
- Next: try it on my station. When every-bird recognition is in, visits with a likely second species should count as uncertain too (`visit_uncertain` in main.py).

## 2026-12-24: Check and count each feeder separately

**Changed:** `dev/feeders-separate`, on top of #87. The Feeder quiet check looks at each feeder on its own, so a busy one can't hide an empty one. In Home Assistant each feeder is its own device (last bird, last visit, species and visits today, photo, Quiet). The station's sensors keep their ids and still cover everything. Patterns and the collection book get a feeder filter, bird cards follow the home page's filter, and Status counts per feeder. eBird, FeederWatch and the trained model stay combined.
**Checked:** 313 tests pass, and I tried it in a browser with made-up visits. With one feeder nothing changes. Not proven yet: the devices in a real Home Assistant, and the alert with two real feeders.
**Next:** PR #88 into edge, squash-merge when green. Then check that both devices appear in Home Assistant, and copy the new `deploy/ha/unsubscribird.yaml` over the installed one so the alert names the feeder. A new feeder needs up to two weeks of visits before it can be called quiet.

---

## 2026-12-23: Show which feeder each visit came from

**Changed:** `dev/feeder-names`. With two or more cameras, each visit names its feeder on the home page, Review and Gallery, with a filter for one or all. Totals stay combined, with a count per feeder. Names come from the bridge by serial number, or I type my own on Settings; both apply to old visits. Serial numbers stay off the pages and the API. Home Assistant gets a `feeder` attribute on visits and `by_feeder` on Species today. With one feeder nothing changes.
**Checked:** 305 tests pass, and I tried it in a browser with made-up visits on a database from the current edge. Not proven yet: real visits from two feeders, and the Home Assistant attributes.
**Next:** PR into edge, squash-merge when green, then look at the day's visits from both feeders. Say in the 0.32.0 notes that names show on the home page and that a replaced camera counts as a second feeder. The Feeder quiet check still looks at all feeders together, so one empty feeder can hide behind a busy one.

---

## 2026-12-22: transformers bump and CVE note merged

**Status:** #84 (transformers 5.25.0) and #85 (README and SECURITY note) are squash-merged into edge. #83 is closed.
**Next:** watch detection on real visits. The alert closes when edge reaches main with the next release.

---

## 2026-12-22: README and SECURITY note on CVE-2026-145808

**Changed:** `dev/cve-2026-145808-note` adds a note to both files that a review found the project isn't affected.
I checked the app, Dockerfile, compose file and add-on: nothing starts `transformers serve`.
**Next:** PR into edge, squash-merge when green.

---

## 2026-12-22: transformers security alert (CVE-2026-145808)

**Changed:** `dev/transformers-5.25` bumps transformers 5.24.1 to 5.25.0. The flaw is in the `transformers serve`
command, which the station never runs, so I wasn't exposed.
**Checked:** 283 tests pass. OWL-ViT's code is the same in both versions, and with the same random weights and image
both give identical boxes and scores. CI on Dependabot's #83 ran the real models with 5.25.0 on a blank frame, on
amd64 and arm64. Not proven yet: real bird visits on my station.
**Next:** PR into edge, squash-merge when green, close #83 (it targets main). The alert closes once the change
reaches main with the next release. The open Pillow alert (CVE-2026-137940) has no fixed version yet, and the app
doesn't use ImageMath.

---

## 2026-12-04: HTTPS clips (#76) proven on a test system

About a day of fetching clips over HTTPS with a private CA: every visit got a full clip, with no failures, and it held across an edge image update. Still tests-only: pasting the CA into the add-on options box.

---

> ## 🎉 2026-12-03: My first outside contribution! 🎉
>
> **Today un-subscribird got its first pull request from someone outside the project: #75 by @sh4dgun.**
>
> They run both the bridge and un-subscribird, hit a real problem I had missed, and sent a clean fix with
> thorough tests, including a real local HTTPS server with its own throwaway CA. Clips could only ever be
> downloaded from `http://homeassistant:8123`, so a Home Assistant that only answers HTTPS refused every clip
> and visits fell back to the small snapshot. That was an oversight on my part, and they found it and fixed it.
>
> Thank you, @sh4dgun. This one means a lot to me. 🐦

## 2026-12-03: HTTPS clip downloads from Home Assistant (#75, landed as #76)

**Changed:** #76 is squash-merged into edge. It's #75 with one fix on top, and @sh4dgun is credited in the
changelog and the commit. I closed #75 with thanks. What it adds:
- Add-on option `ha_url`: where clips are downloaded from. Empty means today's `http://homeassistant:8123`.
- Add-on option `ha_ca_cert`: a pasted home-CA certificate, rebuilt from a one-line paste, written to
  `/data/ha_ca.pem` and used only to verify clip downloads. Anything that isn't a certificate is dropped and
  never logged.
- Docker: `UNSUB_HA_CA_CERT` names a PEM file, and the compose file now also passes `UNSUB_HA_API_URL`.
- Both empty means no change.

My fix: #75 set the CA on the session (`Session.verify`), and `requests` lets `REQUESTS_CA_BUNDLE` /
`CURL_CA_BUNDLE` override that, so with either set the pasted CA was ignored. Clip downloads now pass `verify=` on
each request, and the real-HTTPS test runs with both variables set.

**Status:** 283 tests pass and ruff is clean. A separate security review found nothing blocking. For a real test I use a small HTTPS proxy with its
own CA. Not proven in normal use yet.

**Next:** Watch real visits get full clips. Not proven until it has run for a day.

---

## 2026-11-28: Choose a bird's picture in the collection book (#73)

**Changed:** My Purple Finch sticker showed a chickadee, because the chickadee landed first in the only Purple
Finch clip and scored best. #73 adds a 🖼 button on each sticker (only when I'm logged in). It lists every kept
frame of that year's visits with the bird, and the one I tap becomes the bird's picture in the book, on its card
and on that visit's home page tile. Automatic goes back to the station's pick. Stored per species in the DB.

**Status:** Tests pass and the picker works in a browser with made-up frames. Not tried on my edge station yet.

**Next:** Once edge deploys, open the collection book logged in, fix the Purple Finch picture, and check the card
and the home page tile follow.

---

## 2026-11-28: Bird name autocomplete on the kids' Wrong bird? (#72)

**Changed:** The Wrong bird? box on the home page was a plain text field. #72 gives it the same species picker as
Review ("bcc" finds Black-capped Chickadee; empty box offers the day's other birds). The picker now lives in a
shared species-ac.js used by both pages, fed on the home page by a new public /api/public/species (names and
seasons only, no counts or labels). On Review, a flagged visit's note is offered first in the species box.
**Status:** Tests pass; checked in a headless browser with made-up data. Not yet tried on my edge system.
**Next:** Once it's on edge, flag a clip from a phone and a PC, and check the pick shows up first on Review.

---

## 2026-11-26: Pick the exact frame on Review (#71)

**Changed:** A Purple Finch was only in its clip for a moment around 3 s and I had no way to grab that frame; ↻
only picks the sharpest unused moment. #71 adds ◀ and ▶ on each frame (1 s back or forward, Shift+click 0.2 s)
and a clip player in the card (🎞 Pick a frame from the clip) with ±1 s and ±0.1 s steps. Select this frame adds
the frame on screen, ticked; Confirm or Update saves it. Also fixed a triage test that failed just after midnight.

**Status:** Squash-merged into `edge` (CI green), so my station picks it up on its next update. Only tried with
generated clips in a headless browser at first. 2026-11-26: I used it on my station to fix the Purple Finch visit's
frames and it worked. One real visit so far, so keep an eye on it in normal use.

**Next:** On my station, open the Purple Finch visit, step to the finch and select it, on a phone too.
Check the saved frame matches what the player showed.

---

## 2026-11-25: Fewer Empty visits to review (#70)

**Changed:** Too many Empty clips were reaching To review and they added little to training. #70 files the visits
that every signal calls Empty (nothing moved or LM Studio saw nothing, no detector box, the trained model agrees at
90 %+, not flagged) into a new Filed Empty tab. They still count as Empty but don't train unless I confirm them.
Each morning 2 of the previous day's come back to To review as negatives, from the times of day with the fewest
confirmed Empty visits. Doubtful empties always stay in To review. Back to review returns one; Settings can turn
it off or change the daily number. Filed clips follow the 14-day Empty clip retention.

**Status:** Squash-merged into `edge` (CI green), so my station picks it up on its next update. Not proven on my station yet.

**Next:** After it deploys, look over the Filed Empty tab for a few days for anything that isn't empty, and see
how much To review shrinks. Tune the thresholds in `triage.py` if needed.

---

## 2026-11-24: Review fixes merged (#67)

**Changed:** #67 had a changelog conflict after #68. I merged `edge` into it, which also folded #68's duplicate
`## Unreleased` heading into one. Then I squash-merged #67 into `edge` once CI was green. No other PRs are open in
either repo.

**Next:** after the station updates, read the model revisions from its log and set `UNSUB_OWL_REVISION` and
`UNSUB_BIOCLIP_REVISION` in the stack `.env`.

---

## 2026-11-24: Orange Pi 6 plan moved out of un-subscribird

**Did:** the plan (#66) went into the wrong repo. Reverted it on edge (#69). It belongs in
`unsubscribird-forge`.

**Update:** settled: the plan lives in `unsubscribird-forge` (PR #1 there). It's NPU model work, but not part
of my `orangepi6` board project (#26 there is closed). Nothing NPU or CPU related belongs in un-subscribird.

---

## 2026-11-22: Home page missed most of today's visits (PR #68 into edge)

**Changed:** Home counted far fewer visits than the gallery had confirmed. The cause: the public
visit filter required a clip, and the bridge hadn't fetched clips for most of them. Visits without a clip now show
on home with their best frame as a still (tile and big viewer), and count on the chips, the bird's card and the
collection book. Clip links still need a real clip.

**Status:** PR #68 open, merging once CI is green.

**Next:** after the edge deploy, check that the home count matches the gallery for the day.

---

## 2026-11-18: Orange Pi 6 plan, scope narrowed

**Changed:** un-subscribird will only support running on an NPU, not build models for one. I pick CPU (default,
today's code) or NPU in settings. NPU mode loads a prebuilt "model pack" (ONNX + manifest with checksums) from
`models/` and falls back to CPU if anything is wrong. Export, NPU conversion, detector training and evaluation
move to a separate related project (`unsubscribird-forge`). Plan doc rewritten on PR #66.

**Status:** planning only. PR #66 merged into edge on 2026-11-24.

**Decided:** the spin-off is `unsubscribird-forge`. Proposed: publish packs built only from public models once
the NPU SDK licence is clear, and support self-training, with packs trained on my own frames kept local.

**Next:** phases 1 (backend interface) and 2 (pack loader) can start without the board.

---

## 2026-11-18: Review fixes (PR #67 into edge)

**Changed:** after login I only go to a path on this site (`/\host` was an open redirect). Wrong passwords are
limited to 10 per address in 5 minutes, and "Wrong bird?" flags to 30 an hour. `UNSUB_OWL_REVISION` and
`UNSUB_BIOCLIP_REVISION` can pin the models (empty = as before; the log shows the revision in use).
`wbs.backfill` takes the clip folder. CI skips the ML packages. 260 tests pass.

**Status:** #67 open, waiting on CI and my merge.

**Next:** merge #67. Then read the revisions from the station log and set the two pins in the stack `.env`.

---

## 2026-11-18: Plan for Orange Pi 6 and its NPU

**Did:** researched the Orange Pi 6 / 6 Plus (CIX P1 SoC, Arm China Zhouyi NPU, about 30 TOPS) and its NPU
toolchain, and wrote `docs/plans/orange-pi-6-npu.md` on `dev/orange-pi-npu` (docs PR #66 into `edge`).
Key points: our arm64 image should already run on the board on CPU. The NPU takes ONNX, compiled with an x86
tool (`cixbuild`) or run through ONNX Runtime's Zhouyi provider. CLIP ViT-B/32 is known to run at about 17 ms
on it; nobody has shown OWL-ViT or BioCLIP 2 yet. The vendor stack is young and its licence is unclear.
Plan: a pluggable inference backend (torch / onnx / cix), export and pin our own ONNX models (this also fixes
the transformers-upgrade fragility on the current host), then an NPU backend with its own embedder name and
a retrained classifier, and a detector bake-off (OWL-ViT ONNX vs YOLO-World vs our own small detector).

**Status:** planning only, no code. PR #66 open for my review.

**Decided (same day):** Orange Pi 6 (not Plus), 16 GB, beside the current host, planning only. Compose only,
add-on maybe later. Exported models go in a `models/` folder (manifests committed, big weights and anything
trained on my own frames kept out of git). Doc updated on the PR.

**Also decided:** up to 1 to 2 % accuracy loss on the NPU is fine; we train our own small detector; conversion runs on an x86 machine in WSL2 or a Linux container.

**Next:** nothing open for planning. Phases 1 and 2 can start without the board; phase 0 when it arrives.

---

## 2026-11-18: Health review of both repos

**Checked:** branches, edge vs main, open PRs and issues, CI runs, the code (auth, public endpoints, XSS, MQTT
input), and the OWL-ViT / BioCLIP backlog item. Tests pass (246). CI is green. `edge` is one commit ahead of
`main` (#65, release notes from RELEASES.md). No open PRs or issues.

**Found (nothing urgent here):**
- Login `next` accepts `/\host`, which browsers treat as `//host`: an open redirect after login.
- No limit on login attempts, and the public "Wrong bird?" flag has no rate limit either.
- The HF models (OWL-ViT, BioCLIP 2) aren't pinned to a revision. The smoke test runs a blank frame, so it
  proves the calls work but not that detection still finds a bird. `edge.yml` doesn't run the smoke test.
- `tests.yml` says the ML packages are skipped, but it installs all of `requirements.txt` (torch included).
- `backfill.py` assumes the bridge's clip folder is `vicohome`.
- A stray `claude/project-thread-7ted09` branch is on the remote again. I need to delete it by hand.

**Status:** report only, no code changed. Waiting on me to pick what to fix.

**Next:** fix PRs into `edge` for whatever I pick.

---

## 2026-11-17: Releasing v0.30.0 (all of edge)

**Changed:** #60 (assets versioned by content), #61 (kids' page colour dots) and #62 (only yellow-box frames start
ticked for training) were already on `edge`. #63 set the version to 0.30.0 and wrote the changelog and RELEASES.md
entries; #60 and #61 had no changelog lines, so I added them. #64 merged `edge` into `main`, and I fast-forwarded
`edge` to the same commit, so both are at `773770d`.

**Status:** waiting on me to push the tag (the cloud session gets a 403 on tag pushes):

    git fetch origin && git tag -a v0.30.0 -m v0.30.0 773770d && git push origin v0.30.0

`release.yml` builds `:0.30.0` and `:latest` and **drafts** the GitHub Release from the changelog. I review and
publish it by hand. Nothing else was released today, so the one-a-day check passes.

**Next**
- Push the tag, review the draft, publish.
- Delete `dev/release-0.30.0` if auto-delete didn't.

---

## 2026-11-17: Docker host stopped seeing new edge commits

**What I saw.** A page looked stale, so I checked whether the Docker host really runs edge HEAD.

**What I found.** It does: 0.29.0 at 88841e4, and nothing newer has merged to `edge` (PRs #60 to #62 are still open).
But the 5-minute updater's `git fetch` had been failing with "Host key verification failed". GitHub's host keys had dropped
out of the host's `known_hosts` when that file was rewritten, so the next
merge would never have deployed. The attribution check and health-check rollback were not involved.

**What changed.** On the host only, not in this repo: I re-added GitHub's host keys (fingerprints checked against the
ones GitHub publishes) and pinned them in a separate known-hosts file that the SSH config uses for github.com, so a
future rewrite of `known_hosts` can't break updates again.

**Stale UI on the phone.** That part is browser caching of `app.js`, which PR #60 (content-hashed static assets) fixes.

**Status.** Fetch works again; the next updater run went through cleanly. PRs #60 to #62 then deployed by themselves. 


**Next.** Merge #60 so pages stop serving stale scripts after a deploy.

---

## 2026-11-17: Only bird-detected frames start ticked for training (PR #62)

**What I wanted.** On Review, only frames where the detector found a bird (the yellow box) should be ticked for
training. Before, LM Studio's per-frame "bird present" decided, so frames with just a moving region or nothing in
them were often ticked too.

**What changed.** `defaultFrames` in `app.js` now ticks only frames with an OWL-ViT box labelled bird, for any bird
species. If no frame in the visit has a bird box (detector off, not scanned yet, or a miss), LM Studio decides as
before, so Confirm all never skips a visit for having no frames. Squirrel, Chipmunk, Other animal and Empty keep the
old rule. Saved labels and Count only are unchanged. New `tests/test_bird_frames.py` runs the real function in node.
`pytest -q`: 240 passed.

**Status.** PR #62 merged into `edge`; it goes out with the next `:edge` build.

**Next.** Once it's on edge, check a few fresh visits on Review: the yellow-boxed frames should be the only ones
ticked.

---

## 2026-11-17: Coloured species bubbles didn't match on my phone (PR #61)

**What I saw.** On the kids' page on a phone, the Downy Woodpecker had a purple circle on its filter chip
but a purple square on its card. The markers were emoji, and emoji look different on every platform and font.

**What I changed** (PR #61 into `edge`, `dev/species-dots`): `kids.js` now turns each species emoji from the API
into a round CSS dot in a fixed colour, on the chips, the cards and the big player. Mystery birds get a dashed ring.
The API and Home Assistant still get the emoji. New test checks every emoji has a dot colour. `pytest -q`: 237 passed.

**Status.** Open, waiting for review. Best merged with #60, or my phone may keep the cached `kids.js`.

**Next.** Colours are still assigned in order of each day's first sighting, so a species can change colour from day
to day. If I want one colour per species forever, that's a follow-up.

---

## 2026-11-16: Review on my phone had no Count only box (PR #60)

**What I saw.** On the Review page (Waiting tab) on my phone, each visit offered Confirm, Empty, Squirrel, Unknown
bird and Exclude next to How many, but no Count only checkbox.

**Cause.** Count only (#55) is in 0.29.0 and the code renders the box right after How many, so it isn't missing.
Pages load `app.js?v=<version>`, and my station builds `edge` itself without `UNSUB_BUILD`, so every build since
0.29.0 was staged showed plain `0.29.0`. The script URL never changed, and my phone kept its cached `app.js` from
before #55. (Most likely cause; I couldn't reach the station from the cloud session to confirm.)

**What I changed** (PR #60 into `edge`, `dev/static-cache-busting`): the `?v=` on scripts, styles and icons is now
a short hash of the files in `static/`, worked out at start-up, so any change to them gives new URLs. The version
in the footer is unchanged. `pytest -q`: 237 passed.

**Now.** Reload the Review page without the cache (or clear the site's data on the phone) and the box should be
there, beside How many.

**Status.** I merged #60 into `edge` on 2026-11-17. After the next deploy, the asset URLs follow the files, so a
stale page can't stick around.

---

## 2026-11-15: v0.29.0 is all of edge

**Changed:** I decided v0.29.0 ships everything on `edge` that passes. Squash-merged into `edge`: #54 (count only),
#55 (small birds), #43 (Python 3.15) and #58 (release notes, including the Python 3.15 line). Then #59 merged
`edge` into `main`, and I fast-forwarded `edge` to the same commit, so `main` and `edge` are both at `88841e4`.

**Branches:** only `main`, `edge` and `dev/scratchpad` are left. Every merged branch was auto-deleted.

**Status:** waiting on me to push the tag (the cloud session gets a 403 on tag pushes):

    git fetch origin && git tag -a v0.29.0 -m v0.29.0 88841e4 && git push origin v0.29.0

`release.yml` checks the version and the one-a-day rule, builds the images and **drafts** the GitHub Release. I
review and publish it by hand. This replaces the older plan below to tag `6156d72`.

**Next**
- Push the tag, review the draft, publish.
- Backlog: the midnight-UTC test date bug, and making OWL-ViT detection less fragile.

---

## 2026-11-14: Releasing v0.29.0

**Checked:** `main` is at `6156d72` ("0.29.0 notes: phone layout and release guard rails (#48)"). Both
`app/wbs/__init__.py` and `addon/config.yaml` say 0.29.0, and `addon/CHANGELOG.md` opens with `## 0.29.0`. There's
no `v0.29.0` tag yet, and no other release today. `main` doesn't include the transformers 5 / OWL-ViT work, which
stays on `edge` for now.

**Status:** waiting on me. GitHub refuses tag pushes from the cloud session (403), so I'm pushing the tag myself:

    git fetch origin && git tag -a v0.29.0 -m v0.29.0 6156d72 && git push origin v0.29.0

`release.yml` then checks the versions and the one-a-day rule, builds `:0.29.0` and `:latest`, and **drafts** the
GitHub Release. I'll review the draft and publish it by hand.

**Next**
- Push the tag, watch the Release run, then review and publish the draft.

---

## 2026-11-14: OWL-ViT fix and deep health check are on edge

**What I changed**
- Squash-merged #56 (OWL-ViT fix for transformers 5) as `275d1e2`, then #57 (`/healthz?deep=1`) as `da495c4`.
  The suite passed on the two combined (227) before the second merge.
- The Edge images run for `da495c4` is green, so `:edge` now holds both. The run for `275d1e2` was cancelled
  because a newer push replaced it, which is expected.

**Status:** the station should deploy `da495c4` on its next updater run.

**Next**
- Switch the updater's health check to `/healthz?deep=1` (timeout a minute or two; roll back on anything but 200).
- After the deploy, check that OWL-ViT detections show up on new visits again.

---

## 2026-11-14: Updater health check now uses `/healthz?deep=1` (#57)

**What changed.** After a deploy, the updater on my Docker host used to accept any 200 from the home page, which kept
passing while every OWL-ViT detection failed. Now it waits for the right image, the right version and `/healthz`, and then
makes one `/healthz?deep=1` request with a 120 s limit (the first one loads both models). Anything but a 200 rolls
back: a 503, a timeout or no answer. The script is backed up beside the original. The rollback's own check is unchanged,
so it still works with images from before #57.

**Status.** Live on `da495c4`. The deep check answered 200 (OWL-ViT and BioCLIP both ok). I ran the updater by hand
(nothing to deploy) and ran the new check on its own against the live app: it passes, and it fails on a wrong version
or a dead URL. A real 503 hasn't happened yet, so the rollback on a model failure hasn't been tested live.

---

## 2026-11-14: Deep health check

**What I changed (PR #57 into `edge`, not merged)**
- `GET /healthz` answers 200 when the app is up. `GET /healthz?deep=1` also runs one real OWL-ViT detection and
  one BioCLIP 2 embedding on a built-in made-up frame, and answers 503 if either fails.
- The result is cached for 60 s, and only one check runs at a time. No login is needed. Failures report only the
  error type.
- New tests in `tests/test_health.py`; the full suite passes (225).

**Why:** my updater's 200 check passed while every OWL-ViT detection failed after #45.

**Status:** waiting for CI and my OK. #56 (the OWL-ViT fix) is ready too and isn't merged yet.

**Next**
- Merge #56 and #57, then switch the updater to `/healthz?deep=1` with a timeout of a minute or two, and roll back
  on anything but 200.

---

## 2026-11-14: OWL-ViT broke on transformers 5

**What happened:** `ff20b55` (#45, the library updates) broke OWL-ViT on my station, so I rolled the app back by
hand to `219a762`. `edge` still points at `ff20b55`.

**Cause:** transformers 5 removed `OwlViTProcessor.post_process_object_detection` (renamed
`post_process_grounded_object_detection`), and `detect.py` still called the old name, so every check raised
`AttributeError`.

**Fix (PR #56 into `edge`, not merged):** call `processor.image_processor.post_process_object_detection`, which
exists in both 4 and 5 with the same output. I chose that over pinning transformers below 5, because open_clip 4
came in with #45 and a pin would give an untested combination. New unit test with a processor shaped like
transformers 5's: it fails on `edge` and passes with the fix. The Docker build now also runs the real OWL-ViT and
BioCLIP 2 calls inside the image (`tests/smoke_models.py`).

**Status:** waiting for #56's CI (image builds plus the model smoke run), then for my OK to merge.

**Next**
- Keep the updater from redeploying `ff20b55` until #56 is merged.
- Merge #56, then let the station deploy it and check that OWL-ViT detections and BioCLIP suggestions are back.

---

## 2026-11-14: Docker container renamed to `unsubscribird`

**What changed.** The app's container on the Docker host now has the name everyone expects, `unsubscribird`. It's set
by `UNSUB_CONTAINER` in the stack `.env`, which is already the public default in `deploy/.env.example` and the compose
file, so nothing in this repo changed. On the host I also updated the scripts that
use the name.

**Unchanged on purpose:** the data and image paths, and the HA ID and topic (changing those would make new HA
entities).

**Status.** Done. The app answers and the updater ran clean by hand. The updater's next real deploy will be the first to exercise its health check under the new name.

**Next.** The updater's word check flags this branch, so every scratchpad push sends a "don't merge" alert. Skipping
`dev/scratchpad` in that check would stop the noise.

---

## 2026-11-14: Count only, so I can count a bird without training on it (PR #55)

**Why.** Some visits show a bird I can identify but that's too hidden (behind the feeder ball) or blurry to teach
the model anything. Until now a label always made the frames training data (Confirm needed a ticked frame), and
Exclude was the only way out of training. But Exclude also drops the visit from counts, FeederWatch and eBird.

**What I changed** (PR #55 into edge, `dev/count-only`):
- A **Count only** checkbox next to Confirm on Review (key `o`). The species, Also seen and How many still go
  into the counts, FeederWatch, eBird, the home page and HA. The frames never train the model. No frame needs to be
  ticked. A saved one shows a "count only" chip.
- Stored as `labels.train` (default 1, so existing labels are unchanged). Training, auto-retrain, the bake-off,
  the Model tab's counts, the Check labels queue and the Dataset page's training frames skip `train=0`.
- Exclude still means "not a real visit": it drops the visit from everything. Its wording now says so.
- 224 tests pass, including the new `tests/test_count_only.py`.

**Status.** PR open, waiting for my review and merge into edge.

**Next.** Once it's on edge, tick Count only on the hidden-bird visits.

---

## 2026-11-14: "Nothing moved" was hiding small birds (PR #54)

**What I saw.** In Review, pairs of visits a minute or two apart were all "nothing moved", Empty 90%, with LM Studio skipped. One pair had a bird moving inside the feeder ball; the other had a bird sitting
behind it. I worried the bridge's SD path was double counting.

**What I found.**
- Not double counting. No two clips share a sha256, and the frame times differ between each pair,
  so they're separate recordings. The camera just fired twice for a bird that stayed.
- The quiet test only looked at the share of changed pixels (`quiet_activity` 0.025). A small bird inside the ball
  changes far less than that, so it read as empty and LM Studio never saw it.

**What I changed** (PR #54, `dev/quiet-small-birds`):
- `frames.largest_blob()` finds the biggest connected changed region. A clip is quiet only if activity is low and
  no region is bird-sized (`QUIET_BLOB` 0.15% of the picture).
- At start-up, unlabelled quiet visits from the last 7 days are checked again. The ones with movement lose the
  Empty suggestion and go to LM Studio.
- `pytest -q`: 225 passed.

**Status.** Merged into `edge` on 2026-11-15.

**Next.** Watch `:edge`: the recheck line in the log, and how many empty clips with wind now reach LM
Studio. To try real clips first, there's a probe script, `quiet_check.py`, in the project files. Run it with
`docker exec -i unsubscribird python - <year>/<month>/<day> < quiet_check.py`.

---

## 2026-11-14: Library updates and README notes merged into edge

**What I changed**
- Fixed the updater on my Docker host. It now accepts Dependabot's noreply address as author and ignores
  `Co-authored-by: dependabot[bot]`. The station deployed `219a762` (#44).
- #45 (16 library updates): added a Dockerfile change so the CPU-only torch 2.15.0 / torchvision 0.29.2 match
  `requirements-ml.txt` and the amd64 image doesn't pull CUDA torch. Both image builds and the import check passed,
  and I squash-merged it into `edge` as `ff20b55`.
- #50 (README: keep `edge`, squash bot PRs, and which authors a deploy host should accept): squash-merged as
  `3f4a886`.

**Watch on `:edge`**
- transformers 4 to 5 and open_clip_torch 2 to 4 are major jumps, and the tests use a fake embedder. Check that
  BioCLIP loads, frames get embeddings, and suggestions and training still work. If the model download or the
  first embedding fails, roll back by reverting `ff20b55` on `edge`.
- The amd64 image size should stay about the same. A big jump would mean CUDA torch slipped in.

**Still open:** #43 (Python 3.15), no-go. Old `RELEASE_TZ` item, and the bridge's #20 date check, are in their
own threads.

---

## 2026-11-14: Dependabot squash merges

**What I changed**
- Squash-merged #44 (docker/login-action 3 to 4) into `edge` as `219a762`.

**Problem:** a squash merge on github.com keeps the bot as the **author**:
`219a762` is authored by `dependabot[bot] <49699333+dependabot[bot]@users.noreply.github.com>` and committed by
`GitHub <noreply@github.com>`. If the updater wants my address as author, it will skip this commit. `edge` can't be
rewritten (and the ruleset blocks force pushes), so the fix belongs in the updater: accept `dependabot[bot]` as
author when GitHub is the committer.

**Held**
- #45 (the python group, 16 updates): CI is green, but the Dockerfile still installs `torch==2.5.1` from the CPU
  index, and then `requirements-ml.txt` asks for `torch==2.15.0` from PyPI. On amd64 that pulls the CUDA build
  (several GB of nvidia packages). The Dockerfile pins need to move to torch 2.15.0 / torchvision 0.29.2 together
  with it. It also jumps transformers 4 to 5 and open_clip 2 to 4, and the tests use a fake embedder, so BioCLIP
  only gets proven on the `:edge` host.
- #43 (Python 3.15): no-go, see below.

**Next**
- Decide on the updater rule, then #45 with the Dockerfile fix.

---

## 2026-11-14: Python 3.15 base image (Dependabot #43): no-go

**What I checked**
- CI on #43: pytest and lint are green, but they run on Python 3.12, not on the image. The Docker build fails
  (arm64 failed, amd64 was cancelled) at `pip install`: numpy 2.2.1 has no 3.15 wheel, pip tries to build it from
  source, and the slim image has no compiler.
- Wheels for 3.15 with today's pins: none for numpy 2.2.1, scipy 1.14.1, scikit-learn 1.6.0, pillow 11.0.0,
  torch 2.5.1, torchvision 0.20.1 or pydantic-core 2.27.2 (pulled in by pydantic 2.10.4). PyYAML (from
  `uvicorn[standard]`) has no 3.15 wheel at all; it builds from source in its pure-Python form.
- With newer pins (numpy 2.5.4, scipy 1.18.1, scikit-learn 1.9.1, pillow 13.0.0, pydantic 2.14.3) the full suite
  passes on 3.15 (220 passed; tested on 3.15.0b4). The only warnings come from libraries (joblib, starlette,
  fastapi), none from our code.
- Not tested: the torch/BioCLIP stack on 3.15 (torch 2.5.1 must move to a release with 3.15 wheels, and the
  PyTorch CPU index isn't reachable from the cloud session), and building the image (no Docker there).

**Status:** No-go as it stands. I haven't merged it.

**Next**
- Either close #43 and stay on 3.12 (torch 2.5.1 supports up to 3.13), or do a proper upgrade PR: base image plus
  numpy, scipy, scikit-learn, pillow, pydantic, torch and torchvision, built and smoke-tested on my Docker host
  before merging.

---

## 2026-11-14: Squash-merge bot PRs

**What I changed**
- PR #50 now also says to merge Dependabot and other bot PRs into `edge` with **Squash and merge**, never with a
  merge commit. My updater only deploys commits that I authored and committed.

**Status:** PR #50 is open and its checks are re-running. Dependabot PRs #43 to #45 are on `edge` and aren't
merged yet; they wait for my OK.

**Watch out:** a squash merge done on github.com is committed by "GitHub <noreply@github.com>", and on a bot PR
the author stays the bot. The squash commit from #46 shows that. If the updater checks the committer as well as
the author, a web squash merge won't pass it. In that case either squash the bot PR locally under my name and push
it to `edge`, or let the updater accept GitHub as committer when I'm the one who merged.

**Next**
- Decide how the updater should handle web merges, then merge #43 to #45.

---

## 2026-11-14: edge restored, Dependabot PRs back on edge

**What I changed**
- `origin/edge` exists again at `6156d72`, the same commit as `main`, with 0.29.0 staged and untagged. The update
  job on my Docker host can fetch it again, so the station should move off `0309900` on its next run.
- Moved Dependabot PRs #43, #44 and #45 back to `edge`. They had been switched to `main` when `edge` was deleted.

**Status:** Done, apart from the old `scratchpad` branch. The cloud session gets a 403 when it tries to delete
branches, so I'm deleting it myself on the branches page.

**Next**
- Delete `scratchpad` on GitHub.
- Check that the host's update job is green on its next run.

---

## 2026-11-14: Rulesets for main and edge

**What I changed**
- I added a "Protect main and edge" ruleset (Restrict deletions, Block force pushes) to both repos.

**Status**
- un-subscribird: GitHub now reports `main` and `edge` as protected. Done.
- ha-vicohome-bridge: GitHub still reports `main` and `edge` as unprotected, so that ruleset probably isn't
  Active yet, or its targets don't match. I need to check it.

**Next**
- Fix the ha-vicohome-bridge ruleset (Enforcement status Active, targets `main` and `edge`).
- Merge PR #50 (README note; checks are green).
- Still to do: delete the old `scratchpad` branch, and set `RELEASE_TZ`.

---

## 2026-11-14: Keep edge from being deleted

**What I changed**
- `edge` was deleted when the release PR (edge into main) merged, because "Automatically delete head branches" is
  on. I recreated `edge` from `main`. They were the same commit, so nothing was lost.
- The stray `claude/project-thread-*` branch is already gone from GitHub.
- PR #50 into `edge` adds a note to the README's Releasing steps: protect `main` and `edge` with a ruleset, and
  recreate `edge` with `git push origin main:edge` if it ever goes missing.

**Status:** Waiting on me. The cloud session can't create rulesets, so I'm adding one in both repos (this one and
ha-vicohome-bridge): Settings → Rules → Rulesets → New branch ruleset, targets `main` and `edge`, with Restrict
deletions and Block force pushes. Auto-delete stays on for topic branches.

**Next**
- Add the rulesets, then merge PR #50.
- Still to do: delete the old `scratchpad` branch, and set `RELEASE_TZ`.

---

## 2026-11-14: Local checkout on my PC checked

**What I found**
- My local clone is on `main`, level with `origin/main` (0.29.0 notes, #48). Tracked files look untouched since my pull.
- `edge` no longer exists on GitHub. It looks like it was deleted when #49 merged. Rules and `edge.yml` still need it.
- There is a stray `claude/project-thread-z2w4r3` branch on GitHub that breaks the branch-name rule.
- Old local worktree `.claude/worktrees/edge-channel` (branch `dev/edge-channel`) is already in `main`.

**Status:** Waiting on me to OK recreating `edge` from `main`.

**Next**
- Recreate `edge` at `main`, then track it locally. Delete the stray branch and the old `scratchpad` branch.

---

## 2026-11-14: Release day follows my time zone

**What I changed**
- Decided to set `RELEASE_TZ` to my time zone, so the one-release-a-day guard counts my local day, not UTC.

**Status:** Waiting on me. The cloud session can't set repository variables, so I'm setting it on GitHub:
Settings → Secrets and variables → Actions → Variables → New repository variable, name `RELEASE_TZ`, value an
IANA time zone name.

**Next**
- Once it's set, the next tag's "One release a day" step should log that time zone.
- Still to do: delete the old `scratchpad` branch.

---

## 2026-11-14: Phone layout promoted to main (0.29.0 staged)

**What I changed**
- I tested the phone layout on the `:edge` image. It looks much better, so I promoted it.
- PR #48 (into `edge`) adds the phone layout (#47) and the release guard rails (#46) to the 0.29.0 notes in
  `addon/CHANGELOG.md` and `RELEASES.md`. 0.29.0 was never tagged, so both ship with it and the version stays 0.29.0.
- PR #49 moves `edge` into `main`. `main` was fast-forwarded to `edge` (same commits, no merge commit), and the
  checks were green.

**Status:** `main` and `edge` point at the same commit. 0.29.0 is staged on `main` and still untagged. Nothing has
been published.

**Next**
- When I'm ready, push the `v0.29.0` tag (one release a day). The workflow builds the images and drafts the GitHub
  Release, and I publish it by hand.

---

## 2026-11-14: Release guard rails merged into edge

**What I changed**
- Merged PR #46 into `edge` after its checks went green. It didn't touch the same files as the phone-layout PR
  (#47), so no rebase was needed. From now on, `release.yml` refuses a second tag on the same day and only drafts
  the GitHub Release.
- Moved this scratch pad to `dev/scratchpad` to follow the `dev/<topic>` naming.

**Status:** Done on `edge`. The `:edge` image rebuilds from this push. No tag and no release.

**Next**
- Delete the old `scratchpad` branch on GitHub (the cloud session couldn't).
- Decide whether to set `RELEASE_TZ` to my local time zone.
- The guard first runs for real on the next tag, once `edge` is promoted to `main`.

---

## 2026-11-14: Phone layout for the admin pages

**What I changed**
- The admin pages were very cluttered on my phone, so I opened PR #47 into `edge` (branch `dev/mobile-admin`).
  It only changes screens up to 640px wide:
  - The header shows the logo, a menu button that names the current page, and the theme toggle. The nine page
    links and the version moved into the menu.
  - The review queues are one row of chips that scrolls sideways. The keyboard help is hidden on phones, and the
    queue hint is cut to two lines (tap to read all of it).
  - Visit cards show the frames first, two to a row, then the lead guess. The other guesses sit behind a `+N`
    button.
  - Wider screens keep their layout.
- Tests pass (213), including the new `tests/test_mobile_nav.py`.

**Status:** I merged #47 into `edge` on 2026-11-14. That push rebuilds the `:edge` images. No tag and no release.

**Next**
- Pull the new `:edge` image on my Docker host and check the admin pages on my phone.

---

## 2026-11-14: Release guard rails

**What I changed**
- I checked the setup. `main` and `edge` both exist, every push to `edge` that passes the tests already publishes
  the `:edge` images, and releases only run when I push a `v*` tag by hand.
- I opened PR #46 into `edge` (branch `dev/release-guard`):
  - **One release a day.** `.github/scripts/release_guard.py` runs before any image is built. A second `v*` tag on
    the same day fails the release and publishes nothing. The day is counted in the `RELEASE_TZ` repo variable,
    or UTC if that isn't set.
  - **Draft only.** After the images are up, the workflow drafts a GitHub Release with the changelog section as
    its notes. Publishing it is up to me.
  - Took out the old `workflow_run` and tag-job code in `release.yml`, which never ran.
  - Added a "Releasing" section to the README covering edge, testing on my Docker host, staging into `main`,
    tagging, and publishing. Updated `RELEASES.md` and the project rules to match.
  - New tests in `tests/test_release_guard.py`. The full suite passes (218), and CI on the PR is green.

**Status:** PR #46 is open and waiting on my review.

**Next**
- Review and merge PR #46 into `edge`.
- Decide whether to set `RELEASE_TZ` to my local time zone.
- `v0.29.0` is staged on `main` but not tagged yet. Tag it when I'm ready (one release that day).
