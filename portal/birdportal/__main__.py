"""Commands for whoever runs the portal:  docker compose exec portal python -m birdportal <command>

  key                  make the key the home station uploads with (an earlier one stops working)
  invite "Name"        make a temporary login for Name, who then chooses their own; also for a forgotten password
  viewers              list who has a login, and open invites
  signout "Name"       sign Name out on every device
  no-two-step "Name"   turn Name's two-step login off, for a lost phone without recovery codes
  remove "Name"        remove Name's login
  erase --yes          delete every visit, picture and clip

Name is what you called them in the invite. To email the invite:

  docker compose run --rm invite "Name" name@example.org
"""

from __future__ import annotations

import sys
import time

from . import mail
from .config import settings
from .store import INVITE_S, Store


def invite(store: Store, person: str, to: str | None) -> int:
    if to is not None and (why := mail.problem(settings, to)):
        print(why)
        return 1
    login, password = store.invite(person)
    until = time.strftime("%B %d, %Y", time.localtime(time.time() + INVITE_S)).replace(" 0", " ")
    if to is None:
        print(f"Send this to {person} in a way only they can read. It works once, until {until}:\n\n"
              f"{settings.url}/login\nUsername: {login}\nPassword: {password}")
        return 0
    try:
        mail.send(settings, mail.message(settings, to, person, login, password, until))
    except mail.NotSent as why:
        store.withdraw(login)
        print(f"Not sent, and the invite is withdrawn. {why}")
        return 1
    print(f"Sent. {person}'s temporary login works once, until {until}.")
    return 0


def main(args: list[str]) -> int:
    store = Store(settings.data, settings.keep_days, settings.max_bytes)
    name = " ".join(args[1].split())[:40] if len(args) >= 2 else ""
    if len(args) > (3 if args[:1] == ["invite"] else 2):
        args = []
    match args[:1]:
        case ["key"]:
            print("Put these in the home station's settings. The key is shown only now:\n")
            print(f"UNSUB_PORTAL_URL={settings.url}\nUNSUB_PORTAL_KEY={store.new_station_key()}")
        case ["invite"] if name:
            return invite(store, name, args[2].strip() if len(args) == 3 else None)
        case ["viewers"]:
            for r in store.all("""SELECT person, name, totp, (SELECT COUNT(*) FROM sessions s WHERE s.viewer=v.id) n
                                  FROM viewers v ORDER BY person"""):
                print(f"{r['person']}: username {r['name']}, signed in on {r['n']} device(s), "
                      f"two-step login {'on' if r['totp'] else 'off'}")
            for r in store.all("SELECT person FROM invites WHERE expires > unixepoch() ORDER BY person"):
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
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
