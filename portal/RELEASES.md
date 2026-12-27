# Portal release log

The story behind each version of the bird portal. Each is the code tagged `portal-v<version>` on `main`, built into the
images `ghcr.io/jbuck2005/unsubscribird-portal` and `unsubscribird-portal-web`. The short form is in
[`CHANGELOG.md`](CHANGELOG.md), and the steps of a release are in the main README's "Releasing the portal".

---

## 0.1.0

The first release of the bird portal: a small private site on a rented server that shows one station's birds to the
people you invite, while the station and the cameras stay at home. It needs a station of version 0.32.0 or newer. The
[setup guide](https://github.com/jbuck2005/unsubscribird/blob/main/portal/README.md) goes from an empty server to the
first viewer.

**What it does**

- **The birds of each day**, with pictures and clips, made for phones, and a list of all birds so far.
- **The collection book**, as on the station: a sticker for every bird found, and blanks for the ones still to find.
- **The birds' cards**, with their numbers and fun facts. Viewers can choose a bird's picture, for the station too.
- **Private by design.** Every page, picture and clip needs a login. The station only makes outgoing connections, and
  sends named bird visits and the collection book, without camera details. Clips go without sound unless you turn it
  on.
- **Invitations from the site.** An admin invites people from the People page, and each viewer chooses their own
  username and password. Two-step login is there for everybody, and admins have to use it.
- **Limits on wrong passwords,** for each visitor and each username. A device you signed in on before has a count of its
  own, so somebody else's wrong tries don't lock you out there.
- **Viewers can help.** "Wrong bird?" sends a visit back to the station's Review page, and Remove deletes one from the
  portal.
- **A firewall in front**, ready-made images for amd64 and arm64, and a backup of the logins.

**Seen working**

The portal has run on a real server behind an existing web server, with visits and a collection book from a real
feeder. Bitwarden fills in the sign-in code there.

**Not yet proven**

- **Choosing a bird's picture on the portal** has only been tried with made-up visits.
- **The portal's own certificate** (`compose.own-https.yaml`), for a server without another web server, hasn't been
  tried on a real server.
- **Restoring a backup** has only been tried on a test system.
- **Password managers when you change a password.** Bitwarden's extension on the Account and People pages, and
  Chrome's own password manager, haven't been tried.
- **The separate count for your own devices** has only been tested with made-up sign-ins.
- **Safari on an iPhone** hasn't been tried.
- **The arm64 images** are built, but haven't been run on an arm64 server.
- **The firewall in blocking mode** has only been tested with made-up visits. It starts in logging mode: follow the
  guide before turning blocking on.
