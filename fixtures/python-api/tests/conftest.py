import io
import json
from typing import Any

import pytest

from notes_api.app import NotesApp


class Client:
    def __init__(self) -> None:
        self._app = NotesApp()

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        """Send a request and return the status code and the decoded body."""
        payload = b"" if body is None else json.dumps(body).encode()
        path, _, query = path.partition("?")
        statuses: list[str] = []
        chunks = self._app(
            {
                "REQUEST_METHOD": method,
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "CONTENT_LENGTH": str(len(payload)),
                "wsgi.input": io.BytesIO(payload),
            },
            lambda status, headers: statuses.append(status),
        )
        content = b"".join(chunks)
        return int(statuses[0].split()[0]), json.loads(content) if content else None


@pytest.fixture
def client() -> Client:
    return Client()
