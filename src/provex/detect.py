"""Apply detection rules to a commit. Pure functions: no git, no network."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from provex.config import Config, Rule

_TRAILER_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9-]*)[ \t]*:[ \t]*(.*\S)[ \t]*$")


@dataclass(frozen=True)
class CommitInfo:
    """The parts of a commit the rules look at, from either local git or the GitHub API."""

    sha: str
    author_name: str
    author_email: str
    message: str
    note: str | None = None
    logins: tuple[str, ...] = field(default=())  # GitHub logins, PR mode only

    def identities(self) -> list[str]:
        return [f"{self.author_name} <{self.author_email}>", *self.logins]


def parse_trailers(message: str) -> list[tuple[str, str]]:
    """Return ``(key, value)`` trailers from the last paragraph of a commit message.

    Follows git's convention closely enough for detection: trailers live in the final
    paragraph, which must not be the subject paragraph, and at least a quarter of that
    paragraph's lines must look like ``Key: value``. Indented lines continue the previous
    trailer. A "Co-authored-by:" mentioned mid-body is therefore not a trailer.
    """
    paragraphs: list[list[str]] = [[]]
    for line in message.strip().splitlines():
        if line.strip():
            paragraphs[-1].append(line.rstrip())
        elif paragraphs[-1]:
            paragraphs.append([])
    if paragraphs and not paragraphs[-1]:
        paragraphs.pop()
    if len(paragraphs) < 2:
        return []  # subject only (or empty): nothing can be a trailer

    block = paragraphs[-1]
    trailers: list[tuple[str, str]] = []
    trailer_lines = 0
    for line in block:
        if line[:1] in (" ", "\t") and trailers:
            key, value = trailers[-1]
            trailers[-1] = (key, f"{value} {line.strip()}")
            trailer_lines += 1
            continue
        match = _TRAILER_RE.match(line)
        if match:
            trailers.append((match.group(1), match.group(2)))
            trailer_lines += 1
    if not trailers or trailer_lines * 4 < len(block):
        return []
    return trailers


def _rule_matches(rule: Rule, info: CommitInfo, trailers: Iterable[tuple[str, str]]) -> bool:
    if rule.type == "trailer":
        assert rule.pattern is not None
        return any(
            key.lower() in rule.keys and rule.pattern.search(value) for key, value in trailers
        )
    if rule.type == "author":
        assert rule.pattern is not None
        return any(rule.pattern.search(identity) for identity in info.identities())
    if rule.type == "notes":
        if info.note is None or not info.note.strip():
            return False
        return rule.pattern is None or bool(rule.pattern.search(info.note))
    return False  # pragma: no cover - RuleType is closed


def match_commit(info: CommitInfo, config: Config) -> str | None:
    """Return the name of the first rule that matches ``info``, or ``None``."""
    trailers = parse_trailers(info.message)
    for rule in config.rules:
        if _rule_matches(rule, info, trailers):
            return rule.name
    return None
