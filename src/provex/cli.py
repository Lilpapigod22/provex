"""Command-line interface.

Exit codes: 0 success, 1 a ``--fail-on`` flag was raised, 2 invalid input or usage,
3 runtime failure (git or the GitHub API), 130 interrupted.
"""

import argparse
import hashlib
import os
import re
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

from provex import __version__
from provex.config import load_config
from provex.errors import InputError, ProvexError
from provex.github import DEFAULT_API_URL, GitHubClient, collect_pull_requests, redact
from provex.gitlog import (
    day_bounds,
    github_remote,
    is_shallow,
    read_commits,
    read_notes,
    resolve_repo,
)
from provex.report import FAIL_FLAGS, FORMATS, Format, Mode, Report, render, validate_fail_on

EXIT_FAIL_ON = 1
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# Conservative subset of git's ref-name rules: no spaces, control characters or "..".
_BRANCH_RE = re.compile(r"^(?!.*\.\.)[A-Za-z0-9._/-]{1,250}$")


def parse_day(value: str) -> date:
    if not _DATE_RE.match(value):
        raise argparse.ArgumentTypeError(f"invalid date {value!r}: expected YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid date {value!r}: no such calendar day") from None


def normalize_flags(raw: Sequence[str]) -> list[str]:
    """Accept ``a b``, ``a,b`` and ``a_b`` spellings; dedupe, keep order."""
    out: list[str] = []
    for chunk in raw:
        for part in chunk.split(","):
            flag = part.strip().lower().replace("_", "-")
            if flag and flag not in out:
                out.append(flag)
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="provex",
        description="Evidence report for code changes: AI assistance and review, from local "
        "git and (optionally) GitHub pull requests.",
    )
    parser.add_argument("--version", action="version", version=f"provex {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    rep = sub.add_parser(
        "report",
        help="generate an evidence report",
        description="Generate an evidence report for changes in a date range (UTC, inclusive).",
        epilog="GitHub PR mode reads the token from the GITHUB_TOKEN environment variable only. "
        f"--fail-on flags: {', '.join(FAIL_FLAGS)}.",
    )
    rep.add_argument("--repo", default=".", type=Path, help="path to the git repository")
    rep.add_argument("--since", required=True, type=parse_day, help="first day, YYYY-MM-DD")
    rep.add_argument("--until", required=True, type=parse_day, help="last day, YYYY-MM-DD")
    rep.add_argument("--format", choices=FORMATS, default="md", help="output format (default md)")
    rep.add_argument("--out", type=Path, help="output file (default: standard output)")
    rep.add_argument(
        "--fail-on",
        action="extend",
        nargs="+",
        default=[],
        metavar="FLAG",
        help="exit 1 if any row raises FLAG (repeatable, or comma-separated)",
    )
    rep.add_argument(
        "--mode",
        choices=("auto", "local", "github"),
        default="auto",
        help="auto (default): GitHub PRs when GITHUB_TOKEN is set, else local commits",
    )
    rep.add_argument(
        "--github-repo",
        metavar="OWNER/NAME",
        help="GitHub repository (default: $GITHUB_REPOSITORY, else the origin remote)",
    )
    rep.add_argument(
        "--base",
        metavar="BRANCH",
        help="PR mode: only pull requests merged into BRANCH, e.g. main (default: all branches)",
    )
    rep.add_argument("--config", type=Path, help="rules file (default: REPO/.provex.toml)")
    return parser


def _github_slug(explicit: str | None, repo: Path) -> str | None:
    if explicit:
        if not _SLUG_RE.match(explicit):
            raise InputError(f"--github-repo must look like OWNER/NAME (got {explicit!r})")
        return explicit
    env = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if env and _SLUG_RE.match(env):
        return env
    remote = github_remote(repo)
    return f"{remote[0]}/{remote[1]}" if remote else None


def _write(text: str, out: Path | None) -> str:
    """Write the report and return the SHA-256 of its bytes.

    For a file, a ``FILE.sha256`` sidecar in ``sha256sum`` format is written next to it, so
    the report can be checked later with ``sha256sum -c`` or ``Get-FileHash``.
    """
    data = text.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    if out is None or str(out) == "-":
        sys.stdout.write(text)
        return digest
    if not out.parent.is_dir():
        raise InputError(f"output directory does not exist: {out.parent}")
    sidecar = out.with_name(out.name + ".sha256")
    try:
        out.write_bytes(data)
        sidecar.write_text(f"{digest}  {out.name}\n", encoding="utf-8", newline="\n")
    except OSError as exc:
        raise InputError(f"cannot write {exc.filename or out}: {exc.strerror}") from None
    return digest


def run_report(args: argparse.Namespace, token: str) -> int:
    since: date = args.since
    until: date = args.until
    if since > until:
        raise InputError(f"--since ({since}) is after --until ({until})")
    flags = normalize_flags(args.fail_on)

    repo = resolve_repo(args.repo)
    config = load_config(repo, args.config)
    slug = _github_slug(args.github_repo, repo)
    warnings: list[str] = []

    mode: Mode
    if args.mode == "github":
        if not token:
            raise InputError(
                "GitHub PR mode needs a token: set the GITHUB_TOKEN environment variable "
                "(it is never read from the command line)"
            )
        if not slug:
            raise InputError(
                "cannot tell which GitHub repository to query: pass --github-repo OWNER/NAME "
                "or set GITHUB_REPOSITORY"
            )
        mode = "prs"
    elif args.mode == "auto" and token and slug:
        mode = "prs"
    else:
        mode = "commits"
        if args.mode == "auto" and token:
            warnings.append(
                "GITHUB_TOKEN is set but no GitHub repository was found (origin remote, "
                "GITHUB_REPOSITORY or --github-repo); reporting local commits only."
            )
    validate_fail_on(flags, mode)  # before any slow work
    base_branch: str | None = (args.base or "").strip() or None
    if base_branch is not None:
        if not _BRANCH_RE.match(base_branch):
            raise InputError(f"--base must be a branch name such as main (got {base_branch!r})")
        if mode != "prs":
            # Fail closed: the local commit walk cannot tell which branch a change went into.
            raise InputError(
                "--base needs GitHub PR evidence, but the report is in local commit mode; "
                "set GITHUB_TOKEN (and use --mode github) or drop --base"
            )

    start, end = day_bounds(since, until)
    if mode == "prs":
        assert slug is not None
        api_url = os.environ.get("GITHUB_API_URL", "").strip() or DEFAULT_API_URL
        notes = read_notes(repo, config.notes_ref)
        with GitHubClient(token, api_url) as client:
            prs, pr_warnings = collect_pull_requests(
                client, slug, start, end, config, notes, base_branch=base_branch
            )
        warnings += pr_warnings
        commits = []
    else:
        if is_shallow(repo):
            warnings.append(
                "This is a shallow clone, so older commits may be missing. In GitHub Actions "
                "use actions/checkout with fetch-depth: 0."
            )
        commits = read_commits(repo, since, until, config)
        prs = []

    report = Report(
        repo=slug or repo.name,
        since=since,
        until=until,
        generated_at=datetime.now(UTC),
        mode=mode,
        rules_source=(
            f"{config.source.name}" if config.source is not None else "built-in defaults"
        ),
        commits=tuple(commits),
        prs=tuple(prs),
        fail_on=tuple(flags),
        warnings=tuple(warnings),
        licensed=bool(os.environ.get("PROVEX_LICENSE_KEY", "").strip()),
        base_branch=base_branch,
    )
    fmt = cast(Format, args.format)
    digest = _write(render(report, fmt), args.out)

    for warning in warnings:
        print(f"provex: warning: {warning}", file=sys.stderr)
    where = "stdout" if args.out is None or str(args.out) == "-" else str(args.out)
    kind = "pull requests" if mode == "prs" else "commits"
    print(
        f"provex: {len(report.records)} {kind} ({report.summary().ai_assisted} AI-assisted) "
        f"-> {where}",
        file=sys.stderr,
    )
    print(f"provex: sha256 {digest}", file=sys.stderr)
    flagged = report.flagged()
    if flagged:
        for label, hits in flagged[:50]:
            print(f"provex: fail-on: {label}: {', '.join(hits)}", file=sys.stderr)
        if len(flagged) > 50:
            print(f"provex: fail-on: ... and {len(flagged) - 50} more", file=sys.stderr)
        return EXIT_FAIL_ON
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    try:
        if args.command == "report":
            return run_report(args, token)
        return 2  # pragma: no cover - argparse enforces the subcommand
    except ProvexError as exc:
        print(f"provex: error: {redact(str(exc), token)}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("provex: interrupted", file=sys.stderr)
        return 130
