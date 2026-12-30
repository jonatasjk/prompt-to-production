"""Markdown tickets."""

import re
from dataclasses import dataclass

import yaml


class TicketError(Exception):
    pass


@dataclass(frozen=True)
class Ticket:
    id: str
    title: str
    depends_on: tuple[str, ...]
    criteria: dict[str, str]
    body: str


def parse_ticket(text: str) -> Ticket:
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n(.*)\Z", text.replace("\r\n", "\n"), re.DOTALL)
    if not match:
        raise TicketError("The ticket must start with a front matter block between --- lines")
    try:
        meta = yaml.safe_load(match[1])
    except yaml.YAMLError as error:
        raise TicketError(f"The front matter is not valid YAML: {error}") from None
    if not isinstance(meta, dict):
        raise TicketError("The front matter must contain id and title")

    ticket_id, title = meta.get("id"), meta.get("title")
    # The id becomes part of a branch, a directory and a Compose project name.
    if not isinstance(ticket_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", ticket_id):
        raise TicketError("id is required and can only use letters, numbers, - and _")
    if not isinstance(title, str) or not title.strip():
        raise TicketError("title is required")
    depends_on = meta.get("depends_on") or []
    if not isinstance(depends_on, list) or not all(isinstance(d, str) for d in depends_on):
        raise TicketError("depends_on must be a list of ticket ids")

    body = match[2].strip()
    section = re.search(
        r"^##[ \t]+Acceptance criteria[ \t]*\n(.*?)(?=^##[ \t]|\Z)",
        body,
        re.DOTALL | re.MULTILINE | re.IGNORECASE,
    )
    criteria: dict[str, str] = {}
    for item in re.finditer(
        r"^[-*][ \t]+(?:\[[ xX]\][ \t]+)?(AC-\d+):[ \t]*(.+?)(?=\n[-*][ \t]|\n\s*\n|\Z)",
        section[1] if section else "",
        re.DOTALL | re.MULTILINE,
    ):
        if item[1] in criteria:
            raise TicketError(f"{item[1]} is defined twice")
        criteria[item[1]] = " ".join(item[2].split())
    if not criteria:
        raise TicketError(
            "The ticket needs an '## Acceptance criteria' section with items like '- AC-1: ...'"
        )
    return Ticket(ticket_id, " ".join(title.split()), tuple(depends_on), criteria, body)
