"""GitHub REST API client and pull-request evidence collection.

Only used when a token is supplied. The token is held in the client's default headers and
is never included in any message this module produces; error text is additionally passed
through :func:`redact` as a second line of defence.
"""

import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from provex import __version__
from provex.config import Config
from provex.detect import CommitInfo, match_commit
from provex.errors import GitHubError, InputError
from provex.models import Approval, PullRequestRecord

DEFAULT_API_URL = "https://api.github.com"
# 403 is retried only when the response says it is a rate limit (see _is_rate_limited).
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_DECISIVE_REVIEW_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
_PASSING_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
_PR_COMMITS_API_CAP = 250  # GET /pulls/{n}/commits never returns more than this
_COMPARE_FILES_API_CAP = 300  # GET /compare lists at most this many files; more means truncated

# One changed file as GitHub's compare API reports it, reduced to what decides whether two
# versions of a pull request make the same change.
FileChange = tuple[str, str | None, str, str | None, tuple[str, ...] | None]


def redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _parse_ts_or_none(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return _parse_ts(value)
    except ValueError:
        return None


def _iso_z(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _login(user: Any) -> str | None:
    if isinstance(user, dict) and isinstance(user.get("login"), str):
        return str(user["login"])
    return None


def _same(a: str | None, b: str | None) -> bool:
    """GitHub logins are case-insensitive."""
    return a is not None and b is not None and a.lower() == b.lower()


# --------------------------------------------------------------------------- HTTP client


class GitHubClient:
    """Minimal synchronous GitHub REST client with pagination and rate-limit retries."""

    def __init__(
        self,
        token: str,
        api_url: str = DEFAULT_API_URL,
        *,
        max_retries: int = 5,
        backoff_base: float = 1.0,
        max_wait: float = 300.0,
        timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not token:
            raise InputError("GitHub token is empty")
        base = api_url.rstrip("/")
        parts = urlsplit(base)
        if parts.scheme != "https" or not parts.netloc:
            raise InputError(f"GitHub API URL must be an https:// URL (got {base!r})")
        self._token = token
        self._netloc = parts.netloc.lower()
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._max_wait = max_wait
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=base,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": f"provex/{__version__}",
            },
            timeout=timeout,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- retry policy

    @staticmethod
    def _is_rate_limited(resp: httpx.Response) -> bool:
        if "retry-after" in resp.headers or resp.headers.get("x-ratelimit-remaining") == "0":
            return True
        return "rate limit" in resp.text.lower()

    def _retry_after(self, resp: httpx.Response) -> float | None:
        """Seconds the server asked us to wait, from Retry-After or X-RateLimit-Reset."""
        header = resp.headers.get("retry-after")
        if header:
            try:
                return max(0.0, float(header))
            except ValueError:
                try:
                    when = parsedate_to_datetime(header)
                except (TypeError, ValueError):
                    return None
                return max(0.0, (when - datetime.now(UTC)).total_seconds())
        if resp.headers.get("x-ratelimit-remaining") == "0":
            reset = resp.headers.get("x-ratelimit-reset", "")
            if reset.isdigit():
                return max(0.0, int(reset) - time.time()) + 1.0
        return None

    def _backoff(self, attempt: int) -> float:
        return float(min(self._backoff_base * (2**attempt), 60.0))

    def _error(self, resp: httpx.Response) -> GitHubError:
        try:
            body = resp.json()
            detail = body.get("message", "") if isinstance(body, dict) else ""
        except ValueError:
            detail = ""
        path = resp.request.url.path
        status = resp.status_code
        if status == 401:
            msg = "GitHub rejected the token (401 Unauthorized); check GITHUB_TOKEN"
        elif status == 403:
            msg = (
                f"GitHub refused {path} (403{': ' + detail if detail else ''}). The token may "
                "lack read access to pull requests, contents, statuses or checks"
            )
        elif status == 404:
            msg = (
                f"GitHub returned 404 for {path}: the repository does not exist or the token "
                "cannot see it"
            )
        else:
            msg = f"GitHub API error {status} for {path}{': ' + detail if detail else ''}"
        return GitHubError(redact(msg, self._token), status=status)

    # -- requests

    def _get(self, url: str, params: Mapping[str, str | int] | None) -> httpx.Response:
        attempt = 0
        while True:
            try:
                resp = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise GitHubError(
                        f"network error contacting the GitHub API ({type(exc).__name__}) "
                        f"after {attempt + 1} attempts"
                    ) from None
                wait = self._backoff(attempt)
            else:
                if resp.status_code < 400:
                    return resp
                status = resp.status_code
                retryable = status in _RETRY_STATUSES or (
                    status == 403 and self._is_rate_limited(resp)
                )
                if not retryable:
                    raise self._error(resp)
                if attempt >= self._max_retries:
                    raise GitHubError(
                        f"GitHub API still returned {status} for {resp.request.url.path} "
                        f"after {attempt + 1} attempts (rate limited or unavailable)"
                    )
                asked = self._retry_after(resp)
                wait = asked if asked is not None else self._backoff(attempt)
                if wait > self._max_wait:
                    raise GitHubError(
                        f"GitHub rate limit: the API asked to wait {wait:.0f}s, more than the "
                        f"{self._max_wait:.0f}s maximum; try again later"
                    )
            self._sleep(wait)
            attempt += 1

    def _json(self, resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except ValueError:
            raise GitHubError(f"GitHub returned invalid JSON for {resp.request.url.path}") from None

    def get_json(self, path: str, params: Mapping[str, str | int] | None = None) -> Any:
        return self._json(self._get(path, params))

    def paginate(
        self,
        path: str,
        params: Mapping[str, str | int] | None = None,
        *,
        item_key: str | None = None,
    ) -> Iterator[Any]:
        """Yield items across all pages, following ``Link: rel="next"`` headers."""
        url: str | None = path
        query: Mapping[str, str | int] | None = {**(params or {}), "per_page": 100}
        seen: set[str] = set()
        while url is not None:
            resp = self._get(url, query)
            data = self._json(resp)
            items = data.get(item_key) if item_key and isinstance(data, dict) else data
            if not isinstance(items, list):
                raise GitHubError(f"unexpected response shape for {resp.request.url.path}")
            yield from items
            nxt = resp.links.get("next", {}).get("url")
            if not nxt:
                break
            if urlsplit(nxt).netloc.lower() != self._netloc:
                # Never send the token to a host other than the configured API.
                raise GitHubError("GitHub pagination link points to an unexpected host")
            if nxt in seen:
                raise GitHubError(f"GitHub pagination loop detected for {resp.request.url.path}")
            seen.add(nxt)
            url, query = nxt, None  # the next URL already carries the query string


# --------------------------------------------------------------------------- assessments


@dataclass(frozen=True)
class ReviewAssessment:
    approvals: tuple[Approval, ...]
    stale_approval: bool
    self_approved: bool
    self_merged: bool
    approved_by_other: bool


def assess_reviews(
    author: str | None,
    merged_by: str | None,
    head_sha: str,
    reviews: Sequence[Mapping[str, Any]],
    commit_authors: Sequence[str] = (),
    merged_at: str | None = None,
) -> ReviewAssessment:
    """Derive approval evidence from a PR's reviews (four-eyes principle).

    The change's authors are the PR opener plus every commit author. An approval counts as
    independent only if it comes from a human who authored no part of the change, who belongs
    to the repository (owner, organization member or collaborator), and it is on the final
    head commit. An approval submitted after ``merged_at`` is not a review of the change
    before it shipped, so it never counts as independent. Each reviewer's *latest decisive*
    review counts (approve, request changes, dismissed), matching how GitHub decides whether
    a PR is approved; comment-only reviews never change a reviewer's standing. Merging is not
    approving: a merge by an author is reported as ``self_merged``, not ``self_approved``.
    """
    authors = {a.lower() for a in (author, *commit_authors) if a}

    def is_author(login: str | None) -> bool:
        return login is not None and login.lower() in authors

    ordered = sorted(reviews, key=lambda r: str(r.get("submitted_at") or ""))
    latest: dict[str, Mapping[str, Any]] = {}
    for review in ordered:
        login = _login(review.get("user")) or "ghost"  # deleted accounts come back as null
        if review.get("state") in _DECISIVE_REVIEW_STATES:
            latest[login.lower()] = review
    merged = _parse_ts_or_none(merged_at)

    def after_merge(review: Mapping[str, Any]) -> bool:
        submitted = _parse_ts_or_none(review.get("submitted_at"))
        return merged is not None and submitted is not None and submitted > merged

    def submitted_iso(review: Mapping[str, Any]) -> str | None:
        submitted = _parse_ts_or_none(review.get("submitted_at"))
        return _iso_z(submitted) if submitted else None

    approvals = tuple(
        Approval(
            reviewer=_login(r.get("user")) or "ghost",
            commit_id=str(r.get("commit_id") or ""),
            is_bot=isinstance(r.get("user"), dict) and r["user"].get("type") == "Bot",
            # Fail closed: a review without an association is not treated as trusted.
            association=str(r.get("author_association") or "UNKNOWN").upper(),
            submitted_at=submitted_iso(r),
            after_merge=after_merge(r),
        )
        for r in latest.values()
        if r.get("state") == "APPROVED"
    )
    return ReviewAssessment(
        approvals=approvals,
        stale_approval=any(a.commit_id != head_sha for a in approvals),
        self_approved=any(is_author(a.reviewer) for a in approvals),
        self_merged=is_author(merged_by),
        approved_by_other=any(
            a.commit_id == head_sha
            and not a.is_bot
            and a.has_access
            and not a.after_merge
            and not is_author(a.reviewer)
            for a in approvals
        ),
    )


def assess_checks(
    status: Mapping[str, Any], check_runs: Sequence[Mapping[str, Any]]
) -> bool | None:
    """Combine the legacy commit status and check runs for one commit.

    ``True``: at least one signal and every signal succeeded. ``False``: something failed,
    errored, or is still pending. ``None``: nothing was reported at all.
    """
    results: list[bool] = []
    if int(status.get("total_count") or 0) > 0:
        results.append(status.get("state") == "success")
    for run in check_runs:
        results.append(
            run.get("status") == "completed" and run.get("conclusion") in _PASSING_CONCLUSIONS
        )
    return all(results) if results else None


# --------------------------------------------------------------------------- collection


def _commit_info(item: Mapping[str, Any], notes: Mapping[str, str]) -> CommitInfo:
    commit = item.get("commit") or {}
    author = commit.get("author") or {}
    sha = str(item.get("sha", ""))
    login = _login(item.get("author"))
    return CommitInfo(
        sha=sha,
        author_name=str(author.get("name") or ""),
        author_email=str(author.get("email") or ""),
        message=str(commit.get("message") or ""),
        note=notes.get(sha),
        logins=(login,) if login else (),
    )


def _pr_record(
    client: GitHubClient,
    base: str,
    summary: Mapping[str, Any],
    config: Config,
    notes: Mapping[str, str],
    warnings: list[str],
) -> PullRequestRecord:
    number = int(summary["number"])
    # The list endpoint omits merged_by, so fetch the full PR.
    pr = client.get_json(f"{base}/pulls/{number}")
    author = _login(pr.get("user"))
    merged_by = _login(pr.get("merged_by"))
    head_sha = str(pr["head"]["sha"])

    commits = list(client.paginate(f"{base}/pulls/{number}/commits"))
    if len(commits) >= _PR_COMMITS_API_CAP:
        warnings.append(
            f"PR #{number} has {_PR_COMMITS_API_CAP}+ commits; GitHub only lists the first "
            f"{_PR_COMMITS_API_CAP}, so AI detection for it may be incomplete."
        )
    matched: str | None = None
    for item in commits:
        matched = match_commit(_commit_info(item, notes), config)
        if matched:
            break
    commit_authors: list[str] = []
    for item in commits:
        login = _login(item.get("author"))
        if (
            login
            and not _same(login, author)
            and login.lower() not in map(str.lower, commit_authors)
        ):
            commit_authors.append(login)

    merged_at = _iso_z(_parse_ts(str(pr["merged_at"])))
    reviews = list(client.paginate(f"{base}/pulls/{number}/reviews"))
    review = assess_reviews(author, merged_by, head_sha, reviews, commit_authors, merged_at)
    approvals = check_older_approvals(
        client, base, _fork_point(commits), head_sha, review.approvals
    )

    status = client.get_json(f"{base}/commits/{head_sha}/status", {"per_page": 100})
    runs = list(
        client.paginate(
            f"{base}/commits/{head_sha}/check-runs", {"filter": "latest"}, item_key="check_runs"
        )
    )

    return PullRequestRecord(
        number=number,
        title=str(pr.get("title") or ""),
        author=author or "ghost",
        merged_at=merged_at,
        merged_by=merged_by,
        head_sha=head_sha,
        approvals=approvals,
        stale_approval=review.stale_approval,
        self_approved=review.self_approved,
        approved_by_other=review.approved_by_other,
        checks_passed=assess_checks(status if isinstance(status, dict) else {}, runs),
        ai_assisted=matched is not None,
        matched_rule=matched,
        commit_authors=tuple(commit_authors),
        self_merged=review.self_merged,
        base_ref=_base_ref(pr),
        url=_https_url(pr.get("html_url")),
    )


def change_set(files: Sequence[Mapping[str, Any]]) -> dict[str, FileChange] | None:
    """Reduce a compare API ``files`` list to the change each file carries.

    Per file: name, previous name, status, blob SHA of the result, and the added and removed
    lines of its patch. Hunk headers (line numbers) and unchanged context lines are left out,
    so the same edit made on top of a moved base branch reduces to the same value. Returns
    None when the list may be truncated.
    """
    if len(files) >= _COMPARE_FILES_API_CAP:
        return None
    out: dict[str, FileChange] = {}
    for f in files:
        name = f.get("filename")
        if not isinstance(name, str):
            return None
        patch = f.get("patch")
        lines = (
            tuple(ln for ln in patch.splitlines() if ln[:1] in ("+", "-", "\\"))
            if isinstance(patch, str)
            else None
        )
        previous = f.get("previous_filename")
        sha = f.get("sha")
        out[name] = (
            name,
            previous if isinstance(previous, str) else None,
            str(f.get("status") or ""),
            sha if isinstance(sha, str) else None,
            lines,
        )
    return out


def same_changes(
    approved: Mapping[str, FileChange] | None, final: Mapping[str, FileChange] | None
) -> bool | None:
    """True if both versions change the same files in the same way; None if unknowable.

    A file matches when name, previous name and status agree and either the resulting file
    is byte-identical (same blob SHA) or its added and removed lines are identical. A file
    whose patch GitHub omits (binary or very large) can only match by blob SHA; if it does
    not, the answer is None rather than a guess.
    """
    if approved is None or final is None:
        return None
    if approved.keys() != final.keys():
        return False
    unknown = False
    for name, (_, prev_a, status_a, sha_a, lines_a) in approved.items():
        _, prev_f, status_f, sha_f, lines_f = final[name]
        if (prev_a, status_a) != (prev_f, status_f):
            return False
        if sha_a is not None and sha_a == sha_f:
            continue
        if lines_a is None or lines_f is None:
            unknown = True
        elif lines_a != lines_f:
            return False
    return None if unknown else True


def _changes_since_base(
    client: GitHubClient, base: str, base_sha: str, sha: str
) -> dict[str, FileChange] | None:
    """The change ``sha`` makes on top of its merge base with ``base_sha``, or None.

    None when GitHub no longer has the commit (for example after a force push and garbage
    collection) or refuses the comparison; the caller reports that as "cannot verify".
    """
    try:
        data = client.get_json(f"{base}/compare/{base_sha}...{sha}")
    except GitHubError as exc:
        if exc.status in (404, 422):
            return None
        raise
    files = data.get("files") if isinstance(data, dict) else None
    return change_set(files) if isinstance(files, list) else None


def check_older_approvals(
    client: GitHubClient,
    base: str,
    fork_point: str | None,
    head_sha: str,
    approvals: tuple[Approval, ...],
) -> tuple[Approval, ...]:
    """Set ``same_changes`` on approvals given on a commit other than the final head.

    ``fork_point`` is the parent of the PR's first commit, i.e. where its final version
    branched off. Each version is compared from its merge base with that commit (a three-dot
    compare): for the final head that is exactly the PR's diff, whatever the merge strategy;
    for an older commit that was later rebased it is the commit's own fork point, so the
    same edits replayed on a newer base compare equal. One API call per distinct older
    commit plus one for the head, and only for PRs that have such approvals.
    """
    older = {a.commit_id for a in approvals if a.commit_id and a.commit_id != head_sha}
    if not older or not fork_point:
        return approvals
    final = _changes_since_base(client, base, fork_point, head_sha)
    verdict = {
        sha: same_changes(_changes_since_base(client, base, fork_point, sha), final)
        for sha in sorted(older)
    }
    return tuple(
        replace(a, same_changes=verdict[a.commit_id]) if a.commit_id in verdict else a
        for a in approvals
    )


def _fork_point(commits: Sequence[Mapping[str, Any]]) -> str | None:
    """Parent of the PR's first commit: where its final version branched off."""
    if not commits:
        return None
    parents = commits[0].get("parents")
    if not isinstance(parents, list) or not parents or not isinstance(parents[0], dict):
        return None
    sha = parents[0].get("sha")
    return sha if isinstance(sha, str) and sha else None


def _https_url(value: object) -> str | None:
    # Only plain https links reach the report: the value ends up in an href attribute.
    if isinstance(value, str) and value.startswith("https://") and " " not in value:
        return value
    return None


def _base_ref(pr: Mapping[str, Any]) -> str | None:
    base = pr.get("base")
    ref = base.get("ref") if isinstance(base, dict) else None
    return ref if isinstance(ref, str) and ref else None


def collect_pull_requests(
    client: GitHubClient,
    repo_slug: str,
    start: datetime,
    end: datetime,
    config: Config,
    notes: Mapping[str, str] | None = None,
    base_branch: str | None = None,
) -> tuple[list[PullRequestRecord], list[str]]:
    """Return evidence for PRs merged in ``[start, end)``, plus any warnings.

    With ``base_branch``, only PRs merged into that branch are included (filtered by the API).

    Closed PRs are walked newest-updated first. A PR's ``updated_at`` is never earlier than
    its ``merged_at``, so the walk can stop at the first PR last updated before ``start``.
    """
    base = f"/repos/{repo_slug}"
    warnings: list[str] = []
    records: list[PullRequestRecord] = []
    params = {"state": "closed", "sort": "updated", "direction": "desc"}
    if base_branch:
        params["base"] = base_branch
    pulls = client.paginate(f"{base}/pulls", params)
    for summary in pulls:
        if _parse_ts(str(summary["updated_at"])) < start:
            break
        merged_at = summary.get("merged_at")
        if not merged_at or not (start <= _parse_ts(str(merged_at)) < end):
            continue
        records.append(_pr_record(client, base, summary, config, notes or {}, warnings))
    records.sort(key=lambda r: (r.merged_at, r.number))
    return records, warnings
