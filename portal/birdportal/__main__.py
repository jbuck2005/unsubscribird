"""Commands for whoever runs the portal:  docker compose exec portal python -m birdportal <command>

  key                  make the key the home station uploads with (an earlier one stops working)
  admin "Name"         let Name invite and manage the others on the portal's People page; makes their login if needed
  invite "Name"        make a temporary login for Name, who then chooses their own; also for a forgotten password
  viewers              list who has a login, and open invites
  signout "Name"       sign Name out on every device
  no-two-step "Name"   turn Name's two-step login off, for a lost phone without recovery codes
  remove "Name"        remove Name's login
  erase --yes          delete every visit, picture and clip, and start the collection book again
  backup > file        the logins and the station's key as a file (use exec -T). Keep it private
  restore --yes < file put a backup in place of everything here (use exec -T); the station then sends its visits again
  version              which version of the portal this is

Name is what you called them in the invite.
"""

from __future__ import annotations

import sys

from . import invitation, version_label
from .config import settings
from .store import Store


def main(args: list[str]) -> int:
    if args == ["version"]:
        print(version_label)
        return 0
    store = Store(settings.data, settings.keep_days, settings.max_bytes)
    name = " ".join(args[1].split())[:40] if len(args) == 2 else ""
    match args[:1]:
        case ["key"] if len(args) == 1:
            print("Put these in the home station's settings. The key is shown only now:\n")
            print(f"UNSUB_PORTAL_URL={settings.url}\nUNSUB_PORTAL_KEY={store.new_station_key()}")
        case ["admin"] if name and store.make_admin(name):
            print(f"{name} is an admin now. The People page is next to Account; it needs two-step login.")
        case ["admin" | "invite" as what] if name:
            login, password = store.invite(name, admin=what == "admin")
            print(f"Send this to {name} in a way only they can read, or use it yourself:\n")
            print(invitation.text(settings, store.site(settings.name), name, login, password))
        case ["viewers"]:
            for r in store.people():
                print(f"{r['person']}: username {r['name']}, signed in on {r['devices']} device(s), "
                      f"two-step login {'on' if r['two_step'] else 'off'}{', admin' if r['admin'] else ''}")
            for r in store.open_invites():
                print(f"{r['person']}: invited, not used yet")
        case ["signout"] if name:
            print(f"Signed out on {store.sign_out_everywhere(name)} device(s)")
        case ["no-two-step"] if name:
            viewer = store.viewer(name)
            if viewer:
                store.turn_off_totp(viewer)
            print("Two-step login is off" if viewer else "No such viewer")
        case ["remove"] if name:
            print("Removed" if store.remove_viewer(name) else "No such viewer")
        case ["erase"] if args[1:] == ["--yes"]:
            store.erase()
            print("Every visit, picture and clip is deleted")
        case ["backup"] if len(args) == 1 and not sys.stdout.isatty():
            sys.stdout.buffer.write(store.backup())
        case ["restore"] if args[1:] == ["--yes"]:
            try:
                print(f"Restored, with {store.restore(sys.stdin.buffer.read())} login(s). Everybody has to sign in again")
            except ValueError as why:
                print(f"{why}. Nothing was changed")
                return 1
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
