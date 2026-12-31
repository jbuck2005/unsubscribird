# Portal changelog

The bird portal's own versions, apart from the station's ([`addon/CHANGELOG.md`](../addon/CHANGELOG.md)). The readable
story of each is in [`RELEASES.md`](RELEASES.md).

## Unreleased

* **🚫 Flag for removal** takes the place of Remove. The visit is still hidden from everybody at once and its files are
  deleted here, but now the viewer can say why, and whoever runs the station decides on its Review page whether it stays
  off or comes back. The Review part needs a station newer than 0.32.0.
  The firewall doesn't look for attacks in that note, so words that resemble code don't stop a flag, and the page says
  so when a flag was refused and the visit is still up.

## 0.1.0

The first version. It needs a station of version 0.32.0 or newer.

* **A page per day** with each visit's picture and clip, and a list of all birds so far. Every page, picture and clip
  needs a login.
* **The collection book** (📖), as on the station: a sticker for every bird found this year and before, and blanks for the
  ones still to find.
* **🖼 Choose a bird's picture** from the portal, in the book or on the bird's card. It counts on the station too.
* **The station's own page, on the portal:** the birds' cards, sort buttons, filters by bird and feeder, colour dots,
  "Learn about" links, the number of visits, the outdoor temperature, a light/dark button and the station's name.
  "Wrong bird?" suggests bird names while typing.
* **Only outgoing connections from home.** The station sends named visits over HTTPS, clips without sound unless
  `UNSUB_PORTAL_SOUND=true`, and collects what viewers reported.
* **Wrong bird?** marks a visit on the station's Review page. **Remove** deletes it from the portal for everybody.
* **Invitations.** An admin invites people from the People page. A temporary login works once, for 7 days, and only leads
  to choosing a username and password.
* **Wrong passwords are limited** per visitor and per username. A device you signed in on before keeps a count of
  its own, so other people's wrong tries with your username don't keep you out there.
* **Two-step login** with any authenticator app, and recovery codes. Admins have to use it.
  Password managers that keep the codes, such as Bitwarden, can fill them in,
  and know whose password it is when it is changed or asked for again.
* **A firewall in front** (Caddy with Coraza and the OWASP Core Rule Set). It starts by only logging what it would block.
* **Ready-made images** for amd64 and arm64: `unsubscribird-portal` and `unsubscribird-portal-web`.
* **Backup and restore** of the logins and the station's key.
* **A version of its own**, at the end of the People page and from `python -m birdportal version`.
