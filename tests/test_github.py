"""GitHub PR evidence. All HTTP is mocked with respx; unmatched requests fail the test."""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from provex.config import default_config
from provex.errors import GitHubError, InputError
from provex.github import GitHubClient, assess_checks, assess_reviews, collect_pull_requests

API = "https://api.github.com"
SLUG = "acme/widgets"
BASE = f"{API}/repos/{SLUG}"
TOKEN = "ghp_SECRETtoken1234567890"
HEAD = "h" * 40
OLD = "o" * 40
CLAUDE = "Claude Opus 5.5 <noreply@anthropic.com>"
START = datetime(2026, 11, 1, tzinfo=UTC)
END = datetime(2026, 12, 1, tzinfo=UTC)


class SleepRecorder:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def sleeps() -> SleepRecorder:
    return SleepRecorder()


@pytest.fixture
def client(sleeps: SleepRecorder) -> Iterator[GitHubClient]:
    with GitHubClient(TOKEN, API, sleep=sleeps, max_retries=3) as c:
        yield c


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        yield r


def user(login: str, kind: str = "User") -> dict[str, str]:
    return {"login": login, "type": kind}


def review(
    login: str,
    state: str,
    commit: str,
    at: str,
    kind: str = "User",
    association: str | None = "MEMBER",
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "user": user(login, kind),
        "state": state,
        "commit_id": commit,
        "submitted_at": at,
    }
    if association is not None:
        out["author_association"] = association
    return out


def gh_commit(sha: str, message: str, name: str = "Alice", login: str = "alice") -> dict[str, Any]:
    return {
        "sha": sha,
        "commit": {"message": message, "author": {"name": name, "email": f"{login}@example.com"}},
        "author": user(login),
    }


def mock_pr(
    router: respx.MockRouter,
    number: int,
    *,
    author: str = "alice",
    merged_by: str | None = "bob",
    head: str = HEAD,
    merged_at: str = "2026-11-12T09:00:00Z",
    reviews: list[dict[str, Any]] | None = None,
    commits: list[dict[str, Any]] | None = None,
    status: dict[str, Any] | None = None,
    runs: list[dict[str, Any]] | None = None,
    mock_reviews: bool = True,
) -> None:
    router.get(f"{BASE}/pulls/{number}").respond(
        json={
            "number": number,
            "title": f"PR {number}",
            "user": user(author),
            "merged_by": user(merged_by) if merged_by else None,
            "merged_at": merged_at,
            "head": {"sha": head},
            "base": {"ref": "main"},
            "html_url": f"https://github.com/acme/widgets/pull/{number}",
        }
    )
    if mock_reviews:
        router.get(f"{BASE}/pulls/{number}/reviews").respond(json=reviews or [])
    router.get(f"{BASE}/pulls/{number}/commits").respond(
        json=commits if commits is not None else [gh_commit("c" * 40, "Plain change")]
    )
    router.get(f"{BASE}/commits/{head}/status").respond(
        json=status or {"state": "pending", "total_count": 0, "statuses": []}
    )
    router.get(f"{BASE}/commits/{head}/check-runs").respond(
        json={
            "total_count": 1,
            "check_runs": runs
            if runs is not None
            else [{"status": "completed", "conclusion": "success"}],
        }
    )


def pull_summary(number: int, updated: str, merged: str | None) -> dict[str, Any]:
    return {"number": number, "updated_at": updated, "merged_at": merged}


# --------------------------------------------------------------------------- reviews


class TestAssessReviews:
    def test_fresh_approval_by_other(self) -> None:
        r = assess_reviews("alice", "bob", HEAD, [review("bob", "APPROVED", HEAD, "2026-11-02")])
        assert r.approved_by_other and not r.stale_approval and not r.self_approved
        assert [(a.reviewer, a.commit_id) for a in r.approvals] == [("bob", HEAD)]

    def test_stale_approval(self) -> None:
        r = assess_reviews("alice", "bob", HEAD, [review("bob", "APPROVED", OLD, "2026-11-02")])
        assert r.stale_approval
        assert not r.approved_by_other  # the only approval predates the final head

    def test_reapproval_on_head_clears_staleness(self) -> None:
        r = assess_reviews(
            "alice",
            "bob",
            HEAD,
            [
                review("bob", "APPROVED", OLD, "2026-11-02T10:00:00Z"),
                review("bob", "APPROVED", HEAD, "2026-11-03T10:00:00Z"),
            ],
        )
        assert not r.stale_approval and r.approved_by_other

    def test_one_reviewer_stale_one_fresh(self) -> None:
        r = assess_reviews(
            "alice",
            "dave",
            HEAD,
            [
                review("bob", "APPROVED", OLD, "2026-11-02"),
                review("carol", "APPROVED", HEAD, "2026-11-03"),
            ],
        )
        assert r.stale_approval and r.approved_by_other

    def test_author_merging_after_independent_approval_is_not_self_approval(self) -> None:
        r = assess_reviews("alice", "Alice", HEAD, [review("bob", "APPROVED", HEAD, "2026-11-02")])
        assert r.self_merged  # login comparison is case-insensitive
        assert not r.self_approved and r.approved_by_other

    def test_opener_merges_someone_elses_commits_without_review(self) -> None:
        # Real case from SysMo/morse PR #1: naskomit opened and merged a PR whose commits
        # were written by VeselinD22, with no review at all.
        r = assess_reviews("naskomit", "naskomit", HEAD, [], commit_authors=["VeselinD22"])
        assert r.self_merged and not r.self_approved and not r.approved_by_other

    def test_commit_author_approval_is_not_independent(self) -> None:
        # carol pushed commits to alice's PR, then approved it: four-eyes is not satisfied.
        r = assess_reviews(
            "alice",
            "dave",
            HEAD,
            [review("Carol", "APPROVED", HEAD, "2026-11-02")],
            commit_authors=["carol"],
        )
        assert r.self_approved and not r.approved_by_other and not r.self_merged

    def test_self_approved_when_author_approves(self) -> None:
        r = assess_reviews("alice", "bob", HEAD, [review("alice", "APPROVED", HEAD, "2026-11-02")])
        assert r.self_approved and not r.approved_by_other

    def test_later_changes_requested_withdraws_approval(self) -> None:
        r = assess_reviews(
            "alice",
            "bob",
            HEAD,
            [
                review("bob", "APPROVED", HEAD, "2026-11-02"),
                review("bob", "CHANGES_REQUESTED", HEAD, "2026-11-03"),
            ],
        )
        assert r.approvals == () and not r.approved_by_other

    def test_comment_after_approval_keeps_it(self) -> None:
        r = assess_reviews(
            "alice",
            "bob",
            HEAD,
            [
                review("bob", "APPROVED", HEAD, "2026-11-02"),
                review("bob", "COMMENTED", HEAD, "2026-11-03"),
            ],
        )
        assert r.approved_by_other

    def test_bot_approval_is_not_another_person(self) -> None:
        r = assess_reviews(
            "alice",
            "bob",
            HEAD,
            [review("autoapprove[bot]", "APPROVED", HEAD, "2026-11-02", "Bot")],
        )
        assert r.approvals[0].is_bot and not r.approved_by_other

    @pytest.mark.parametrize("association", ["OWNER", "MEMBER", "COLLABORATOR", "member"])
    def test_reviewer_with_repo_access_counts(self, association: str) -> None:
        reviews = [review("bob", "APPROVED", HEAD, "2026-11-02", association=association)]
        r = assess_reviews("alice", "bob", HEAD, reviews)
        assert r.approved_by_other and r.approvals[0].has_access

    @pytest.mark.parametrize(
        "association", ["CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "NONE"]
    )
    def test_reviewer_without_repo_access_does_not_count(self, association: str) -> None:
        # On a public repository anyone can submit an "approved" review.
        reviews = [review("mallory", "APPROVED", HEAD, "2026-11-02", association=association)]
        r = assess_reviews("alice", "bob", HEAD, reviews)
        assert not r.approved_by_other
        assert r.approvals[0].association == association and not r.approvals[0].has_access

    def test_missing_association_fails_closed(self) -> None:
        reviews = [review("bob", "APPROVED", HEAD, "2026-11-02", association=None)]
        r = assess_reviews("alice", "carol", HEAD, reviews)
        assert r.approvals[0].association == "UNKNOWN" and not r.approved_by_other

    def test_outsider_approval_does_not_hide_a_real_one(self) -> None:
        reviews = [
            review("mallory", "APPROVED", HEAD, "2026-11-02", association="NONE"),
            review("carol", "APPROVED", HEAD, "2026-11-03", association="COLLABORATOR"),
        ]
        assert assess_reviews("alice", "bob", HEAD, reviews).approved_by_other

    def test_approval_after_merge_does_not_count(self) -> None:
        reviews = [review("bob", "APPROVED", HEAD, "2026-11-05T12:00:01Z")]
        r = assess_reviews("alice", "alice", HEAD, reviews, merged_at="2026-11-05T12:00:00Z")
        assert not r.approved_by_other
        assert r.approvals[0].after_merge
        assert r.approvals[0].submitted_at == "2026-11-05T12:00:01Z"

    def test_approval_before_merge_counts_and_keeps_its_time(self) -> None:
        reviews = [review("bob", "APPROVED", HEAD, "2026-11-05T10:00:00+02:00")]
        r = assess_reviews("alice", "alice", HEAD, reviews, merged_at="2026-11-05T12:00:00Z")
        assert r.approved_by_other and not r.approvals[0].after_merge
        assert r.approvals[0].submitted_at == "2026-11-05T08:00:00Z"  # normalised to UTC

    def test_without_merge_time_approvals_are_not_judged_late(self) -> None:
        reviews = [review("bob", "APPROVED", HEAD, "2026-11-05T12:00:01Z")]
        assert assess_reviews("alice", "carol", HEAD, reviews).approved_by_other

    def test_no_reviews(self) -> None:
        r = assess_reviews("alice", "alice", HEAD, [])
        assert r.approvals == () and not r.stale_approval
        assert r.self_merged and not r.self_approved and not r.approved_by_other


class TestAssessChecks:
    def test_none_reported(self) -> None:
        assert assess_checks({"state": "pending", "total_count": 0}, []) is None

    def test_all_pass(self) -> None:
        runs = [{"status": "completed", "conclusion": c} for c in ("success", "skipped", "neutral")]
        assert assess_checks({"state": "success", "total_count": 2}, runs) is True

    def test_failed_run(self) -> None:
        runs = [
            {"status": "completed", "conclusion": "success"},
            {"status": "completed", "conclusion": "failure"},
        ]
        assert assess_checks({"total_count": 0}, runs) is False

    def test_pending_run(self) -> None:
        assert assess_checks({"total_count": 0}, [{"status": "in_progress"}]) is False

    def test_failed_legacy_status(self) -> None:
        assert assess_checks({"state": "failure", "total_count": 1}, []) is False


# --------------------------------------------------------------------------- collection


class TestCollect:
    def test_pagination_and_date_window(
        self, client: GitHubClient, router: respx.MockRouter
    ) -> None:
        page2 = f"{BASE}/pulls?state=closed&sort=updated&direction=desc&per_page=100&page=2"
        router.get(f"{BASE}/pulls", params={"page": "2"}).respond(
            json=[
                pull_summary(2, "2026-11-05T00:00:00Z", "2026-11-04T00:00:00Z"),
                # Updated before the window: the walk stops here.
                pull_summary(99, "2026-10-30T00:00:00Z", "2026-10-29T00:00:00Z"),
            ]
        )
        router.get(f"{BASE}/pulls").respond(
            json=[
                pull_summary(3, "2026-12-03T00:00:00Z", "2026-12-02T00:00:00Z"),  # after window
                pull_summary(4, "2026-11-20T00:00:00Z", None),  # closed, not merged
                pull_summary(1, "2026-11-15T00:00:00Z", "2026-11-14T00:00:00Z"),
            ],
            headers={"Link": f'<{page2}>; rel="next", <{page2}>; rel="last"'},
        )
        mock_pr(router, 1, merged_at="2026-11-14T00:00:00Z")
        mock_pr(router, 2, merged_at="2026-11-04T00:00:00Z")
        never = router.get(f"{BASE}/pulls/99")

        records, warnings = collect_pull_requests(client, SLUG, START, END, default_config())

        assert [r.number for r in records] == [2, 1]  # sorted by merge time
        assert not never.called
        assert warnings == []

    def test_paginated_reviews(self, client: GitHubClient, router: respx.MockRouter) -> None:
        router.get(f"{BASE}/pulls").respond(
            json=[pull_summary(7, "2026-11-12T10:00:00Z", "2026-11-12T09:00:00Z")]
        )
        nxt = f"{BASE}/pulls/7/reviews?per_page=100&page=2"
        router.get(f"{BASE}/pulls/7/reviews", params={"page": "2"}).respond(
            json=[review("carol", "APPROVED", HEAD, "2026-11-11")]
        )
        router.get(f"{BASE}/pulls/7/reviews").respond(
            json=[review("bob", "APPROVED", OLD, "2026-11-10")],
            headers={"Link": f'<{nxt}>; rel="next"'},
        )
        mock_pr(router, 7, mock_reviews=False)  # an identical route would replace page 1
        (rec,), _ = collect_pull_requests(client, SLUG, START, END, default_config())
        assert {a.reviewer for a in rec.approvals} == {"bob", "carol"}
        assert rec.stale_approval and rec.approved_by_other

    def test_full_record(self, client: GitHubClient, router: respx.MockRouter) -> None:
        router.get(f"{BASE}/pulls").respond(
            json=[pull_summary(5, "2026-11-12T10:00:00Z", "2026-11-12T09:00:00Z")]
        )
        mock_pr(
            router,
            5,
            author="alice",
            merged_by="alice",
            reviews=[review("bob", "APPROVED", OLD, "2026-11-11")],
            commits=[
                gh_commit("1" * 40, "Plain"),
                gh_commit(
                    "2" * 40, "Add x\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
                ),
            ],
            runs=[{"status": "completed", "conclusion": "failure"}],
        )
        (rec,), _ = collect_pull_requests(client, SLUG, START, END, default_config())
        assert rec.author == "alice" and rec.merged_by == "alice"
        assert rec.self_merged and not rec.self_approved
        assert rec.stale_approval and not rec.approved_by_other
        assert rec.checks_passed is False
        assert rec.ai_assisted and rec.matched_rule == "trailer:claude"
        assert rec.merged_at == "2026-11-12T09:00:00Z"
        assert rec.base_ref == "main"
        assert rec.url == "https://github.com/acme/widgets/pull/5"
        assert rec.repo_url == "https://github.com/acme/widgets"
        assert rec.approvals[0].submitted_at == "2026-11-11T00:00:00Z"
        assert not rec.approvals[0].after_merge

    def test_non_https_pr_url_is_dropped(
        self, client: GitHubClient, router: respx.MockRouter
    ) -> None:
        router.get(f"{BASE}/pulls").respond(
            json=[pull_summary(6, "2026-11-12T10:00:00Z", "2026-11-12T09:00:00Z")]
        )
        mock_pr(router, 6)
        router.get(f"{BASE}/pulls/6").respond(
            json={
                "number": 6,
                "title": "x",
                "user": user("alice"),
                "merged_by": user("bob"),
                "merged_at": "2026-11-12T09:00:00Z",
                "head": {"sha": HEAD},
                "html_url": "javascript:alert(1)",
            }
        )
        (rec,), _ = collect_pull_requests(client, SLUG, START, END, default_config())
        assert rec.url is None and rec.repo_url is None and rec.base_ref is None

    def test_base_branch_filter_is_sent_to_the_api(
        self, client: GitHubClient, router: respx.MockRouter
    ) -> None:
        route = router.get(f"{BASE}/pulls", params={"base": "main"}).respond(json=[])
        records, _ = collect_pull_requests(
            client, SLUG, START, END, default_config(), base_branch="main"
        )
        assert route.called and records == []

    def test_commit_authors_feed_four_eyes_check(
        self, client: GitHubClient, router: respx.MockRouter
    ) -> None:
        router.get(f"{BASE}/pulls").respond(
            json=[pull_summary(9, "2026-11-12T10:00:00Z", "2026-11-12T09:00:00Z")]
        )
        mock_pr(
            router,
            9,
            author="alice",
            merged_by="dave",
            commits=[
                gh_commit("5" * 40, "Start", "Alice", "alice"),
                gh_commit("6" * 40, "Fixup", "Carol", "carol"),
                gh_commit("7" * 40, "More", "Carol", "carol"),
            ],
            reviews=[review("carol", "APPROVED", HEAD, "2026-11-11")],
        )
        (rec,), _ = collect_pull_requests(client, SLUG, START, END, default_config())
        assert rec.commit_authors == ("carol",)  # opener excluded, duplicates removed
        assert rec.self_approved and not rec.approved_by_other and not rec.self_merged

    def test_ai_detected_from_agent_login(
        self, client: GitHubClient, router: respx.MockRouter
    ) -> None:
        router.get(f"{BASE}/pulls").respond(
            json=[pull_summary(6, "2026-11-12T10:00:00Z", "2026-11-12T09:00:00Z")]
        )
        mock_pr(
            router, 6, commits=[gh_commit("3" * 40, "Fix", "Copilot", "copilot-swe-agent[bot]")]
        )
        (rec,), _ = collect_pull_requests(client, SLUG, START, END, default_config())
        assert rec.matched_rule == "author:ai-agent-account"

    def test_notes_from_local_repo_apply(
        self, client: GitHubClient, router: respx.MockRouter
    ) -> None:
        from pathlib import Path

        from provex.config import parse_config

        cfg = parse_config({"notes": {"ref": "ai"}}, Path(".provex.toml"))
        router.get(f"{BASE}/pulls").respond(
            json=[pull_summary(8, "2026-11-12T10:00:00Z", "2026-11-12T09:00:00Z")]
        )
        mock_pr(router, 8, commits=[gh_commit("4" * 40, "Fix")])
        (rec,), _ = collect_pull_requests(
            client, SLUG, START, END, cfg, notes={"4" * 40: "ai-assisted: yes"}
        )
        assert rec.matched_rule == "notes:refs/notes/ai"

    def test_empty_range(self, client: GitHubClient, router: respx.MockRouter) -> None:
        router.get(f"{BASE}/pulls").respond(json=[])
        assert collect_pull_requests(client, SLUG, START, END, default_config()) == ([], [])

    def test_sends_token_and_api_headers(
        self, client: GitHubClient, router: respx.MockRouter
    ) -> None:
        route = router.get(f"{BASE}/pulls").respond(json=[])
        collect_pull_requests(client, SLUG, START, END, default_config())
        sent = route.calls.last.request.headers
        assert sent["Authorization"] == f"Bearer {TOKEN}"
        assert sent["X-GitHub-Api-Version"] == "2022-11-28"


# --------------------------------------------------------------------------- retries & errors


class TestRetries:
    def test_429_honours_retry_after(
        self, client: GitHubClient, router: respx.MockRouter, sleeps: SleepRecorder
    ) -> None:
        router.get(f"{API}/x").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "7"}),
                httpx.Response(200, json={"ok": True}),
            ]
        )
        assert client.get_json("/x") == {"ok": True}
        assert sleeps.calls == [7.0]

    def test_403_secondary_rate_limit_retried(
        self, client: GitHubClient, router: respx.MockRouter, sleeps: SleepRecorder
    ) -> None:
        router.get(f"{API}/x").mock(
            side_effect=[
                httpx.Response(403, json={"message": "You have exceeded a secondary rate limit"}),
                httpx.Response(403, headers={"Retry-After": "3"}, json={"message": "slow down"}),
                httpx.Response(200, json=[]),
            ]
        )
        assert client.get_json("/x") == []
        assert sleeps.calls == [1.0, 3.0]  # exponential backoff, then Retry-After

    def test_403_primary_rate_limit_uses_reset(
        self, client: GitHubClient, router: respx.MockRouter, sleeps: SleepRecorder
    ) -> None:
        import time

        reset = str(int(time.time()) + 20)
        router.get(f"{API}/x").mock(
            side_effect=[
                httpx.Response(
                    403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}
                ),
                httpx.Response(200, json=[]),
            ]
        )
        client.get_json("/x")
        assert len(sleeps.calls) == 1 and 15 <= sleeps.calls[0] <= 22

    def test_retries_exhausted(
        self, client: GitHubClient, router: respx.MockRouter, sleeps: SleepRecorder
    ) -> None:
        router.get(f"{API}/x").respond(429)
        with pytest.raises(GitHubError, match="after 4 attempts"):
            client.get_json("/x")
        assert sleeps.calls == [1.0, 2.0, 4.0]

    def test_wait_longer_than_cap_fails_fast(
        self, router: respx.MockRouter, sleeps: SleepRecorder
    ) -> None:
        router.get(f"{API}/x").respond(429, headers={"Retry-After": "3600"})
        with (
            GitHubClient(TOKEN, sleep=sleeps, max_wait=60) as c,
            pytest.raises(GitHubError, match="3600s"),
        ):
            c.get_json("/x")
        assert sleeps.calls == []

    def test_permission_403_not_retried(
        self, client: GitHubClient, router: respx.MockRouter, sleeps: SleepRecorder
    ) -> None:
        router.get(f"{API}/x").respond(
            403, json={"message": "Resource not accessible by integration"}
        )
        with pytest.raises(GitHubError, match="Resource not accessible") as exc:
            client.get_json("/x")
        assert sleeps.calls == []
        assert TOKEN not in str(exc.value)

    def test_transport_error_retried(
        self, client: GitHubClient, router: respx.MockRouter, sleeps: SleepRecorder
    ) -> None:
        router.get(f"{API}/x").mock(
            side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json={})]
        )
        assert client.get_json("/x") == {}
        assert sleeps.calls == [1.0]

    def test_401_message_has_no_token(self, client: GitHubClient, router: respx.MockRouter) -> None:
        router.get(f"{API}/x").respond(401, json={"message": f"Bad credentials {TOKEN}"})
        with pytest.raises(GitHubError) as exc:
            client.get_json("/x")
        assert "401" in str(exc.value) and TOKEN not in str(exc.value)

    def test_pagination_refuses_foreign_host(
        self, client: GitHubClient, router: respx.MockRouter
    ) -> None:
        router.get(f"{API}/items").respond(
            json=[1], headers={"Link": '<https://evil.example/steal?page=2>; rel="next"'}
        )
        evil = router.get("https://evil.example/steal")
        with pytest.raises(GitHubError, match="unexpected host"):
            list(client.paginate("/items"))
        assert not evil.called

    def test_pagination_loop_detected(self, client: GitHubClient, router: respx.MockRouter) -> None:
        again = f"{API}/items?per_page=100&page=2"
        router.get(f"{API}/items").respond(json=[1], headers={"Link": f'<{again}>; rel="next"'})
        with pytest.raises(GitHubError, match="loop"):
            list(client.paginate("/items"))

    def test_rejects_non_https_api_url(self) -> None:
        with pytest.raises(InputError, match="https"):
            GitHubClient(TOKEN, "http://api.github.com")

    def test_rejects_empty_token(self) -> None:
        with pytest.raises(InputError):
            GitHubClient("")
