# The bird portal

A small private site that shows one station's birds to the people you invite: a phone-friendly page per day with the
pictures and clips, and a list of all birds so far. It runs on a rented server; the station, the bridge and the
cameras stay at home.

* **Only outgoing connections from home.** The station sends finished visits over HTTPS and collects what viewers
  reported. Nothing connects to the home, so no ports are opened there.
* **What is sent:** named bird visits, as the station's own public page would show them: species, time, one picture
  (made smaller, without its metadata) and the clip. If the station has several feeders, their names too.
* **What isn't:** camera serials, Vicohome accounts, Home Assistant or MQTT details, visits marked Empty, and the
  clip's **sound**, since people talk near feeders. `UNSUB_PORTAL_SOUND=true` on the station sends it.
* **Every page, picture and clip needs a login.** Search engines are told to stay away.

Two containers run: `web` (Caddy with the Coraza web application firewall and the OWASP Core Rule Set) and `portal`
(the site, which can't reach the internet itself). They need about 150 MB of memory, and disk space for the clips.

## Set it up

You need a server with Docker (Compose 2.24 or newer) and a web address for the portal, such as a subdomain.

**1. The address.** Add a DNS record for the subdomain that points to the server: `A` for its IPv4 address, and
`AAAA` only if the server's web server also answers on IPv6.

**2. The portal.** On the server:

```sh
git clone https://github.com/jbuck2005/unsubscribird
cd unsubscribird/portal
cp .env.example .env          # set PORTAL_ADDRESS, and COMPOSE_FILE if one of the cases below is yours
docker compose up -d --build
```

**3. The web server in front.** Pick the one that fits. It keeps the certificate, as for your other sites.

<details><summary><b>nginx</b> on the server itself</summary>

```nginx
server {
    listen 443 ssl;
    server_name birds.example.org;
    # ssl_certificate and ssl_certificate_key as for your other sites (certbot --nginx adds them)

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
```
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
proxy host with the forward host `birdportal` and port `8080`.
</details>

<details><summary><b>None</b>: nothing else uses ports 80 and 443</summary>

Set `COMPOSE_FILE=compose.yaml:compose.own-https.yaml` in `.env` and run `docker compose up -d`. The portal gets and
renews its own certificate.
</details>

**4. The station.** Make its key, and put the two lines it prints in the station's `.env` (`deploy/.env`), or in the
add-on's settings:

```sh
docker compose exec portal python -m birdportal key
```

Restart the station. Its Status page then has a **Portal** card. The last 30 days are sent first, then each visit
within a minute or so of being named. Later corrections and removals follow by themselves.

**5. You, as the admin.** On the server:

```sh
docker compose exec portal python -m birdportal admin "Your name"
```

This prints an invitation with a temporary login. Open its link, choose your own username and password, and turn on
two-step login (any authenticator app), which an admin needs. **People** then appears next to **Account**.

**6. The viewers.** Under **People**, type a name and, if you like, an email address. The portal writes the invitation,
and a button opens it in your own email app, ready to send. The portal can't send email itself and needs no mail
password. Messages and other apps work too: use **Copy** or **Share another way**.

The link fills in a temporary username and password. They work once, for 7 days, and open nothing but a page where the
viewer has to choose a username and a strong password of their own. Whoever opens the link first can do that, so ask
whether it worked. The email address isn't stored.

A device stays signed in until it hasn't been used for 90 days.

**7. The firewall.** It starts by only writing down what it would block. After a few days of normal use, look at
`docker compose logs web`. If nothing of your own shows up there, set `PORTAL_WAF=On` in `.env` and run
`docker compose up -d`.

## What viewers can do

* **Two-step login**, under **Account**, with any authenticator app (TOTP). Signing in on a new device then takes a code
  from the app after the password. Eight recovery codes help when the phone is lost. Only an admin has to use it.
  Viewers can change their password there too.
* **Wrong bird?** marks the visit on the station's Review page, with their note.
* **Remove** deletes a visit from the portal for everybody, for example when a person is in the picture. The station
  keeps its own copy and doesn't send that visit again.

## Looking after it

| To | In the `portal` folder on the server |
|---|---|
| Update | `git pull && docker compose build --pull && docker compose up -d` |
| See who has a login | the People page, or `docker compose exec portal python -m birdportal viewers` |
| Invite without the page | `… python -m birdportal invite "Robin"` prints an invitation |
| Reset a forgotten password | invite them again with the same name; once used, it signs out their other devices. For an admin, `… python -m birdportal invite` |
| Help with a lost phone and no recovery codes | `… python -m birdportal no-two-step "Robin"`, once you are sure it is them |
| Sign out a lost phone | `… python -m birdportal signout "Robin"` |
| Remove a login | `… python -m birdportal remove "Robin"` |
| Replace the station's key | `… python -m birdportal key`; the old one stops working |
| Delete all visits, pictures and clips | `… python -m birdportal erase --yes` |
| Remove everything, logins too | `docker compose down --volumes` |

Visits are deleted after `PORTAL_KEEP_DAYS` (365), and the oldest first past `PORTAL_MAX_GB` (20). No backup is
needed for the birds, since the station has its own copy; after a loss, make a new key and invites, and the last 30
days are sent again.

## Good to know

* Whoever controls the server can see what is on it, including the provider. Files aren't encrypted on its disk.
* Wrong passwords are limited per visitor and per name, and wrong codes per viewer. The limit per visitor needs the
  `X-Forwarded-For` line of the nginx example above; Caddy, Traefik and Nginx Proxy Manager send it by themselves.
* An admin types their password to open the People page, which closes after 15 minutes. Admins can only be made, reset
  and removed on the server.
* A viewer can remove at most 20 visits an hour.
* With Cloudflare, set the address to **DNS only**. Through its proxy, Cloudflare sees the pictures and passwords, the
  limits count all visitors as a few, and pages can redirect to themselves (its "Flexible" mode).
* The firewall is a second line of defence. Keeping the server and this portal up to date matters more.
