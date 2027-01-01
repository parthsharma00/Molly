"""The connection to the phone: pairing, availability and sync over the local network.

Off until the user turns it on. Traffic is encrypted with a certificate made on this
computer, and the phone accepts only that certificate, whose fingerprint it reads from
the pairing code. After pairing, each request carries a token that only that phone has.
No server outside the user's own devices is involved.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

from .store import Store, now_iso
from .sync import apply_changes, export_changes
from .update import PhoneUpdate

log = logging.getLogger(__name__)
PAIRING_S, MAX_BODY, MAX_WAIT_S = 300, 20_000_000, 25
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


class LinkError(Exception):
    """The connection could not be started, explained for the user."""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _allowed(address: str) -> bool:
    """Only this computer, the home network, and Tailscale. Never the open internet."""
    ip = ipaddress.ip_address(address)
    return ip.is_loopback or ip.is_private or ip in TAILSCALE


def addresses() -> list[str]:
    """Where the phone might reach this computer, most likely first."""
    found: list[str] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:  # picks the network in use; nothing is sent
            probe.connect(("192.0.2.1", 9))
            found.append(probe.getsockname()[0])
        except OSError:
            pass
    try:
        found += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    usable = [a for a in dict.fromkeys(found) if _allowed(a) and not a.startswith(("127.", "169.254."))]
    return [*usable, f"{socket.gethostname()}.local"]


def certificate(folder: Path) -> tuple[Path, Path, str]:
    """This computer's certificate, made on first use. Returns (cert, key, SHA-256 fingerprint)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    cert_path, key_path = folder / "cert.pem", folder / "key.pem"
    if not (cert_path.exists() and key_path.exists()):
        folder.mkdir(parents=True, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Molly on Windows")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
                .not_valid_after(now + timedelta(days=3650)).sign(key, hashes.SHA256()))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    der = ssl.PEM_cert_to_DER_cert(cert_path.read_text())
    return cert_path, key_path, hashlib.sha256(der).hexdigest()


class Link:
    """Emits: link (state changed), synced (a phone delivered changes)."""

    def __init__(self, store: Store, folder: Path, emit: Callable[[str, dict[str, Any]], None],
                 status: Callable[[], dict[str, Any]] = dict, app: PhoneUpdate | None = None):
        self.store, self.folder, self.emit, self.status = store, folder, emit, status
        self.app = app or PhoneUpdate()
        self.port, self.fingerprint = 0, ""
        self._server: ThreadingHTTPServer | None = None
        self._secret, self._secret_until, self._wrong = "", 0.0, 0
        self._lock = threading.Lock()
        self._closing = threading.Event()

    # Running
    @property
    def running(self) -> bool:
        return self._server is not None

    def start(self, port: int, host: str = "0.0.0.0") -> None:
        if self._server:
            return
        try:
            cert, key, self.fingerprint = certificate(self.folder)
        except ImportError as exc:
            raise LinkError("Phone sync isn't installed. Run setup.cmd again.") from exc
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        handler = type("Handler", (_Handler,), {"link": self, "context": context})
        try:
            server = _Server((host, port), handler)
        except OSError as exc:
            raise LinkError(f"Phone sync can't start, because port {port} is in use by another app.") from exc
        self._closing.clear()
        self.port, self._server = server.server_address[1], server
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, name="link", daemon=True).start()
        log.info("Phone sync listening on port %s", self.port)

    def stop(self) -> None:
        server, self._server = self._server, None
        self._secret = ""
        if server:
            self._closing.set()
            with self.store.changed:
                self.store.changed.notify_all()
            server.shutdown()
            server.server_close()

    # Pairing
    def pairing_link(self) -> str:
        """A one-time link for the phone, valid for five minutes. The QR code holds this."""
        with self._lock:
            self._secret, self._secret_until, self._wrong = secrets.token_urlsafe(24), time.monotonic() + PAIRING_S, 0
            return "molly://pair?" + urlencode({"h": ",".join(addresses()), "p": self.port,
                                                "f": self.fingerprint, "s": self._secret})

    @property
    def pairing(self) -> bool:
        return bool(self._secret) and time.monotonic() < self._secret_until

    def pair(self, secret: str, device_id: str, name: str) -> str | None:
        with self._lock:
            if not self.pairing:
                return None
            if not hmac.compare_digest(secret.encode(), self._secret.encode()):
                self._wrong += 1
                if self._wrong >= 5:
                    self._secret = ""
                return None
            self._secret = ""  # each code works once
        token = secrets.token_urlsafe(32)
        with self.store.transaction():
            self.store.db.execute("INSERT OR REPLACE INTO peer VALUES (?,?,?,?,?)",
                                  (device_id, name, _hash(token), now_iso(), now_iso()))
        self.store.log("control", f"Paired with {name}")
        self.emit("link", {})
        return token

    def peers(self) -> list[dict[str, Any]]:
        return self.store.query("SELECT id, name, paired_at, last_seen FROM peer ORDER BY paired_at")

    def unpair(self, id: str) -> None:
        with self.store.transaction():
            self.store.db.execute("DELETE FROM peer WHERE id=?", (id,))
        self.store.log("control", "Unpaired a phone")
        self.emit("link", {})

    def _authenticate(self, header: str) -> dict[str, Any] | None:
        token = header.removeprefix("Bearer ").strip()
        rows = self.store.query("SELECT * FROM peer WHERE token_hash=?", (_hash(token),)) if token else []
        if rows:
            with self.store.lock:
                self.store.db.execute("UPDATE peer SET last_seen=? WHERE id=?", (now_iso(), rows[0]["id"]))
        return rows[0] if rows else None

    def seen_within(self, seconds: float) -> bool:
        limit = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S")
        return any((p["last_seen"] or "") >= limit for p in self.peers())

    # Requests
    def answer(self, path: str, body: dict[str, Any], header: str) -> tuple[int, dict[str, Any]]:
        if path == "/pair":
            token = self.pair(str(body.get("secret", "")), str(body["device_id"])[:80], str(body["name"])[:80])
            if not token:
                return 403, {"error": "This pairing code has expired or was already used. Show a new one on Windows."}
            return 200, {"token": token, "device_id": self.store.device_id, **self._about()}
        peer = self._authenticate(header)
        if not peer:
            return 401, {"error": "This phone isn't paired with Windows any more. Pair it again."}
        if path == "/status":
            return 200, self._about()
        if path == "/sync":
            changes = body["changes"]
            if changes["records"]:
                with self.store.transaction():
                    applied = apply_changes(self.store, changes)
                log.info("Received %d records from the phone, %d changed", len(changes["records"]), applied)
                self.emit("synced", {"applied": applied})
            return 200, {"received": changes["cursor"], "changes": export_changes(self.store, int(body["since"])),
                         **self._about()}
        if path == "/wait":  # answers as soon as there is something new
            since, until = int(body["since"]), time.monotonic() + MAX_WAIT_S
            with self.store.changed:
                while self.store.last_seq() <= since and not self._closing.is_set():
                    if (left := until - time.monotonic()) <= 0:
                        break
                    self.store.changed.wait(min(left, 5))
            return 200, {"changed": self.store.last_seq() > since, **self._about()}
        if path == "/app":  # the phone's own update, a piece at a time
            data = self.app.piece(body["sha256"], int(body["offset"]))
            if data is None:
                return 410, {"error": "That update isn't on Windows any more. If there is a newer one, press Update again."}
            return 200, {"data": data}
        return 404, {"error": "Unknown request"}

    def _about(self) -> dict[str, Any]:
        return {"name": socket.gethostname(), "hosts": addresses(), "port": self.port, "time": now_iso(),
                "app": self.app.about(), **self.status()}


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, reuse would let another app take the port

    def verify_request(self, request, client_address) -> bool:
        return _allowed(client_address[0])

    def handle_error(self, request, client_address) -> None:
        log.debug("Connection from %s failed", client_address[0], exc_info=True)


class _Handler(BaseHTTPRequestHandler):
    link: Link
    context: ssl.SSLContext
    protocol_version = "HTTP/1.1"
    timeout = 40

    def setup(self) -> None:  # runs on the connection's own thread, so a slow phone blocks nobody
        self.request.settimeout(10)
        self.request = self.context.wrap_socket(self.request, server_side=True)
        super().setup()

    def finish(self) -> None:
        super().finish()
        self.request.close()

    def do_POST(self) -> None:
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 <= size <= MAX_BODY:
                self.close_connection = True
                self._send(413, {"error": "Too much data in one request"})
                return
            body = json.loads(self.rfile.read(size) or b"{}")
            code, answer = self.link.answer(self.path, body, self.headers.get("Authorization", ""))
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("Refused a request to %s: %s", self.path, exc)
            code, answer = 400, {"error": "Windows couldn't read that request. Check both apps are up to date."}
        except Exception:
            log.exception("Request to %s failed", self.path)
            code, answer = 500, {"error": "Something went wrong on Windows. Its log has the details."}
        self._send(code, answer)

    def _send(self, code: int, answer: dict[str, Any]) -> None:
        data = json.dumps(answer, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        pass
