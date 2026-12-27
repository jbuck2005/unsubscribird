"""The message an invitation is sent with. The admin sends it from their own email or messages: the portal can't."""

from __future__ import annotations

import time
from urllib.parse import quote

from .config import Settings
from .store import INVITE_S

TEXT = """Hello {person},

You're invited to {site}, a private page with the birds that visit a feeder.

Open this link and press Sign in:
{url}/login#{login}.{password}

If it doesn't fill in the form by itself:
Username: {login}
Password: {password}

Both are temporary and work once, until {until}. When you sign in, you choose a username and a strong password of your own.
"""


def until() -> str:
    return time.strftime("%B %d, %Y", time.localtime(time.time() + INVITE_S)).replace(" 0", " ")


def text(s: Settings, site: str, person: str, login: str, password: str) -> str:
    # What follows the # stays in the browser: it isn't sent to a server, nor to the preview of a chat app.
    return TEXT.format(person=person, site=site, url=s.url, login=login, password=password, until=until())


def mailto(site: str, to: str, body: str) -> str:
    """Opens the admin's own email app with everything filled in."""
    body = body.replace("\n", "\r\n")
    return f"mailto:{quote(to, safe='@')}?subject={quote(f'Your invitation to {site}', safe='')}&body={quote(body, safe='')}"
