"""A WSGI application that keeps notes in memory."""

import json
from collections.abc import Callable, Iterable
from typing import Any

StartResponse = Callable[[str, list[tuple[str, str]]], Any]


class NotesApp:
    def __init__(self) -> None:
        self._notes: dict[int, dict[str, Any]] = {}
        self._next_id = 1

    def __call__(self, environ: dict[str, Any], start_response: StartResponse) -> Iterable[bytes]:
        status, body = self._route(environ)
        payload = json.dumps(body).encode()
        headers = [("Content-Type", "application/json"), ("Content-Length", str(len(payload)))]
        start_response(status, headers)
        return [payload]

    def _route(self, environ: dict[str, Any]) -> tuple[str, Any]:
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        if path == "/notes" and method == "GET":
            return "200 OK", list(self._notes.values())
        if path == "/notes" and method == "POST":
            return self._create(environ)
        return "404 Not Found", {"error": "not found"}

    def _create(self, environ: dict[str, Any]) -> tuple[str, Any]:
        length = int(environ.get("CONTENT_LENGTH") or 0)
        try:
            data = json.loads(environ["wsgi.input"].read(length))
        except ValueError:
            return "400 Bad Request", {"error": "invalid JSON"}
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip():
            return "400 Bad Request", {"error": "text is required"}
        note = {"id": self._next_id, "text": text}
        self._notes[self._next_id] = note
        self._next_id += 1
        return "201 Created", note
