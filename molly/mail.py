"""Reading recent school email, from Outlook (classic) on this computer or from an IMAP mailbox.

Nothing is sent, moved, deleted or marked as read. Only mail from the school is kept, as its subject,
sender and first lines, on this computer.
"""
from __future__ import annotations

import html
import imaplib
import re
import socket
import ssl
import subprocess
import winreg
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from email.utils import parseaddr

from .checks import SourceProblem
from .control import Token

DAYS = 14
MOST = 300  # messages looked at in one go
LMS = ("blackboard.com", "anthology.com")  # course sites that send on a school's behalf


@dataclass
class Mail:
    id: str
    at: datetime
    sender: str
    address: str
    subject: str
    text: str


def wanted(address: str, domains: list[str]) -> bool:
    domain = address.rpartition("@")[2].lower()
    return any(domain == d or domain.endswith("." + d) for d in [*domains, *LMS])


def domains_for(address: str, extra: str = "") -> list[str]:
    """The school's domains: name@mymail.school.edu.sg also means school.edu.sg."""
    found = [d.strip().lower().lstrip("@") for d in extra.split(",") if d.strip()]
    domain = address.rpartition("@")[2].lower()
    if m := re.search(r"([\w-]+\.(?:edu|ac)(?:\.\w\w)?)$", domain):
        found.append(m[1])
    return sorted(set(found))


def provider(address: str) -> str:
    """microsoft, google or other, from where the address's domain receives its mail."""
    domain = address.rpartition("@")[2]
    if not re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}", domain):
        return "other"
    try:
        said = subprocess.run(["nslookup", "-type=mx", domain], capture_output=True, text=True, timeout=10,
                              creationflags=subprocess.CREATE_NO_WINDOW).stdout.lower()
    except (OSError, subprocess.TimeoutExpired):
        return "other"
    return "microsoft" if "outlook.com" in said else "google" if re.search(r"google(?:mail)?\.com", said) else "other"


def _tidy(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# Outlook
def outlook_ready() -> bool:
    """Outlook (classic) has an account. The new Outlook can't be read by other programs."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Office\16.0\Outlook\Profiles") as key:
            return winreg.QueryInfoKey(key)[0] > 0
    except OSError:
        return False


def outlook(address: str, domains: list[str], token: Token, app=None) -> list[Mail]:
    if app is None:
        if not outlook_ready():
            raise SourceProblem("Outlook (classic) has no account yet. Open it from the Start menu and add your school account. "
                                "The new Outlook can't be read by other programs.")
        import comtypes
        import comtypes.client
        comtypes.CoInitialize()
        try:
            app = comtypes.client.CreateObject("Outlook.Application", dynamic=True)
        except OSError:
            raise SourceProblem("Outlook (classic) didn't open.") from None
    try:
        session = app.GetNamespace("MAPI")
        inbox = None
        for i in range(1, session.Accounts.Count + 1):
            account = session.Accounts.Item(i)
            if address and str(account.SmtpAddress).lower() == address.lower():
                inbox = account.DeliveryStore.GetDefaultFolder(6)
        if inbox is None:
            if address:
                raise SourceProblem(f"Outlook (classic) doesn't have the account {address}.")
            inbox = session.GetDefaultFolder(6)
        since = datetime.now(timezone.utc) - timedelta(days=DAYS)
        rows = inbox.Items.Restrict(f"@SQL=\"urn:schemas:httpmail:datereceived\" >= '{since:%Y/%m/%d %H:%M}'")
        rows.Sort("[ReceivedTime]", True)
        found, row = [], rows.GetFirst()
        for _ in range(MOST):
            if row is None:
                break
            token.check()
            if row.Class == 43:  # an ordinary message
                sender = str(row.SenderEmailAddress or "")
                if str(row.SenderEmailType) == "EX":
                    person = row.Sender.GetExchangeUser()
                    sender = str(person.PrimarySmtpAddress) if person else ""
                if wanted(sender, domains):
                    at = row.ReceivedTime
                    found.append(Mail(str(row.EntryID), datetime(at.year, at.month, at.day, at.hour, at.minute), str(row.SenderName), sender,
                                      _tidy(str(row.Subject or "")), _tidy(str(row.Body or "")[:6000])))
            row = rows.GetNext()
        return found
    except OSError:  # includes COMError
        raise SourceProblem("Outlook (classic) didn't let me read the inbox. Check that it opens and is signed in.") from None


# IMAP
def imap(server: str, address: str, password: str, domains: list[str], token: Token) -> list[Mail]:
    host, _, port = server.partition(":")
    try:
        with imaplib.IMAP4_SSL(host, int(port or 993), ssl_context=_context(), timeout=30) as box:
            try:
                box.login(address, password)
            except imaplib.IMAP4.error:
                raise SourceProblem("The mail server refused the sign-in. It may need an app password, or your school may not allow this.") from None
            box.select("INBOX", readonly=True)
            since = datetime.now() - timedelta(days=DAYS)
            month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[since.month - 1]  # never the Windows language's
            numbers = box.uid("SEARCH", None, f"SINCE {since.day}-{month}-{since.year}")[1][0].split()[-MOST:]
            found = []
            for number in reversed(numbers):
                token.check()
                head = _part(box.uid("FETCH", number, "(BODY.PEEK[HEADER])"))
                if not wanted(parseaddr(str(message_from_bytes(head, policy=policy.default)["From"] or ""))[1], domains):
                    continue
                mail = read(_part(box.uid("FETCH", number, "(BODY.PEEK[]<0.200000>)")))
                found.append(mail)
            return found
    except (socket.gaierror, ValueError):
        raise SourceProblem(f"There is no mail server called {host}.") from None
    except (OSError, imaplib.IMAP4.error):
        raise SourceProblem("I couldn't reach the mail server.") from None


def _context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _part(reply) -> bytes:
    return next((p[1] for p in reply[1] if isinstance(p, tuple)), b"")


def read(data: bytes) -> Mail:
    message = message_from_bytes(data, policy=policy.default)
    name, address = parseaddr(str(message["From"] or ""))
    try:
        at = message["Date"].datetime.astimezone().replace(tzinfo=None)
    except (AttributeError, ValueError, OverflowError):
        at = datetime.now()
    body = message.get_body(("plain", "html"))
    text = ""
    if body:
        try:
            text = body.get_content()
        except (LookupError, ValueError):
            text = ""
        if body.get_content_subtype() == "html":
            text = html.unescape(re.sub(r"(?is)<(style|script|head).*?</\1>|<[^>]+>", " ", text))
    return Mail(str(message["Message-ID"] or f"{at}{address}{message['Subject']}").strip(), at, name or address, address,
                _tidy(str(message["Subject"] or "")), _tidy(text)[:6000])
