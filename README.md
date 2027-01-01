# un-subscribird

<p align="center"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="app/wbs/static/brand/logo-dark.png">
  <img src="app/wbs/static/brand/logo-light.png" alt="un-subscribird: No Strings. Just Wings. A bird breaking free of a rope tether and a broken credit card." width="600">
</picture></p>

Your own bird identification for a Vicohome-based feeder camera, trained on your birds and run on your own computers,
instead of a monthly subscription for AI bird ID.

**What this replaces and what it doesn't.** Recognition, labelling, training and your clip library all run at home.
The camera itself still reports through the Vicohome cloud, which [ha-vicohome-bridge](https://github.com/jbuck2005/ha-vicohome-bridge)
brings into Home Assistant. This project has no connection with Vicohome.

```
Vicohome cloud ──> ha-vicohome-bridge (HA add-on) ──MQTT + MP4 clips──> un-subscribird
                                                                         ├─ collector: snapshot, clip, best frames
                                                                         ├─ pre-labeller: LM Studio vision model (suggestions)
                                                                         ├─ review web UI: you confirm/correct -> labels
                                                                         ├─ trainer: BioCLIP 2 features + classifier, nightly retrain
                                                                         ├─ live recognition -> Home Assistant over MQTT
                                                                         └─ web: kids' clip gallery (public), Settings (login)
```

## What you need

* A Vicohome-based bird feeder camera, and Home Assistant with ha-vicohome-bridge and an MQTT broker
* A computer running Docker. Everything runs on its CPU; the first start downloads the models
* Optional: [LM Studio](https://lmstudio.ai/) with a vision model on a computer with a capable GPU (or Apple Silicon),
  to suggest labels for you to confirm. Without it, you label each visit yourself. LM Studio and its models are
  separate software with their own licences and terms; this project has no connection with LM Studio

## Install

```sh
git clone https://github.com/jbuck2005/unsubscribird && cd unsubscribird
cp deploy/.env.example deploy/.env      # then fill it in: your computers, folders and password
chmod 600 deploy/.env
mkdir -p deploy/data deploy/images      # or the folders you set in .env; they must belong to UNSUB_UID:UNSUB_GID
docker build -t unsubscribird:latest app
docker compose -f deploy/docker-compose.yaml --env-file deploy/.env up -d
```

Open `http://your-server:8095/`, then log in at `/admin`. Everything specific to your home lives in `.env`:
`UNSUB_HOST` (this computer), `UNSUB_HA_HOST` (Home Assistant) and `UNSUB_AI_HOST` (LM Studio, optional), plus the folders.
With no `UNSUB_ADMIN_PASSWORD` the Settings area stays locked. Give the site your own name on the Settings page.

For Home Assistant, copy `deploy/ha/unsubscribird.yaml` to `/config/packages/` and put your phone in it. The entities
appear by themselves over MQTT discovery. The species list is tuned to eastern Canada: edit it under Dataset, and set
your region and location in Settings.

**Keep it on your own network.** Port 8095 is plain HTTP and the kids' page has no login. Don't forward it to the
internet. For HTTPS, see below; the login cookie is marked `Secure` there.

## Updating

```sh
git pull
docker build -t unsubscribird:latest app
docker compose -f deploy/docker-compose.yaml --env-file deploy/.env up -d
```

Settings were named `WBS_...` before 0.29.0 and are `UNSUB_...` now. An old `.env` keeps working, and the log lists
the names to rename (`WBS_HOST` becomes `UNSUB_HOST`, and so on).

Compare `deploy/.env` with `deploy/.env.example` for new settings. Your database and clips are in your own folders.

### Published images

Instead of building the image, set `UNSUB_IMAGE` in `deploy/.env` to one that GitHub builds, for amd64 and arm64:

* `ghcr.io/jbuck2005/unsubscribird:latest`: the latest release
* `ghcr.io/jbuck2005/unsubscribird:edge`: every change merged to the `edge` branch, a few minutes after its tests
  pass, before it's released. Newest, and the least tried. The pages show its version with `-edge.<commit>` on the end (for example `v0.29.0-edge.da495c4`)

Then update with a pull instead of a build:

```sh
docker compose -f deploy/docker-compose.yaml --env-file deploy/.env pull
docker compose -f deploy/docker-compose.yaml --env-file deploy/.env up -d
```

`up -d` only restarts the container if the image changed. To follow `:edge` without thinking about it, run those two
lines from cron, say every hour (`crontab -e`, with the path to your checkout):

```sh
0 * * * * cd /path/to/unsubscribird && docker compose -f deploy/docker-compose.yaml --env-file deploy/.env pull -q && docker compose -f deploy/docker-compose.yaml --env-file deploy/.env up -d
```

Old images stay on disk; `docker image prune` removes them.

To check a deploy, `GET /healthz` answers 200 when the app is up, and `GET /healthz?deep=1` also runs OWL-ViT and
BioCLIP 2 once on a built-in frame and answers 503 if either fails (no login; the result is cached for a minute, and
the first deep check after a start loads both models, so allow a minute or two). A script that follows `:edge` can
roll back to the previous image on a 503.

## Or as a Home Assistant add-on

If Home Assistant (HA OS or Supervised) runs on a 64-bit x86 or ARM computer with 8 GB of RAM or more, it can run
un-subscribird itself. Add both repositories to your Home Assistant (the camera bridge first, if you don't have it
yet), then install **ha-vicohome-bridge** and **un-subscribird** from the add-on store:

[![Add ha-vicohome-bridge to your Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjbuck2005%2Fha-vicohome-bridge)
ha-vicohome-bridge

[![Add un-subscribird to your Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fjbuck2005%2Funsubscribird)
un-subscribird

Or by hand: Settings > Add-ons > Add-on store > ⋮ > Repositories, and add `https://github.com/jbuck2005/unsubscribird`
(and `https://github.com/jbuck2005/ha-vicohome-bridge`). un-subscribird opens in the sidebar with your
Home Assistant login, finds the Mosquitto broker by itself and keeps clips in `/media/unsubscribird`. Its
Documentation tab has the rest. It's quicker on an x86 mini PC than on a Raspberry Pi; on a 4 GB board such as the
Home Assistant Green, use Docker on another computer instead.

## A private page for somebody else

A station can stay at home and send its visits to a small site of its own on a rented server, for viewers who each
have a login. Only named birds go there, clips go without sound, and nothing on the internet reaches into the home.
It's off unless you set it up. [portal/README.md](portal/README.md) has every step, from an empty server to the first
viewer, with ready-made images for amd64 and arm64. It has its own version numbers and [changelog](portal/CHANGELOG.md).

## Two stations

One station handles several feeders. Run a second one when a feeder needs its own site, password, species list and
trained model, for example at another address. Both can use the same bridge and broker, on one computer or two.
A single station needs none of this.

The second station is a second container with its own `.env`:

```sh
cp deploy/.env.example deploy/second.env     # then fill it in, with the differences below
mkdir -p deploy/second-data deploy/second-images
docker compose -p second -f deploy/docker-compose.yaml --env-file deploy/second.env up -d
```

Always pass `-p second`: without it, Docker takes the second station for a new version of the first and replaces it.

| In `second.env` | Give it |
|---|---|
| `UNSUB_FEEDERS` | the feeder (or feeders) this station collects |
| `UNSUB_HA_ID`, `UNSUB_HA_TOPIC` | a value of its own in **both**, such as `second_station`. With the same id the two stations keep disconnecting each other, and with the same topic their results mix in Home Assistant |
| `UNSUB_CONTAINER`, `UNSUB_PORT` | another name and port |
| `UNSUB_DATA_PATH`, `UNSUB_IMAGE_PATH` | folders of its own, never the first station's |
| `UNSUB_SITE_NAME`, `UNSUB_ADMIN_PASSWORD` | its own name and password |
| `UNSUB_REGION`, `UNSUB_LAT`, `UNSUB_LON`, `UNSUB_EBIRD_*` | where that feeder is |

Set `UNSUB_FEEDERS` on the first station too, or it goes on collecting every feeder.

`UNSUB_FEEDERS` takes names from the Vicohome app or camera serial numbers, with commas between them
(`Garden feeder, Pond feeder`); capitals don't matter. If two cameras have the same name, rename one or use serial
numbers. A feeder that has matched once stays when it is renamed in the app. A name that matches nothing collects
nothing: Status shows how many of the names were found, and the log names the feeders left out. A new feeder is found
at its first visit.

Visits and labels a station already has stay there; they don't move to the other one. Each station loads its own
models, so plan the memory for two. The list only decides what a station keeps: both still use the same broker, so
don't give either one's broker login to someone who shouldn't see the other feeder.

## How it works

* **Only labels a person confirms become training data.** Model suggestions never train anything by themselves.
* **Mixed visits.** A squirrel can turn up in a chickadee's clip. In Review, mark that frame with 🏷 (or `Alt`+number,
  or `t` then the number) and type what it shows. The visit keeps its main species (clip name, Last bird), each frame
  trains as what it shows, and the other species counts in Home Assistant's Today, the species gallery and the kids'
  page. A frame marked Empty just trains as Empty.
* **Every bird in every frame.** Each animal the detector finds in a kept frame is named on its own, also when two share
  a frame. A second species seen in two or more frames counts straight away, wherever a confirmed one does (Home
  Assistant's Today, the kids' page, FeederWatch and eBird). One that is clear in a single frame is only suggested,
  since one odd angle can look like another species. In Review both come filled in: the frames that show it are tagged,
  or it is in **Also seen**. Check and confirm, or press the **+ species ×** chip to take it off. **Confirm all** leaves
  these visits for a look, since frame tags become training data. Your label always wins. Only the frames kept per visit
  are looked at, so a bird between them can still be missed. Visits recognised before this was added keep their result;
  Review may still suggest a second species for the ones not labelled yet.
* **Clips lose their dark start.** The camera wakes dark or washed out for about 1.5 s, so each clip is cut once, in
  place, right after download: a lossless stream copy from the first keyframe at or after `UNSUB_CLIP_SKIP_SECONDS`
  (default 2; the camera's keyframes are 2 s apart). Clips with no keyframe within 0.5 s after that, or that would
  drop under 2 s, stay whole. `visits.clip_cut` records the cut.
* **A covered lens gets no species.** Snow, ice or frost on the lens hides part of the picture, and a name for what is
  behind it is a guess. The station compares each clip with that camera's own usual view: a large patch, also in the
  upper part of the picture, that has lost its detail without turning dark means the lens is covered. A bird is then
  an *Unknown bird* with its picture and clip, shown as "Mystery bird, lens covered" on the home page. Review leaves
  out the guesses and starts with **Count only** ticked, so these frames don't train the model; if you can tell the
  bird, type its name. Empty stays Empty. There is nothing to set up: a camera is judged after its first 10 clips, and
  the station keeps 160 numbers per camera for this, no pictures. A patch only along the bottom isn't noticed, since
  snow piled in the feeder looks the same. Home Assistant gets `lens_covered` on *Last visit*. `visits.lens` records it.
* **No yellow box, no training by default.** When a visit is named as a bird, squirrel or chipmunk but the detector put
  a yellow box in none of its frames, Review starts with **Count only** ticked, also for **Confirm all**: it counts,
  and its frames don't train the model. Untick it when the pictures are good. For a bird the box has to be a bird's.
  Empty, Person and Other animal start as before, since the detector doesn't look for those, and so does everything
  with the detector off. Labels already saved stay as they are.
* **A second look before Empty.** Birds often stay for less than a second, between the moments the frame picker looks
  at. A clip that seems empty is checked again frame by frame, and if something was in view, that moment is added to
  the visit's frames. The visit is then usually Uncertain, with the bird as the guess if the model can name it.
* **Sure Empty visits skip review.** A visit goes to the **Filed Empty** queue instead of To review when every
  signal agrees it is empty: nothing moved (or LM Studio saw nothing in any frame), the detector boxed nothing,
  the trained model (if one is active) says Empty at 90 % or more, and nobody flagged it. It still counts as Empty,
  but it isn't training data unless you confirm it. Each morning `UNSUB_EMPTY_REVIEW_PER_DAY` (default 2) of the
  previous day's filed visits come back to To review as training negatives: the times of day with the fewest
  confirmed Empty visits in the last two weeks first, and in each the clip that moved most. **Back to review**
  returns any filed visit for good. `UNSUB_EMPTY_AUTO_FILE=false` (also on the Settings page) turns it off and
  puts every filed visit back. `visits.triage` records it.
* **Sure visits confirm themselves.** A visit goes to the **Auto-confirmed** queue instead of To review when the
  trained model names it at 95 % or more, LM Studio or BioCLIP (on its own, untrained) names the same species, the
  detector boxed an animal, the species has at least 10 confirmed training visits, there is no sign of a second species, the lens was clear and nobody
  flagged it. Without a trained model or LM Studio nothing is auto-confirmed. It counts as that species, as it did
  before, but it isn't training data, and it isn't a confirmed visit for "Shown without a login", until you confirm it.
  Each morning `UNSUB_AUTO_CONFIRM_REVIEW_PER_DAY` (default 2) of the previous day's come back to To review as a spot
  check, the least sure first, and the Status page shows how many of those were right. **Back to review** returns
  one for good. A visit that is flagged later, or that a new model names differently, returns by itself.
  `UNSUB_AUTO_CONFIRM_MIN` sets how sure the model must be; `UNSUB_AUTO_CONFIRM=false` turns it off and puts them all
  back (both also on the Settings page). `visits.triage` records it.
* **Empty clips don't pile up.** Once a visit you confirmed as Empty, or a filed Empty visit, is
  `UNSUB_EMPTY_CLIP_DAYS` old (default 14, 0 = keep forever; also on the Settings page), its clip is deleted.
  Frames, thumbnails and the label stay, so training is unaffected. Excluded visits, and labels changed or visits
  filed in the last day, are left alone. `visits.clip_removed` records when.
* Frames come from the full-resolution clip (2304x1296), not the 640x360 snapshot. Each clip is scored at
  2 fps for change against its median frame, motion (a frame must differ from *both* neighbours) and sharpness;
  the best few frames, at least 1.5 s apart, are kept.
* Pre-labelling uses whichever vision model LM Studio already has loaded (it never makes LM Studio load or swap
  models unless `UNSUB_LMSTUDIO_REQUIRE_LOADED=false`). About 3 s per frame on an RTX 5090.
* **Frames sent to LM Studio leave this computer.** Each visit's best frames (JPEGs, which can show people as well
  as birds) go to `UNSUB_AI_HOST` or `UNSUB_LMSTUDIO_URL` over plain HTTP. Keep LM Studio on your own network: any
  address you set there receives your frames.

## Web

**Kids' page, http://your-server:8095/ (public).** The day's bird clips, newest first (also oldest first, or by bird with the rarest first). Hover
plays a tile silently; click opens a big player that auto-plays, with ◀ ▶ (also ← → and Esc, or swipe). Day arrows
and per-bird chips. Empty visits never appear. A new visit appears by itself once it is recognised as a named species; anything else (Uncertain, Unknown bird, Other animal) waits until you confirm it (a bird behind a covered lens doesn't), and a confirmed Unknown bird shows as "Mystery bird". So does a bird seen through a covered lens, with "lens covered" beside it. Ctrl-click a clip (or 🃏 in the player) for the bird's trading card
with its stats; ⚑ Wrong bird? sends the visit to Review's Flagged queue. 📖 opens the collection book (`/collection`): a
sticker for every bird found this year, and blanks for the ones on your species list still to find.

**Settings, http://your-server:8095/admin (login; signed cookie, 30 days).**

* **More than one feeder:** every visit says which feeder it came from, on the kids' page, Review and Gallery, and
  each has a filter for one feeder or all, as have Patterns and the collection book; a bird's card follows the kids'
  page's filter. Totals stay combined, with the visits per feeder beside them. The quiet-feeder check looks at each
  feeder on its own, against its own usual visits, so a busy one can't hide an empty one; a new feeder needs up to two
  weeks of visits before it can be called quiet. In Home Assistant each feeder is a device with its own *Last bird*,
  *Last visit*, *Species today*, *Bird visits today*, photo and *Quiet* sensor. The station's own sensors stay as they
  are, for all feeders together: *Last bird* and *Last visit* gain a `feeder` attribute, *Species today* a `by_feeder`
  one, and *Feeder quiet* is on when any feeder is quiet (`quiet_feeders` names them). The eBird checklists and the
  FeederWatch count are for all feeders together, so they fit feeders at one place, and so is the trained model. Names come from the camera bridge; give a feeder your own on Settings (it applies to old
  visits too). With a single feeder none of this shows. A replaced camera counts as a second feeder. Cameras are
  told apart by serial number, which the pages never show.
* **Review** (`/admin`): keyboard driven: Enter confirm, `/` species, `e`/`s`/`u` quick labels, `1`-`6` toggle frames,
  `j`/`k` move, `z` zoom. More visits load as you scroll down; Confirm all leaves those out until they have been on
  screen. ↻ swaps a blurry frame. Check labels and Exclude clean up the training data.
  On To review, **Hide uncertain** leaves the visits to confirm together and **Only uncertain** the ones to look at
  closely: no guess is sure enough (Settings: *Trust the model from*, *Trust LM Studio from*), there is a second
  species to check, the trained model and LM Studio disagree, or someone marked it Wrong bird?. Confirm all only saves
  what the filter shows.
  **Removal**, in red, holds what a viewer of the [portal](portal/README.md) flagged for removal, for example because a
  person is in the picture. Review opens there while any wait, and every admin page shows how many. They are off the
  portal and the pages without a login already: **Keep it off** (or Human, or Exclude) makes that final, **Show it again** puts
  a visit back. Until you decide, saving another species doesn't show it, and Confirm all skips it.
  Disagree lists visits to review where the trained model and LM Studio name different things. Confirm all skips
  them (it would save LM Studio's answer unseen) until you confirm each one or change its card, and it warns about
  labelled cards with unsaved changes, which only Update saves.
* **Gallery** (`/admin/gallery`), **Dataset** (`/admin/dataset`: species colour coded by season, sortable),
  **Model** (`/admin/model`: training, accuracy, LM Studio bake-off), **Patterns** (`/admin/patterns`: when
  birds come by hour, week and temperature; the quiet-feeder check; Project FeederWatch counts; eBird checklists to
  upload with eBird's Import data), **Status** (`/admin/status`).
* **Status** (`/admin/status`) also has **Fetch clips again**: downloads again the clips from the last hours that Home
  Assistant now has longer (the camera bridge may save a clip before the whole video is uploaded).
* **Settings** (`/admin/settings`): long-term preferences: clip order and theme, the clip cut, frames per visit,
  recognition confidence, the automatic retrain (how often, at what hour), location. Saved in the database, so they
  survive redeploys and are in the nightly backup, and they apply as soon as you save. A saved value beats `.env`,
  which beats the default in `config.py`, so `.env` is the starting value and the fallback ("↺ default", or a lost
  database); the page doesn't write to it. Passwords and server addresses are only in `.env`.

Everything that changes data needs the login, and has to come from one of the station's own pages: a change sent
by a page on another site is refused (a proxy that doesn't pass the browser's `Host` on, as the example below
does, needs `UNSUB_PUBLIC_URL` set to the address people use; a proxy that serves HTTPS has to send
`X-Forwarded-Proto`, as the example does, or have `UNSUB_PUBLIC_URL` set, because a page reached over plain HTTP
at the same host name is counted as another site). Clips, frames and `/api/public/*` are public only for visits the kids' page shows; excluded and unconfirmed ones need the login.
**Shown without a login** (Settings, or `UNSUB_PUBLIC_FOOTAGE`) says which visits those are: *recognised* (the
default: as soon as the station names a bird from the species list, before anyone has looked, so a clip of a
person the model took for a bird would show too), *confirmed* (only visits you have labelled) or *login* (nothing:
the kids' page asks for the password as well, and so do Home Assistant's links to the pictures).
**A person at the feeder:** press **Human (h)** on Review, which labels the visit **Person** (in the species list of every station). It is saved at once, without Confirm. Such a visit is never
shown without a login in any of the three settings, is never sent to a portal (one already there is taken away at
the next pass), and loses its clip like an Empty one (`UNSUB_EMPTY_CLIP_DAYS`). Home Assistant gets no picture of
a visit the station itself named Person; a picture it was sent before you changed the label stays as its last bird
photo until the next bird. The same holds when Person is one of several species in a visit or is marked on one
frame. A person labelled "Other animal" is not covered: relabel those visits. Review marks them 🔒 private.
The public pages and `/api/public/*` know a visit by a random id the station makes up, never by the camera
service's own id; links made before that redirect.
Changing `UNSUB_ADMIN_PASSWORD` logs every device out; **Log out** ends that device's session on the station, so a
copy of its cookie stops working too. Wrong passwords are limited to 10 in 5 minutes per
address; behind a reverse proxy every visitor has the proxy's address, so they share that limit (the app does not
take a visitor's address from `X-Forwarded-For`). A request body over 1 MB is refused. Answers that need the
login are marked `Cache-Control: private, no-store`; the public counts are kept for
`UNSUB_PUBLIC_CACHE_SECONDS` (default 5, 0 = off), so a new visit can take that long to show. The app answers only to `UNSUB_HOST`, `UNSUB_PUBLIC_URL`'s host, localhost and `UNSUB_ALLOWED_HOSTS`. Old links redirect
(`/?visit=` to `/admin?visit=`, `/gallery` to the kids' page, `/dataset` and so on to `/admin/...`).

All pages are light from sunrise to sunset near `UNSUB_LAT`/`UNSUB_LON` (default Ottawa) and dark otherwise, worked out
in the browser. The pages only get that place to the nearest 2 degrees, an area some 200 km across, so the change can
be up to a quarter of an hour off, and more in the far north. The ☀️/🌙 button cycles Auto, Light and Dark, remembered
per device.

## HTTPS and running under a path

Nothing here is needed for a plain install. To serve the app at `https://example.org/birds/` from a reverse proxy,
strip the path and say what it was; the app then adds it to its links, redirects and login cookie. Reaching port 8095
directly keeps working at the same time. Add the proxy's host name to `UNSUB_ALLOWED_HOSTS`.

```nginx
location = /birds { return 301 /birds/; }
location /birds/ {
    proxy_pass http://192.168.1.10:8095/;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Prefix /birds;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 300;
}
```

## Seed and storage

Seed visits from clips already on Home Assistant:

```sh
ssh root@homeassistant.local 'ls /config/www/vicohome' | docker exec -i unsubscribird python -m wbs.backfill
```

Storage: SQLite in `/data` (`UNSUB_DATA_PATH`, a local disk), images and clips in `/images` (`UNSUB_IMAGE_PATH`, a NAS
share is fine; use `UNSUB_EXTRA_GID` if the share needs a group, and `UNSUB_IMAGE_PROPAGATION=rslave` if it's automounted).

## Tests

```sh
docker run --rm -v "$PWD":/src:ro python:3.12-slim sh -c 'apt-get -qq update && apt-get -qq install -y ffmpeg >/dev/null;
  pip install -q -r /src/app/requirements.txt pytest httpx; cp -r /src /w && cd /w && python -m pytest -q tests'
```

GitHub runs the same tests, plus a lint and an amd64 and arm64 image build, on every pull request.

## Releasing

There are two channels. `edge` is where work lands and gets tried; `main` only ever holds released (or about to be
released) code.

1. **Work goes into `edge`.** Open pull requests against `edge`. Each push there that passes the tests publishes
   the `:edge` images, the portal's too, overwriting the last ones (`.github/workflows/edge.yml`).
   No version bump is needed.
2. **Try it.** A Docker host that follows `:edge` (see [Published images](#published-images): `UNSUB_IMAGE` set to
   `ghcr.io/jbuck2005/unsubscribird:edge`, and the hourly pull from cron, or the two `docker compose` lines by hand)
   picks the build up. The pages show `v<version>-edge.<commit>`, so you can tell which build you are looking at.
3. **Stage the release.** On `edge`, set the new version in both `app/wbs/__init__.py` and `addon/config.yaml`,
   turn the top of `addon/CHANGELOG.md` into `## <version>`, and add the story to `RELEASES.md`. (The portal has its
   own: see [Releasing the portal](#releasing-the-portal).) Then open a pull
   request from `edge` into `main` and merge it. Merging publishes nothing.
   `edge` must survive that merge: a branch ruleset on `main` and `edge` with **Restrict deletions** (and **Block
   force pushes**) keeps GitHub's "Automatically delete head branches" from removing it, while topic branches are
   still cleaned up. If `edge` does go missing, recreate it from `main` (`git push origin main:edge`).

**Bot pull requests.** Merge Dependabot's (and any other bot's) pull requests into `edge` with **Squash and merge**,
never with a merge commit, so `edge` stays a line of single commits. A squash keeps the bot as the commit's author
(GitHub is the committer), so a host that only deploys trusted commits should accept the maintainer, GitHub
(`noreply@github.com`) and Dependabot's noreply address, and can then check each commit on its own.
4. **Publish.** Push the tag from `main`:

   ```sh
   git checkout main && git pull
   git tag -a v0.30.0 -m v0.30.0 && git push origin v0.30.0
   ```

   `.github/workflows/release.yml` checks that the tag matches both version files, and that no other release was
   made the same day. It then builds and pushes `:<version>` and `:latest`, and **drafts**
   a GitHub Release with the version's `RELEASES.md` section as its notes (the changelog section if it has none). It never publishes that
   release: read it over and press **Publish** on GitHub yourself.

**One release a day.** A second `v*` tag on a day that already had a release fails the workflow before anything is
built, and nothing is published. Re-run the workflow the next day, or delete the tag (`git push origin :v0.30.0`)
and push it again then. The day is counted in UTC unless the repository variable `RELEASE_TZ` (Settings → Secrets
and variables → Actions → Variables) names another time zone, such as `America/New_York`.

### Releasing the portal

The portal (`portal/`) has its own version, changelog, tags and releases. Its first version is 0.1.0. The channels and
steps are the same, with these differences:

| | Station | Portal |
|---|---|---|
| Version | `app/wbs/__init__.py` and `addon/config.yaml` | `portal/birdportal/__init__.py` |
| Changes | `addon/CHANGELOG.md`, `RELEASES.md` | `portal/CHANGELOG.md`, `portal/RELEASES.md` |
| Tag | `v0.32.0` | `portal-v0.1.0` |
| Workflow | `release.yml` | `portal-release.yml` |
| Images | `unsubscribird` | `unsubscribird-portal`, `unsubscribird-portal-web` |

```sh
git checkout main && git pull
git tag -a portal-v0.1.0 -m portal-v0.1.0 && git push origin portal-v0.1.0
```

* **One release a day is counted for each**, so the station and the portal can both be released on one day.
* Both share one release page. When publishing the portal's draft, leave **Set as the latest release** unticked, so that
  "Latest" stays on the station.
* Both share `edge` and `main`, so merging `edge` brings the station's changes to `main` too. If `addon/` changed
  since the station's last release, release the station as well: Home Assistant reads the add-on's options from `main`,
  and the older image doesn't know new ones. If `portal/` changed, release the portal as well: its guide downloads the
  settings files from `main`, and they belong with the newest images.

## Roadmap

1. ~~Collector, frame picker, LM Studio pre-labels, review UI~~
2. ~~Trainer: BioCLIP 2 embeddings (CPU) + classifier head on confirmed labels, cross-validated by visit; nightly
   auto-retrain that activates a candidate only if it isn't worse~~
3. ~~Live recognition: classify each new visit, publish species + confidence to Home Assistant over MQTT;
   low-confidence visits go back into the review queue~~
4. ~~LM Studio bake-off against confirmed labels~~
5. ~~Kids' home page, Settings login~~
6. Coral/edge model export (later)

## Models and credits

How the Vicohome camera and cloud work, and how we found out (open-source clients, a capture of the app, measured
clips), is in [reverse-engineering.md](reverse-engineering.md).

un-subscribird stands on two open models. Both are downloaded from Hugging Face on first start, not shipped in the
image, and run entirely on your computer: nothing is sent to them over the network.

* **[BioCLIP 2](https://huggingface.co/imageomics/bioclip-2)** (MIT), by the Imageomics Institute, turns each frame
  into the features your species classifier trains on. Loaded with [OpenCLIP](https://github.com/mlfoundations/open_clip).
  Gu, J., Stevens, S., Campolongo, E., Thompson, M., Zhang, N., Wu, J., Kopanev, A., Mai, Z., White, A., Balhoff, J.,
  Dahdul, W., Rubenstein, D., Lapp, H., Berger-Wolf, T., Chao, W.-L. and Su, Y. "BioCLIP 2: Emergent Properties from
  Scaling Hierarchical Contrastive Learning." *Advances in Neural Information Processing Systems* 38 (2025).
  Model: [doi:10.57967/hf/5765](https://doi.org/10.57967/hf/5765).
* **[OWL-ViT](https://huggingface.co/google/owlvit-base-patch32)** (`google/owlvit-base-patch32`, Apache 2.0), by
  Google Research, finds the bird in each frame. Minderer, M., Gritsenko, A., Stone, A., Neumann, M., Weissenborn,
  D., Dosovitskiy, A., Mahendran, A., Arnab, A., Dehghani, M., Shen, Z., Wang, X., Zhai, X., Kipf, T. and Houlsby, N.
  "Simple Open-Vocabulary Object Detection with Vision Transformers." [arXiv:2205.06230](https://arxiv.org/abs/2205.06230) (2022).

<details><summary>BibTeX, from the model cards</summary>

```bibtex
@software{Gu_BioCLIP_2_model,
  author = {Jianyang Gu and Samuel Stevens and Elizabeth G Campolongo and Matthew J Thompson and Net Zhang and Jiaman Wu and Andrei Kopanev and Zheda Mai and Alexander E. White and James Balhoff and Wasila M Dahdul and Daniel Rubenstein and Hilmar Lapp and Tanya Berger-Wolf and Wei-Lun Chao and Yu Su},
  license = {MIT},
  title = {{BioCLIP 2}},
  url = {https://huggingface.co/imageomics/bioclip-2},
  version = {1.0.0},
  doi = {10.57967/hf/5765},
  publisher = {Hugging Face},
  year = {2025}
}

@inproceedings{NEURIPS2025_94da80cb,
  author = {Gu, Jianyang and Stevens, Sam and Campolongo, Elizabeth and Thompson, Matthew and Zhang, Net and Wu, Jiaman and Kopanev, Andrei and Mai, Zheda and White, Alexander and Balhoff, James and Dahdul, Wasila and Rubenstein, Daniel and Lapp, Hilmar and Berger-Wolf, Tanya and Chao, Wei-Lun (Harry) and Su, Yu},
  booktitle = {Advances in Neural Information Processing Systems},
  editor = {D. Belgrave and C. Zhang and H. Lin and R. Pascanu and P. Koniusz and M. Ghassemi and N. Chen},
  pages = {102778--102811},
  publisher = {Curran Associates, Inc.},
  title = {BioCLIP 2: Emergent Properties from Scaling Hierarchical Contrastive Learning},
  url = {https://proceedings.neurips.cc/paper_files/paper/2025/file/94da80cbfe870c1db958c88a8a27018c-Paper-Conference.pdf},
  volume = {38},
  year = {2025}
}

@software{ilharco_gabriel_2021_5143773,
  author = {Ilharco, Gabriel and Wortsman, Mitchell and Wightman, Ross and Gordon, Cade and Carlini, Nicholas and Taori, Rohan and Dave, Achal and Shankar, Vaishaal and Namkoong, Hongseok and Miller, John and Hajishirzi, Hannaneh and Farhadi, Ali and Schmidt, Ludwig},
  title = {OpenCLIP},
  year = {2021},
  doi = {10.5281/zenodo.5143773}
}

@article{minderer2022simple,
  title = {Simple Open-Vocabulary Object Detection with Vision Transformers},
  author = {Matthias Minderer and Alexey Gritsenko and Austin Stone and Maxim Neumann and Dirk Weissenborn and Alexey Dosovitskiy and Aravindh Mahendran and Anurag Arnab and Mostafa Dehghani and Zhuoran Shen and Xiao Wang and Xiaohua Zhai and Thomas Kipf and Neil Houlsby},
  journal = {arXiv preprint arXiv:2205.06230},
  year = {2022}
}
```
</details>

## Security

A review on 2026-12-22 found that un-subscribird is **not affected** by CVE-2026-145808. The flaw is in part of the
Hugging Face Transformers library (before 5.25.0), its `transformers serve` model server, which this project never
starts. Details, and how to report a problem privately, are in [SECURITY.md](SECURITY.md).

## Contributors

Help is welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) for how to run the tests and send a pull request (into
`edge`), and [SECURITY.md](SECURITY.md) to report a security problem privately.

🎉 Thank you to [@sh4dgun](https://github.com/sh4dgun), who sent the project's first outside pull request,
[#75](https://github.com/jbuck2005/unsubscribird/pull/75) (December 2026): downloading clips from a Home Assistant
that only answers HTTPS. It landed in [#76](https://github.com/jbuck2005/unsubscribird/pull/76).

## Licence

MIT, see [LICENSE](LICENSE). The models it downloads have their own licences: BioCLIP 2 (MIT) and OWL-ViT (Apache 2.0).
