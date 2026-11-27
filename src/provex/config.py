"""Load detection rules from ``.provex.toml``.

Example::

    use_default_rules = true   # keep the built-in rules (default: true)
    include_merges = false     # include merge commits in local mode (default: false)

    [notes]
    ref = "refs/notes/ai"      # optional; skipped silently if the ref does not exist
    pattern = "(?i)assisted"   # optional; default: any note on the commit counts

    [[rules]]
    name = "agent-bot-account"
    type = "author"            # matched against "Name <email>" (and GitHub login in PR mode)
    pattern = "(?i)my-agent\\\\[bot\\\\]"

    [[rules]]
    name = "assisted-by-trailer"
    type = "trailer"
    keys = ["Assisted-By"]     # trailer keys, case-insensitive
    pattern = "(?i)internal-llm"
"""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from provex.errors import InputError

CONFIG_FILENAME = ".provex.toml"

RuleType = Literal["trailer", "author", "notes"]

_TOP_LEVEL_KEYS = {"use_default_rules", "include_merges", "notes", "rules"}
_RULE_KEYS = {"name", "type", "pattern", "keys"}
_NOTES_KEYS = {"ref", "pattern"}

# Trailer keys that tools use to credit an AI co-author.
DEFAULT_TRAILER_KEYS: tuple[str, ...] = ("co-authored-by", "assisted-by", "generated-by")

# Patterns are deliberately specific. A bare "claude" would flag every human named Claude,
# so the Claude rule keys on Anthropic's address or a Claude model/product name instead.
_DEFAULT_TRAILER_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "trailer:claude",
        r"(?i)@anthropic\.com|\bclaude[ -](?:code|opus|sonnet|haiku|fable|mythos)\b|"
        r"\bclaude\[bot\]",
    ),
    ("trailer:copilot", r"(?i)\bcopilot\b"),
    ("trailer:cursor", r"(?i)\bcursor\b|cursoragent|@cursor\.(?:com|sh)"),
    ("trailer:codex", r"(?i)\bcodex\b|chatgpt-codex"),
    ("trailer:gemini", r"(?i)\bgemini\b"),
)

# Known AI agent accounts. Generic "[bot]" is NOT included: it would flag Dependabot,
# Renovate and other non-AI automation.
_DEFAULT_AUTHOR_PATTERN = (
    r"(?i)copilot-swe-agent|\bcopilot\b|devin-ai-integration|claude\[bot\]|cursoragent|"
    r"cursor agent|chatgpt-codex-connector|gemini-code-assist|openhands"
)


@dataclass(frozen=True)
class Rule:
    """A single detection rule. ``pattern`` of ``None`` means "anything matches"."""

    name: str
    type: RuleType
    pattern: re.Pattern[str] | None
    keys: tuple[str, ...] = ()  # lowercased trailer keys, for type == "trailer"


@dataclass(frozen=True)
class Config:
    rules: tuple[Rule, ...]
    notes_ref: str | None
    include_merges: bool
    source: Path | None  # file the config was loaded from, if any


def default_rules() -> tuple[Rule, ...]:
    trailer_rules = tuple(
        Rule(name=name, type="trailer", pattern=re.compile(pat), keys=DEFAULT_TRAILER_KEYS)
        for name, pat in _DEFAULT_TRAILER_PATTERNS
    )
    author_rule = Rule(
        name="author:ai-agent-account", type="author", pattern=re.compile(_DEFAULT_AUTHOR_PATTERN)
    )
    return (*trailer_rules, author_rule)


def default_config() -> Config:
    return Config(rules=default_rules(), notes_ref=None, include_merges=False, source=None)


def normalize_notes_ref(ref: str) -> str:
    ref = ref.strip()
    if not ref:
        raise InputError("notes.ref in config must not be empty")
    return ref if ref.startswith("refs/") else f"refs/notes/{ref}"


def _compile(pattern: Any, where: str) -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern:
        raise InputError(f"{where}: 'pattern' must be a non-empty string")
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise InputError(f"{where}: invalid regular expression {pattern!r}: {exc}") from None


def _check_keys(table: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise InputError(
            f"{where}: unknown key(s) {', '.join(unknown)}; allowed: {', '.join(sorted(allowed))}"
        )


def _parse_rule(raw: Any, index: int, path: Path) -> Rule:
    where = f"{path.name}: rules[{index}]"
    if not isinstance(raw, dict):
        raise InputError(f"{where} must be a table")
    _check_keys(raw, _RULE_KEYS, where)
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise InputError(f"{where}: 'name' must be a non-empty string")
    where = f"{path.name}: rule {name!r}"
    rtype = raw.get("type")
    if rtype == "trailer":
        keys_raw = raw.get("keys", list(DEFAULT_TRAILER_KEYS))
        if (
            not isinstance(keys_raw, list)
            or not keys_raw
            or not all(isinstance(k, str) and k.strip() for k in keys_raw)
        ):
            raise InputError(f"{where}: 'keys' must be a non-empty list of strings")
        keys = tuple(k.strip().lower() for k in keys_raw)
        return Rule(
            name=name, type="trailer", pattern=_compile(raw.get("pattern"), where), keys=keys
        )
    if rtype == "author":
        if "keys" in raw:
            raise InputError(f"{where}: 'keys' is only valid for trailer rules")
        return Rule(name=name, type="author", pattern=_compile(raw.get("pattern"), where))
    raise InputError(f'{where}: \'type\' must be "trailer" or "author" (got {rtype!r})')


def parse_config(data: dict[str, Any], path: Path) -> Config:
    _check_keys(data, _TOP_LEVEL_KEYS, path.name)

    use_defaults = data.get("use_default_rules", True)
    include_merges = data.get("include_merges", False)
    for key, value in (("use_default_rules", use_defaults), ("include_merges", include_merges)):
        if not isinstance(value, bool):
            raise InputError(f"{path.name}: '{key}' must be true or false")

    raw_rules = data.get("rules", [])
    if not isinstance(raw_rules, list):
        raise InputError(f"{path.name}: 'rules' must be an array of tables ([[rules]])")
    user_rules = [_parse_rule(raw, i, path) for i, raw in enumerate(raw_rules)]

    notes_ref: str | None = None
    notes_rules: list[Rule] = []
    notes = data.get("notes")
    if notes is not None:
        if not isinstance(notes, dict):
            raise InputError(f"{path.name}: 'notes' must be a table ([notes])")
        _check_keys(notes, _NOTES_KEYS, f"{path.name}: [notes]")
        ref = notes.get("ref")
        if not isinstance(ref, str):
            raise InputError(f"{path.name}: [notes] requires 'ref' (e.g. \"refs/notes/ai\")")
        notes_ref = normalize_notes_ref(ref)
        pattern = (
            _compile(notes["pattern"], f"{path.name}: [notes]") if "pattern" in notes else None
        )
        notes_rules.append(Rule(name=f"notes:{notes_ref}", type="notes", pattern=pattern))

    # User rules first so a project's own, more specific rule names win in matched_rule.
    rules = [*user_rules, *(default_rules() if use_defaults else ()), *notes_rules]
    seen: set[str] = set()
    for rule in rules:
        if rule.name in seen:
            raise InputError(f"{path.name}: duplicate rule name {rule.name!r}")
        seen.add(rule.name)
    if not rules:
        raise InputError(
            f"{path.name}: no detection rules (use_default_rules = false and no [[rules]] given)"
        )
    return Config(
        rules=tuple(rules), notes_ref=notes_ref, include_merges=include_merges, source=path
    )


def load_config(repo_root: Path, explicit: Path | None = None) -> Config:
    """Load ``explicit`` if given, else ``<repo_root>/.provex.toml`` if present, else defaults."""
    path = explicit if explicit is not None else repo_root / CONFIG_FILENAME
    if not path.is_file():
        if explicit is not None:
            raise InputError(f"config file not found: {explicit}")
        return default_config()
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise InputError(f"{path.name}: invalid TOML: {exc}") from None
    except OSError as exc:
        raise InputError(f"cannot read config file {path}: {exc.strerror}") from None
    return parse_config(data, path)
