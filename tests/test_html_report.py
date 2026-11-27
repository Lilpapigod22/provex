"""HTML report: self-contained, escaped, and carrying the same columns as the Markdown table."""

import dataclasses
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

import pytest

from provex.cli import main
from provex.html_report import render_html
from provex.report import (
    _MD_HEADERS,
    COMMIT_FIELDS,
    DISCLAIMER,
    LICENSE_NOTICE,
    PR_FIELDS,
    PRICING_URL,
    render,
)
from tests.conftest import GitRepo
from tests.test_report import HEAD, commit, commit_report, pr, pr_report, sample_prs

VOID = {"meta", "br", "hr", "img", "link", "input"}


class Collector(HTMLParser):
    """Records tag balance, table headers, hrefs and anything that would load a resource."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.headers: list[str] = []
        self.hrefs: list[str] = []
        self.loaders: list[str] = []
        self._in_th = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = dict(attrs)
        if tag in ("script", "link", "iframe", "object", "embed", "img"):
            self.loaders.append(tag)
        if "src" in names:
            self.loaders.append(f"{tag}[src]")
        if tag == "a" and names.get("href"):
            self.hrefs.append(str(names["href"]))
        if tag == "th":
            self._in_th = True
            self.headers.append("")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "th":
            self._in_th = False
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unexpected </{tag}> (open: {self.stack[-3:]})")
            return
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self._in_th:
            self.headers[-1] += data


def parse(html: str) -> Collector:
    c = Collector()
    c.feed(html)
    c.close()
    return c


class TestStructure:
    def test_self_contained_and_well_formed(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        assert html.startswith("<!DOCTYPE html>")
        # Attribute values are entity-encoded; browsers decode them before applying the CSP.
        assert "Content-Security-Policy" in html and "default-src 'none'" in unescape(html)
        doc = parse(html)
        assert doc.errors == [] and doc.stack == []
        assert doc.loaders == []  # nothing that could fetch a resource
        assert "@import" not in html and "url(" not in html
        assert set(doc.hrefs) <= {PRICING_URL}

    def test_same_columns_as_markdown_verdicts_first(self) -> None:
        doc = parse(render_html(pr_report(*sample_prs())))
        assert sorted(doc.headers) == sorted(_MD_HEADERS[f] for f in PR_FIELDS)
        assert doc.headers[:7] == [
            "PR",
            "Title",
            "Approved by other",
            "Stale approval",
            "Self-approved",
            "Self-merged",
            "Checks passed",
        ]

    def test_commit_columns(self) -> None:
        doc = parse(render_html(commit_report(commit(HEAD, True))))
        assert sorted(doc.headers) == sorted(_MD_HEADERS[f] for f in COMMIT_FIELDS)
        assert doc.headers[:3] == ["Commit", "Subject", "AI-assisted"]

    def test_dates_are_short_with_full_value_on_hover(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        assert '<span class="nowrap" title="2026-11-12T09:00:00Z">2026-11-12 09:00</span>' in html

    def test_render_dispatches_html(self) -> None:
        report = pr_report(*sample_prs())
        assert render(report, "html") == render_html(report)


class TestContent:
    def test_summary_cards_and_findings(self) -> None:
        html = render_html(pr_report(*sample_prs()))
        assert '<div class="n">4</div><div class="l">Total changes</div>' in html
        assert '<div class="n">2</div><div class="l">Approved by another person</div>' in html
        assert 'class="chip c-bad">failed / pending<' in html  # PR #3
        assert 'class="chip c-muted">none reported<' in html  # PR #4
        assert 'class="chip c-warn">stale<' in html
        assert DISCLAIMER in html

    def test_untrusted_text_is_escaped(self) -> None:
        evil = pr(9, title='<script>alert(1)</script> & "quoted" <img src=x onerror=y>')
        html = render_html(pr_report(evil))
        assert "<script>" not in html and "<img" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;quoted&quot;" in html
        assert parse(html).loaders == []

    def test_flagged_rows_are_marked(self) -> None:
        html = render_html(pr_report(*sample_prs(), fail_on=("stale-approval",)))
        assert "Fail-on (stale-approval): FAILED" in html
        assert html.count('<tr class="flagged">') == 1

    def test_license_notice_links_to_pricing(self) -> None:
        report = pr_report(*sample_prs())
        html = render_html(report)
        assert f'<a href="{PRICING_URL}"' in html and "provex Team license" in html
        licensed = render_html(dataclasses.replace(report, licensed=True))
        assert LICENSE_NOTICE not in licensed and PRICING_URL not in licensed

    def test_local_mode_and_empty(self) -> None:
        html = render_html(commit_report(commit(HEAD, True)))
        assert 'n/a</div><div class="l">Approved by another person · local mode' in html
        assert "Local commit mode has no review data" in html
        empty = render_html(commit_report())
        assert "No changes found in this period." in empty
        assert '<div class="card t-muted"><div class="n">0</div>' in empty


def test_cli_writes_html(repo: GitRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_API_URL", "PROVEX_LICENSE_KEY"):
        monkeypatch.delenv(var, raising=False)
    repo.commit("Add x\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    out = tmp_path / "report.html"
    code = main(
        [
            "report",
            "--repo",
            str(repo.path),
            "--since",
            "2026-11-01",
            "--until",
            "2026-11-30",
            "--format",
            "html",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>") and "AI-assisted" in html
    assert parse(html).errors == []
