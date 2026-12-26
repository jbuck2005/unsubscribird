"""Commands for whoever runs the portal:  docker compose exec portal python -m birdportal <command>

  key                  make the key the home station uploads with (an earlier one stops working)
  invite "Name"        make a one-time link with which Name chooses a password; also for a forgotten one
  viewers              list who has a login, and open invites
  signout "Name"       sign Name out on every device
  remove "Name"        remove Name's login
  erase --yes          delete every visit, picture and clip
"""

from __future__ import annotations

import sys
from urllib.parse import quote

from .config import settings
from .store import Store


def main(args: list[str]) -> int:
    store = Store(settings.data, settings.keep_days, settings.max_bytes)
    name = " ".join(args[1].split())[:40] if len(args) == 2 else ""
    match args[:1]:
        case ["key"]:
            print("Put these in the home station's settings. The key is shown only now:\n")
            print(f"UNSUB_PORTAL_URL={settings.url}\nUNSUB_PORTAL_KEY={store.new_station_key()}")
        case ["invite"] if name:
            print(f"Send this link to {name}. It works once, for 7 days:\n\n{settings.url}/invite#{store.invite(name)}.{quote(name, safe='')}")
        case ["viewers"]:
            for r in store.all("""SELECT name, (SELECT COUNT(*) FROM sessions s WHERE s.viewer=v.id) n
                                  FROM viewers v ORDER BY name"""):
                print(f"{r['name']}: signed in on {r['n']} device(s)")
            for r in store.all("SELECT name FROM invites WHERE expires > unixepoch() ORDER BY name"):
                print(f"{r['name']}: invited, not used yet")
        case ["signout"] if name:
            print(f"Signed out on {store.sign_out_everywhere(name)} device(s)")
        case ["remove"] if name:
            print("Removed" if store.remove_viewer(name) else "No such viewer")
        case ["erase"] if args[1:] == ["--yes"]:
            store.erase()
            print("Every visit, picture and clip is deleted")
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
