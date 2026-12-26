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

**5. The viewers.** One link per person:

```sh
docker compose exec portal python -m birdportal invite "Robin"
```

The link works once, for 7 days, and lets them choose a password. Their device then stays signed in. Send it in a way
only they can read: whoever opens it first gets the login.

**6. The firewall.** It starts by only writing down what it would block. After a few days of normal use, look at
`docker compose logs web`. If nothing of your own shows up there, set `PORTAL_WAF=On` in `.env` and run
`docker compose up -d`.

## What viewers can do

* **Wrong bird?** marks the visit on the station's Review page, with their note.
* **Remove** deletes a visit from the portal for everybody, for example when a person is in the picture. The station
  keeps its own copy and doesn't send that visit again.

## Looking after it

| To | In the `portal` folder on the server |
|---|---|
| Update | `git pull && docker compose build --pull && docker compose up -d` |
| See who has a login | `docker compose exec portal python -m birdportal viewers` |
| Reset a forgotten password | make a new invite with the same name; it signs out their other devices |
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
* There is no second login step (such as a code from an app). Wrong passwords are limited per visitor and per name.
* If the site is behind a service such as Cloudflare, set up your web server to restore visitors' real addresses.
  Otherwise the limits count all visitors as a few.
* The firewall is a second line of defence. Keeping the server and this portal up to date matters more.
