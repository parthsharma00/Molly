"""Client for a local Ollama server. Standard library only.

Only models stored on this machine are offered or used: Ollama can also proxy
paid cloud models, and Molly must never fall back to those.
"""
from __future__ import annotations

import http.client
import json
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

from .config import Config
from .control import Token


SILENCE_LIMIT_S = 240  # includes loading a large model from disk


class ModelUnavailable(Exception):
    """The model cannot be used. The message says why and what to do."""


class Ollama:
    def __init__(self, config: Config):
        self.config = config

    def _connect(self) -> http.client.HTTPConnection:
        url = urlsplit(self.config.ollama_url)
        if url.scheme != "http" or not url.hostname:
            raise ModelUnavailable(f"The Ollama address '{self.config.ollama_url}' is not a valid http address.")
        conn = http.client.HTTPConnection(url.hostname, url.port or 11434, timeout=3)
        try:
            conn.connect()
        except OSError as exc:
            raise ModelUnavailable("Ollama isn't running. Open Ollama from the Start menu, "
                                   "or install it from ollama.com.") from exc
        return conn

    def models(self) -> list[str]:
        """Names of models stored locally."""
        conn = self._connect()
        try:
            conn.request("GET", "/api/tags")
            listed = json.loads(conn.getresponse().read()).get("models", [])
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise ModelUnavailable(f"Ollama did not respond properly: {exc}") from exc
        finally:
            conn.close()
        return sorted(m["name"] for m in listed
                      if not m.get("remote_host") and not m["name"].endswith("cloud"))

    def check(self) -> None:
        """Raise ModelUnavailable unless the chosen model is ready to use."""
        names, wanted = self.models(), self.config.model
        if wanted not in names and f"{wanted}:latest" not in names:
            raise ModelUnavailable(f"The model '{wanted}' isn't on this computer. Run "
                                   f"`ollama pull {wanted}`, or pick another model in Settings.")

    def unload(self) -> None:
        """Give the model's GPU memory back now. Ollama loads it again when it is next needed."""
        try:
            conn = self._connect()
            try:
                conn.request("POST", "/api/generate", json.dumps({"model": self.config.model, "keep_alive": 0}))
                conn.getresponse().read()
            finally:
                conn.close()
        except (ModelUnavailable, OSError, http.client.HTTPException):
            pass  # Ollama is closed or busy, and frees it by itself later

    def chat(self, messages: list[dict], tools: list[dict], token: Token,
             on_text: Callable[[str], None]) -> dict[str, Any]:
        """Stream one reply. Returns the assistant message, including any tool calls."""
        self.check()
        body = {"model": self.config.model, "messages": messages, "tools": tools, "stream": True,
                "think": False, "keep_alive": self.config.keep_alive,
                "options": {"num_ctx": self.config.context_tokens, "temperature": 0.3}}
        text, calls, finished = "", [], False
        try:
            for line in self._stream("/api/chat", json.dumps(body).encode(), token):
                chunk = json.loads(line)
                if "error" in chunk:
                    raise ModelUnavailable(f"Ollama reported a problem: {chunk['error']}")
                message = chunk.get("message", {})
                calls += message.get("tool_calls") or []
                if piece := message.get("content"):
                    text += piece
                    on_text(piece)
                finished = finished or chunk.get("done", False)
        except (OSError, ValueError) as exc:
            raise ModelUnavailable(f"The connection to Ollama failed: {exc}") from exc
        if not finished:
            raise ModelUnavailable("Ollama stopped partway through the reply.")
        return {"role": "assistant", "content": text, **({"tool_calls": calls} if calls else {})}

    def _stream(self, path: str, body: bytes, token: Token) -> Iterator[bytes]:
        """POST and yield response lines, checking the stop control every 100 ms.

        This reads the socket directly because http.client cannot be interrupted while it
        waits, and a model can stay silent for a long time while loading. HTTP/1.0 keeps
        the reply unchunked. Leaving this generator closes the connection, and Ollama then
        stops generating.
        """
        conn = self._connect()
        try:
            sock = conn.sock
            sock.sendall(f"POST {path} HTTP/1.0\r\nHost: {conn.host}\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
            sock.settimeout(0.1)
            data, in_body, heard = b"", False, time.monotonic()
            while True:
                token.check()
                try:
                    received = sock.recv(65536)
                except TimeoutError:
                    if time.monotonic() - heard > SILENCE_LIMIT_S:
                        raise ModelUnavailable("The model took too long to respond.") from None
                    continue
                if not received:
                    break
                data, heard = data + received, time.monotonic()
                if not in_body and b"\r\n\r\n" in data:
                    _, data = data.split(b"\r\n\r\n", 1)
                    in_body = True
                while in_body and b"\n" in data:
                    line, data = data.split(b"\n", 1)
                    if line.strip():
                        token.check()
                        yield line
            if in_body and data.strip():  # an error reply has no trailing newline
                yield data
        finally:
            conn.close()
