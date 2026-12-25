"""Google Calendar, signed in with the user's own free Google Cloud client.

The sign-in happens in the user's browser. Molly only ever holds the resulting token, in Windows
Credential Manager. The one permission asked for is reading and changing events.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets as random
import threading
import time as clock
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from . import secrets
from .checks import SourceProblem
from .store import iso

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
SCOPE = "https://www.googleapis.com/auth/calendar.events"
NAME = "google"
WAIT_S = 300  # for the user to finish signing in


class Google:
    def __init__(self) -> None:
        self._access, self._until = "", 0.0
        self._lock = threading.Lock()

    @property
    def signed_in(self) -> bool:
        return bool(secrets.load(NAME))

    def sign_in(self, client_file: str, open_page: Callable[[str], Any] = webbrowser.open) -> None:
        """Blocks until the user has finished in the browser. Raises SourceProblem."""
        try:
            client = json.loads(Path(client_file).read_text(encoding="utf-8"))["installed"]
            client = {"id": client["client_id"], "secret": client.get("client_secret", "")}
        except (OSError, ValueError, KeyError, TypeError):
            raise SourceProblem("That isn't the file Google gives for a \"Desktop app\" client.") from None
        state, verifier = random.token_urlsafe(24), random.token_urlsafe(64)
        answer: dict[str, str] = {}

        class Page(http.server.BaseHTTPRequestHandler):
            timeout = 5  # browsers open spare connections and leave them silent

            def do_GET(self) -> None:
                query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
                ours = query.get("state") == state
                if ours:
                    answer.update(query)
                self.send_response(200 if ours else 404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"You can close this page and go back to Molly." if ours else b"")

            def log_message(self, *args) -> None: ...

        with http.server.HTTPServer(("127.0.0.1", 0), Page) as server:
            back = f"http://127.0.0.1:{server.server_port}"
            server.timeout = 1
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            open_page(f"{AUTH}?" + urllib.parse.urlencode({
                "client_id": client["id"], "redirect_uri": back, "response_type": "code", "scope": SCOPE, "state": state,
                "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent"}))
            end = clock.monotonic() + WAIT_S
            while not answer and clock.monotonic() < end:
                server.handle_request()
        if "code" not in answer:
            raise SourceProblem("Google said no to the sign-in." if answer else "The sign-in wasn't finished in time.")
        got = _send(TOKEN, form={"client_id": client["id"], "client_secret": client["secret"], "code": answer["code"], "code_verifier": verifier,
                                 "grant_type": "authorization_code", "redirect_uri": back})
        if SCOPE not in got.get("scope", SCOPE) or "refresh_token" not in got:
            raise SourceProblem("The calendar permission wasn't ticked. Try again and allow it.")
        secrets.save(NAME, json.dumps({**client, "refresh": got["refresh_token"]}))
        self._access, self._until = got["access_token"], clock.monotonic() + got["expires_in"] - 60

    def sign_out(self) -> None:
        self._access = ""
        secrets.delete(NAME)

    def _token(self) -> str:
        with self._lock:
            if not self._access or clock.monotonic() > self._until:
                saved = json.loads(secrets.load(NAME) or "{}")
                if not saved:
                    raise SourceProblem("You're not signed in to Google.")
                got = _send(TOKEN, form={"client_id": saved["id"], "client_secret": saved["secret"], "refresh_token": saved["refresh"],
                                         "grant_type": "refresh_token"})
                self._access, self._until = got["access_token"], clock.monotonic() + got["expires_in"] - 60
            return self._access

    # Events
    def events(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Like ics.events: repeats are already written out."""
        found, page = [], ""
        while True:
            query = {"timeMin": iso(start), "timeMax": iso(end), "singleEvents": "true", "orderBy": "startTime", "maxResults": "2500"}
            got = _send(f"{API}?" + urllib.parse.urlencode(query | ({"pageToken": page} if page else {})), self._token())
            found += [_event(e) for e in got.get("items", []) if e.get("status") != "cancelled" and "start" in e]
            page = got.get("nextPageToken", "")
            if not page:
                return found

    def add(self, title: str, start: datetime | date, end: datetime | date) -> dict[str, Any]:
        return _event(_send(API, self._token(), {"summary": title, "start": _when(start), "end": _when(end)}))

    def move(self, id: str, start: datetime | date, end: datetime | date) -> dict[str, Any]:
        return _event(_send(f"{API}/{urllib.parse.quote(id, safe='')}", self._token(), {"start": _when(start), "end": _when(end)}, "PATCH"))


def _when(moment: datetime | date) -> dict[str, str]:
    return {"dateTime": iso(moment)} if isinstance(moment, datetime) else {"date": moment.isoformat()}


def _event(e: dict[str, Any]) -> dict[str, Any]:
    def moment(part: dict[str, str]) -> str:
        return part["date"] if "date" in part else iso(datetime.fromisoformat(part["dateTime"]))
    return {"uid": e["id"], "id": e["id"], "title": e.get("summary") or "Untitled", "detail": e.get("description", ""), "place": e.get("location", ""),
            "link": e.get("htmlLink", ""), "group": "", "starts": moment(e["start"]), "ends": moment(e.get("end") or e["start"])}


def _send(url: str, token: str = "", body: dict[str, Any] | None = None, method: str = "", form: dict[str, str] | None = None) -> dict[str, Any]:
    data = urllib.parse.urlencode(form).encode() if form else json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"} | ({"Authorization": f"Bearer {token}"} if token else {})
    request = urllib.request.Request(url, data, headers, method=method or ("POST" if data else "GET"))
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as exc:
        said = exc.read(2000).decode("utf-8", "replace")
        if "invalid_grant" in said or exc.code == 401:
            raise SourceProblem("The Google sign-in has ended. Sign in again on the School page.") from None
        if exc.code == 403:
            raise SourceProblem("Google refused. Check that the Google Calendar API is turned on in your Google Cloud project.") from None
        raise SourceProblem("That event isn't in the calendar any more." if exc.code in (404, 410) else f"Google Calendar had a problem ({exc.code}).") from None
    except (OSError, ValueError):
        raise SourceProblem("I couldn't reach Google Calendar.") from None
