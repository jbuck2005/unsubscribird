# The bird portal

A small private site that shows one station's birds to the people you invite: a phone-friendly page per day with the
pictures and clips, a list of all birds so far, and the station's collection book. It runs on a rented server; the station, the bridge and the
cameras stay at home.

* **Only outgoing connections from home.** The station sends finished visits over HTTPS and collects what viewers
  reported. Nothing connects to the home, so no ports are opened there.
* **What is sent:** named bird visits, as the station's own public page would show them: species, time, one picture
  (made smaller, without its metadata) and the clip. If the station has several feeders, their names too.
* **The collection book** goes too: every bird found this year and in earlier years, with its first day, its number of
  visits and one small picture of it, and the names of the birds still to find. This includes birds from before the
  portal was set up.
* **What goes with the book:** the birds' cards (visit numbers, usual hour, fun facts and your note on the bird), the
  station's list of species, the site's name, and the outdoor temperature if the station shows one. Also small copies of
  the other pictures the station keeps of the visits that are on the portal, so that viewers can choose a bird's picture.
* **What isn't:** camera serials, Vicohome accounts, other Home Assistant or MQTT details, the feeder's location, visits marked Empty, and the
  clip's **sound**, since people talk near feeders. `UNSUB_PORTAL_SOUND=true` on the station sends it.
* **Every page, picture and clip needs a login.** Search engines are told to stay away.

Two containers run: `web` (Caddy with the Coraza web application firewall and the OWASP Core Rule Set) and `portal`
(the site, which can't reach the internet itself). They need about 150 MB of memory, and disk space for the clips.

## Set it up

About an hour, most of it waiting for DNS. The order matters: each step needs the one before it.

1. [What you need](#1-what-you-need)
2. [The address](#2-the-address)
3. [The portal](#3-the-portal)
4. [The web server in front](#4-the-web-server-in-front)
5. [Check it from outside](#5-check-it-from-outside)
6. [You, as the admin](#6-you-as-the-admin)
7. [The station](#7-the-station)
8. [The viewers](#8-the-viewers)
9. [The firewall](#9-the-firewall)

`birds.example.org` stands for your own address everywhere below.

### 1. What you need

* **A server** with a public IPv4 address, 1 GB of free memory and about 25 GB of free disk (clips take up to
  `PORTAL_MAX_GB`, 20 by default). A small rented one is enough, amd64 or arm64. Other sites can already run on it.
* **Docker with Compose 2.24 or newer**: `docker compose version`.
* **A domain** you can add a subdomain to.
* **A station** that already works at home, on Docker or as the Home Assistant add-on.

Look at what the server runs before adding to it:

```sh
sudo ss -ltnp | grep -E ':(80|443|8096) '      # which program has the web ports, and is 8096 free?
docker ps                                       # docker-proxy above: the web server runs in Docker
free -h; df -h /
```

If 8096 is taken, set another `PORTAL_PORT` in step 3.

### 2. The address

Where the domain's DNS is managed, add an **`A`** record for the subdomain with the server's IPv4 address.

* Add an `AAAA` record only if the web server also answers for this site on IPv6. Otherwise IPv6 visitors land on
  another site.
* **If the DNS service offers to proxy the traffic (Cloudflare's orange cloud), turn that off** for this record: "DNS
  only". With the proxy on, pages can redirect to themselves forever, the proxy sees the pictures and passwords, and the
  sign-in limits take all visitors for a few.

Wait until `getent hosts birds.example.org` on the server shows its own address.

### 3. The portal

On the server, download the four settings files and fill in `.env`:

```sh
mkdir birdportal && cd birdportal
from=https://raw.githubusercontent.com/jbuck2005/unsubscribird/main/portal
for f in compose.yaml compose.shared-network.yaml compose.own-https.yaml .env.example; do curl -fsSLO "$from/$f"; done
cp .env.example .env && chmod 600 .env
nano .env
```

| In `.env` | |
|---|---|
| `PORTAL_ADDRESS` | your address, without `https://` |
| `PORTAL_TAG` | `latest` is the portal's newest release. `edge` has every change before it is released |
| `COMPOSE_FILE`, `PORTAL_NETWORK` | only if step 4 says so for your web server |

Before the portal's first release (0.1.0), or to try changes early, put `edge` in place of `main` in the second line
above, and set `PORTAL_TAG=edge`.

Then start it:

```sh
docker compose up -d --wait
docker compose ps
```

This downloads two ready-made images, `ghcr.io/jbuck2005/unsubscribird-portal` and `unsubscribird-portal-web`; nothing
is built on the server. `portal` should now be healthy and `web` running. Only the server itself can reach them so far.

### 4. The web server in front

It keeps the certificate, as for your other sites. Pick the one that fits.

<details><summary><b>nginx</b> on the server itself, with certbot</summary>

Give the site a file of its own. nginx answers unknown addresses with the first file by name (unless a site is marked
`default_server`), so choose a name that sorts after your other sites.

```sh
sudo tee /etc/nginx/sites-available/portal-birds >/dev/null <<'EOF'
server {
    listen 80;
    server_name birds.example.org;
    client_max_body_size 110m;             # a little more than PORTAL_MAX_CLIP_MB
    location / {
        proxy_pass http://127.0.0.1:8096;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_request_buffering off;
    }
}
EOF
sudo ln -s ../sites-available/portal-birds /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d birds.example.org --redirect
```

If `nginx -t` finds a problem, nothing is reloaded and the other sites go on as they were. certbot adds the `443` lines
and the redirect from http to the same file. Leave nginx's own ModSecurity off for this site, if you use it: its upload
limit is smaller than the clips, and the portal has a firewall of its own.
</details>

<details><summary><b>Caddy</b> on the server itself</summary>

```
birds.example.org {
    reverse_proxy 127.0.0.1:8096
}
```
</details>

<details><summary><b>Nginx Proxy Manager, Traefik</b> or another one that runs in Docker</summary>

A container can't reach the server's `127.0.0.1`, so the portal joins the web server's Docker network instead. In
`.env`, with the network's name from `docker network ls`:

```sh
COMPOSE_FILE=compose.yaml:compose.shared-network.yaml
PORTAL_NETWORK=proxy
```

Then `docker compose up -d`, and send the subdomain to `http://birdportal:8080`. In Nginx Proxy Manager that is a new
proxy host with the forward host `birdportal` and port `8080`. Request a certificate, turn on **Force SSL**, and put
`client_max_body_size 110m;` under **Advanced**.
</details>

<details><summary><b>None</b>: nothing else uses ports 80 and 443</summary>

Set `COMPOSE_FILE=compose.yaml:compose.own-https.yaml` in `.env` and run `docker compose up -d`. The portal gets and
renews its own certificate. Ports 80 and 443 have to be open in the server's firewall.
</details>

### 5. Check it from outside

From another computer:

```sh
curl -s -o /dev/null -w '%{http_code}\n' https://birds.example.org/login      # 200
curl -s -o /dev/null -w '%{http_code}\n' https://birds.example.org/api/day    # 401: a login is needed
```

Open the address on a phone with Wi-Fi off too, and see that the server's other sites still work. If something is
wrong, look under [When it doesn't work](#when-it-doesnt-work).

### 6. You, as the admin

On the server, in the `birdportal` folder:

```sh
docker compose exec portal python -m birdportal admin "Your name"
```

This prints an invitation with a temporary login. Open its link and choose your own username and password. Then turn on
two-step login under **Account**, with any authenticator app, and keep the recovery codes: they are shown only once.
**People** now appears next to **Account**.

If you made yourself an ordinary login before, the same command with the same name makes that one the admin.

### 7. The station

**Make its key** on the server:

```sh
docker compose exec portal python -m birdportal key
```

It prints two lines, `UNSUB_PORTAL_URL=...` and `UNSUB_PORTAL_KEY=...`. The key is a password: don't put it in a chat
or an issue. Running the command again makes a new key, and **the old one stops working at once**.

**Give it to the station:**

* **Docker:** put both lines in the station's `deploy/.env`, in place of the empty ones, and start it again with the
  same `up -d` command as always. (`docker compose restart` doesn't read `.env` again.)
* **Home Assistant add-on:** paste the address and the key into **Portal address** and **Portal key** in its
  configuration, without the names in front, then save and restart it.

<details><summary>From Windows, without pasting the key anywhere</summary>

Pasting into a terminal can add line breaks or lose characters. Copy both lines whole, names included, and run this in
PowerShell, with your own login, computer and folder:

```powershell
Get-Clipboard | ssh you@station "(echo; tr -d '\r' | grep ^UNSUB_PORTAL_) >> unsubscribird/deploy/.env"
Set-Clipboard " "
```

The lines go to the end of the file, where they win over the empty ones above them. The key doesn't end up in
PowerShell's history.
</details>

The station's Status page now has a **Portal** line, which should say **connected**. Visits from the last 30 days that
have a bird's name are sent first, then each new one within a minute or so of being named. Later corrections and
removals follow by themselves. A visit without a name isn't sent, so to test the connection, name one in Review.

**Several feeders, but only one for these viewers?** A station sends the named visits of all its feeders. Run a
[second station](../README.md#two-stations) at home that collects only this feeder, and give the key to that one.
Remember to set `UNSUB_FEEDERS` on the first station too. A portal takes one station: a second key replaces the first.

### 8. The viewers

Under **People**, type your password, then a name and, if you like, an email address. The portal writes the invitation,
and a button opens it in your own email app, ready to send. The portal can't send email itself and needs no mail
password. Messages and other apps work too: use **Copy** or **Share another way**.

The link fills in a temporary username and password. They work once, for 7 days, and open nothing but a page where the
viewer has to choose a username and a strong password of their own. Whoever opens the link first can do that, so don't
try it yourself, and ask whether it worked. The email address isn't stored.

A device stays signed in until it hasn't been used for 90 days.

### 9. The firewall

It starts by only writing down what it would block. After a few days of normal use, look at `docker compose logs web`.
If nothing of your own shows up there, set `PORTAL_WAF=On` in `.env` and run `docker compose up -d`. This should then
answer 403:

```sh
curl -s -o /dev/null -w '%{http_code}\n' 'https://birds.example.org/login?x=%3Cscript%3Ealert(1)%3C/script%3E'
```

## When it doesn't work

| What you see | Why, and what to do |
|---|---|
| "Too many redirects" | The DNS service's proxy is on. Set the record to DNS only (step 2), wait a few minutes, and try a private window: browsers remember redirects |
| It times out from one place and works from another | Something on the way blocks it, often a **VPN**: some hosting companies don't answer VPN addresses. Try a phone with Wi-Fi off, and leave the portal's address out of the VPN |
| Another site shows up | The web server has no entry for this address, or an `AAAA` record points to a server that doesn't answer for it on IPv6 |
| 502 | The web server can't reach the portal: `docker compose ps`, and the port or network in step 4 |
| 421 | `PORTAL_ADDRESS` isn't the address in the browser, or the web server doesn't pass on `Host` |
| `not found` while downloading | There is no image with that `PORTAL_TAG`. What is already running stays as it is |
| No **People** link | Your login isn't an admin (step 6), or its two-step login is off |
| The station has no **Portal** line on Status | The two lines aren't in its `.env`, or it wasn't started again with `up -d` |
| "the portal refused the key" | A newer key was made. Make one more and give it to the station |
| Pictures arrive, but no clips | The web server's upload limit is smaller than the clips (`client_max_body_size` in nginx), or they are longer than `PORTAL_MAX_CLIP_MB` |
| Connected, but the page is empty | No visit has a bird's name yet. Name one in Review |

## What viewers can do

* **📖 opens the collection book**, the same one as on the station: a sticker for every bird found this year, blanks for
  the ones still to find, and the years before. A sticker opens the bird's first visit on the portal, if it is there. The
  📖 appears once the station has sent the book, which takes a station of version 0.32.0 or newer.
* **🖼 chooses a bird's picture**, in the book and on the bird's card, from the pictures of its visits on the portal. It
  counts for everybody and on the station too, which cuts the bird out of it within a minute or so. **Automatic** lets
  the station pick again. Pictures of visits that aren't on the portal can only be chosen on the station.
* **🃏 Card** beside a clip shows the bird's card, as on the station.
* **Sort and filter** a day by time, bird and feeder. ☀️/🌙 switches between light and dark; without a choice the page
  follows the device.
* **Two-step login**, under **Account**, with any authenticator app (TOTP). Signing in on a new device then takes a code
  from the app after the password. Eight recovery codes help when the phone is lost. Only an admin has to use it.
  Viewers can change their password there too.
* **Wrong bird?** marks the visit on the station's Review page, with their note.
* **🚫 Flag for removal** hides a visit from everybody at once, for example when a person is in the picture. Its picture
  and clip are deleted from the portal. The station keeps its own copy, hides it on its pages without a login too, and
  shows it first on its Review page, with the viewer's note. There, **Keep it off** makes it final and **Show it again**
  sends it back. That needs a station newer than 0.32.0; with an older one the visit stays off the portal and nobody is asked.

## Looking after it

In the `birdportal` folder on the server (`...` stands for `docker compose exec portal python -m birdportal`):

| To | |
|---|---|
| Update | see below |
| See which version it is | the end of the People page, or `... version` |
| See who has a login | the People page, or `... viewers` |
| Invite without the page | `... invite "Robin"` prints an invitation |
| Reset a forgotten password | invite them again with the same name; once used, it signs out their other devices. For an admin, `... invite` |
| Help with a lost phone and no recovery codes | `... no-two-step "Robin"`, once you are sure it is them |
| Sign out a lost phone | `... signout "Robin"` |
| Remove a login | `... remove "Robin"` |
| Replace the station's key | `... key`; the old one stops working |
| Delete all visits, pictures and clips, and start the collection book again | `... erase --yes` |
| Stop it and keep everything | `docker compose down` |
| Remove everything, logins too | `docker compose down --volumes`, which can't be undone |

Visits are deleted after `PORTAL_KEEP_DAYS` (365), and the oldest first past `PORTAL_MAX_GB` (20).
The other pictures to choose from go with their visit. The collection book keeps its one picture per bird and year longer. Removing the visit takes its picture out
of the book at once, and the visit no longer counts there.

### Updating

The portal has a version of its own, apart from the station's, so either can be updated without the other. What changed
is in the [changelog](CHANGELOG.md); a version that needs a newer station says so there.

Nothing updates by itself. Make a backup first, then:

```sh
docker compose pull && docker compose up -d --wait
```

Now and then a release also changes the files from step 3. Nothing of yours is in them, only in `.env`, so download
them again with the same lines (leave out the `cp`), and compare `.env.example` with your `.env`.

To go back, set `PORTAL_TAG` to the earlier version and run `docker compose up -d`.

### Backup

```sh
(umask 077; docker compose exec -T portal python -m birdportal backup > "birdportal-$(date +%F).backup")
```

This holds the logins, the station's key and which visits were removed, without visits, pictures or clips. Passwords and
the key are in it only as hashes, but the secrets behind two-step login are readable, so keep it as private as `.env`,
and copy it off the server together with `.env`.

To put it back, here or on a new server after step 3:

```sh
docker compose exec -T portal python -m birdportal restore --yes < birdportal-2026-01-31.backup
```

It **replaces everything in the portal**, visits too. The station then sends the last 30 days again. Everybody has to
sign in again, and open invitations have to be made again.

### From a built portal to the ready-made images

A portal set up from a checkout of the repository, with `docker compose up -d --build`, can switch and keeps its
visits, logins and key: they are in a Docker volume that both use. In its `portal` folder:

```sh
git pull
echo 'PORTAL_TAG=latest' >> .env        # or edge, if the checkout is on that branch
docker compose pull
(umask 077; docker compose run --rm --no-deps -T portal python -m birdportal backup > ../../before-images.backup)
docker compose up -d --wait
docker compose exec portal python -m birdportal viewers
```

If `pull` fails, the portal keeps running as it was. To go back to the built images, which are still on the server, add
`:compose.build.yaml` to `COMPOSE_FILE` in `.env` and run `docker compose up -d`. The checkout can stay, or copy its
`.env` to a folder made as in step 3 and start it there: the name `birdportal` in `compose.yaml` ties it to the same
volume, not the folder.

### Building it yourself

In a checkout, set `COMPOSE_FILE=compose.yaml:compose.build.yaml` in `portal/.env` and run
`docker compose up -d --build`.

## Good to know

* Whoever controls the server can see what is on it, including the provider. Files aren't encrypted on its disk.
* Wrong passwords are limited per visitor and per name, and wrong codes per viewer. The limit per visitor needs the
  `X-Forwarded-For` line of the nginx example above; Caddy, Traefik and Nginx Proxy Manager send it by themselves.
  A device somebody signed in on before is remembered for a year, with a cookie that opens nothing, and has its own
  count of wrong passwords for that username. On a new device, a viewer may have to wait an hour after many wrong tries
  with their username.
* A visit that the station takes back (relabelled Person or Empty, or excluded) goes from the portal on the station's
  next pass, within a minute or so, together with its picture in the collection book.
* An admin types their password to open the People page, which closes after 15 minutes. Admins can only be made, reset
  and removed on the server.
* A viewer can flag at most 20 visits an hour for removal, and choose 60 pictures.
* The site has the station's name, on the sign-in page too. Set `PORTAL_NAME` in `.env` for another one.
* The firewall is a second line of defence. Keeping the server and this portal up to date matters more.
