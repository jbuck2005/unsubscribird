"""Sends an invite by email. Only the short-lived `invite` container does this (compose.yaml): the site itself can't
reach the internet. The address is used once and kept nowhere."""

from __future__ import annotations

import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from .config import Settings

ADDRESS = re.compile(r"[^\s@<>,;:\"()\[\]\\]+@[^\s@<>,;:\"()\[\]\\]+\.[^\s@<>,;:\"()\[\]\\]+")
TEXT = """Hello {person},

You're invited to {site}, a private page with the birds that visit a feeder.

  1. Open       {url}/login
  2. Username   {login}
  3. Password   {password}

Both are temporary and work once, until {until}.
When you sign in, you choose a username and a strong password of your own.
You can also turn on two-step login there.

If you didn't expect this email, you can ignore it.
"""


class NotSent(Exception):
    """Why, in words for whoever runs the portal. Never holds the message."""


def problem(s: Settings, to: str) -> str | None:
    """Why an invite can't be emailed, or None."""
    if not s.smtp_host or not s.mail_from:
        return "Email isn't set up. Fill in the PORTAL_SMTP_ lines in .env (portal/README.md)."
    if not ADDRESS.fullmatch(s.mail_from):
        return "PORTAL_SMTP_FROM isn't an email address."
    return None if ADDRESS.fullmatch(to) else "That isn't an email address."


def message(s: Settings, to: str, person: str, login: str, password: str, until: str) -> EmailMessage:
    m = EmailMessage()
    m["Subject"] = f"Your invitation to {s.name}"
    m["From"] = formataddr((s.name, s.mail_from))
    m["To"] = to
    m["Date"] = formatdate()
    m["Message-ID"] = make_msgid(domain=s.mail_from.rsplit("@", 1)[1])
    m["Auto-Submitted"] = "auto-generated"
    m.set_content(TEXT.format(person=person, site=s.name, url=s.url, login=login, password=password, until=until))
    return m


def send(s: Settings, m: EmailMessage) -> None:
    """Over TLS with a checked certificate, always: port 465 starts with it, any other port has to offer STARTTLS."""
    tls = ssl.create_default_context()
    try:
        if s.smtp_port == 465:
            server = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=30, context=tls)
        else:
            server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30)
        with server:
            if s.smtp_port != 465:
                server.starttls(context=tls)
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_password)
            server.send_message(m)
    except smtplib.SMTPAuthenticationError:
        raise NotSent("The mail server refused the username or password.") from None
    except smtplib.SMTPRecipientsRefused:
        raise NotSent("The mail server refused that address.") from None
    except (smtplib.SMTPException, OSError) as err:
        raise NotSent(f"The mail server couldn't be used ({type(err).__name__}).") from None
