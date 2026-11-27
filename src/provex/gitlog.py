"""Read commits from a local repository through the git CLI."""

import re
import subprocess
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from provex.config import Config
from provex.detect import CommitInfo, match_commit
from provex.errors import GitError, InputError
from provex.models import CommitRecord

_FIELD = "\x1f"
_RECORD = "\x1e"
# sha, author name, author email, committer date (strict ISO), parents, raw body, notes
_LOG_FORMAT = "%H%x1f%an%x1f%ae%x1f%cI%x1f%P%x1f%B%x1f%N%x1e"

_GITHUB_REMOTE_RE = re.compile(
    r"^(?:https?://(?:[^/@]+@)?|ssh://(?:[^/@]+@)?|git@)github\.com[:/]"
    r"(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)


def run_git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "--no-pager", "-C", str(repo), *args]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
        )
    except FileNotFoundError:
        raise GitError(
            "git executable not found; install git and make sure it is on PATH"
        ) from None
    if check and proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()
        reason = detail[-1] if detail else f"exit code {proc.returncode}"
        raise GitError(f"git {args[0]} failed: {reason}")
    return proc


def _git_version(repo: Path) -> tuple[int, int]:
    match = re.search(r"(\d+)\.(\d+)", run_git(repo, "version").stdout)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def resolve_repo(path: Path) -> Path:
    """Return the repository root for ``path`` or raise ``InputError``."""
    if not path.exists():
        raise InputError(f"repository path does not exist: {path}")
    if not path.is_dir():
        raise InputError(f"repository path is not a directory: {path}")
    proc = run_git(path, "rev-parse", "--git-dir", check=False)
    if proc.returncode != 0:
        if "dubious ownership" in proc.stderr:
            raise InputError(
                f"git refuses to read {path} because it is owned by another user; run "
                f"'git config --global --add safe.directory <path>' if you trust it"
            )
        raise InputError(f"not a git repository: {path}")
    top = run_git(path, "rev-parse", "--show-toplevel", check=False)
    if top.returncode == 0 and top.stdout.strip():
        return Path(top.stdout.strip())
    return path.resolve()  # bare repository


def is_shallow(repo: Path) -> bool:
    proc = run_git(repo, "rev-parse", "--is-shallow-repository", check=False)
    return proc.stdout.strip() == "true"


def ref_exists(repo: Path, ref: str) -> bool:
    return run_git(repo, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0


def github_remote(repo: Path, remote: str = "origin") -> tuple[str, str] | None:
    """Return ``(owner, name)`` parsed from a github.com remote URL, or ``None``.

    Only the parsed owner and name ever leave this function: the raw URL can embed
    credentials (``https://user:token@github.com/...``) and must never be printed.
    """
    proc = run_git(repo, "remote", "get-url", remote, check=False)
    if proc.returncode != 0:
        return None
    match = _GITHUB_REMOTE_RE.match(proc.stdout.strip())
    if not match:
        return None
    return match.group("owner"), match.group("name")


def day_bounds(since: date, until: date) -> tuple[datetime, datetime]:
    """Half-open UTC interval covering ``since`` 00:00 to the end of ``until``."""
    start = datetime.combine(since, time.min, tzinfo=UTC)
    end = datetime.combine(until + timedelta(days=1), time.min, tzinfo=UTC)
    return start, end


def read_commits(repo: Path, since: date, until: date, config: Config) -> list[CommitRecord]:
    """Return commits reachable from HEAD whose committer date falls in [since, until] (UTC)."""
    if not ref_exists(repo, "HEAD"):
        return []  # repository with no commits yet
    start, end = day_bounds(since, until)

    args = [
        "log",
        "--no-color",
        "--encoding=UTF-8",
        f"--format={_LOG_FORMAT}",
        # git's --until is inclusive; ask for slightly more and filter exactly below.
        f"--until={end.isoformat()}",
    ]
    # Plain --since stops walking at the first commit older than the cutoff, which silently
    # drops commits when dates are out of order (rebases, cherry-picks, clock skew).
    # --since-as-filter visits every commit; without it we filter in Python only.
    if _git_version(repo) >= (2, 37):
        args.append(f"--since-as-filter={start.isoformat()}")
    if not config.include_merges:
        args.append("--no-merges")
    notes_ref = config.notes_ref
    if notes_ref and ref_exists(repo, notes_ref):
        args += ["--no-notes", f"--notes={notes_ref}"]
    else:
        notes_ref = None  # absent namespace: skip silently
        args.append("--no-notes")
    args.append("HEAD")

    out = run_git(repo, *args).stdout
    records: list[CommitRecord] = []
    for raw in out.split(_RECORD):
        raw = raw.lstrip("\n")
        if not raw:
            continue
        parts = raw.split(_FIELD)
        if len(parts) != 7:
            raise GitError("unexpected git log output (field count mismatch)")
        sha, name, email, cdate, _parents, body, note = parts
        committed = datetime.fromisoformat(cdate).astimezone(UTC)
        if not (start <= committed < end):
            continue
        info = CommitInfo(
            sha=sha,
            author_name=name,
            author_email=email,
            message=body,
            note=note if notes_ref and note.strip() else None,
        )
        rule = match_commit(info, config)
        records.append(
            CommitRecord(
                sha=sha,
                author=name,
                author_email=email,
                date=committed.isoformat().replace("+00:00", "Z"),
                subject=body.strip().splitlines()[0] if body.strip() else "",
                ai_assisted=rule is not None,
                matched_rule=rule,
            )
        )
    return records


def read_notes(repo: Path, notes_ref: str | None) -> dict[str, str]:
    """Map commit sha -> note text for ``notes_ref``; empty if the ref is unset or absent."""
    if not notes_ref or not ref_exists(repo, notes_ref):
        return {}
    listing = run_git(repo, "notes", f"--ref={notes_ref}", "list").stdout.split()
    pairs = list(zip(listing[0::2], listing[1::2], strict=True))  # (note blob, commit)
    if not pairs:
        return {}
    batch = subprocess.run(
        ["git", "--no-pager", "-C", str(repo), "cat-file", "--batch"],
        input="".join(f"{blob}\n" for blob, _ in pairs).encode(),
        capture_output=True,
        check=False,
    )
    if batch.returncode != 0:
        raise GitError("git cat-file failed while reading notes")
    data = batch.stdout
    notes: dict[str, str] = {}
    pos = 0
    for _blob, commit in pairs:
        header_end = data.index(b"\n", pos)
        size = int(data[pos:header_end].split()[2])
        start = header_end + 1
        notes[commit] = data[start : start + size].decode("utf-8", errors="replace")
        pos = start + size + 1  # content is followed by a newline
    return notes
