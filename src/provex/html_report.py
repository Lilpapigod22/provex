"""Self-contained HTML report.

One file, no JavaScript, no external fonts, images or stylesheets. A Content-Security-Policy
meta tag forbids the page from loading anything, so opening a report never makes a network
request. Every value is HTML-escaped: PR titles on public repositories are attacker-controlled.
"""

from dataclasses import dataclass
from html import escape
from typing import Literal

from provex import __version__
from provex.report import (
    _MD_HEADERS,
    LICENSE_NOTICE,
    PRICING_URL,
    Report,
    Value,
    _iso,
    limitations,
    row_label,
    row_values,
)

Tone = Literal["good", "warn", "bad", "info", "muted"]

_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "base-uri 'none'; form-action 'none'"
)

_CSS = """
:root{--bg:#0b1020;--panel:#0f1730;--line:#24304d;--soft:#1e2945;--text:#e8ecf4;--dim:#aab6ca;
--mute:#7f8ca6;--good:#34d399;--warn:#fbbf24;--bad:#f87171;--info:#818cf8;--chip:#111831}
@media (prefers-color-scheme: light){:root{--bg:#f6f7fb;--panel:#ffffff;--line:#dfe3ec;
--soft:#eceff5;--text:#111827;--dim:#4b5563;--mute:#6b7280;--good:#047857;--warn:#b45309;
--bad:#b91c1c;--info:#4f46e5;--chip:#f3f4f8}}
@media print{:root{--bg:#fff;--panel:#fff;--line:#d1d5db;--soft:#e5e7eb;--text:#111;--dim:#374151;
--mute:#6b7280;--good:#047857;--warn:#92400e;--bad:#b91c1c;--info:#4338ca;--chip:#fff}
.wrap{max-width:none;padding:0}.tablewrap{overflow:visible}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.5 "Segoe UI",Inter,Helvetica,Arial,sans-serif}
.wrap{max-width:1440px;margin:0 auto;padding:40px 32px 56px}
header{display:flex;justify-content:space-between;align-items:flex-start;gap:24px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:12px;color:var(--dim);font-weight:700;font-size:18px}
.mark{width:34px;height:34px;border-radius:9px;display:grid;place-items:center;color:#0b1020;
font-weight:900;background:linear-gradient(135deg,#34d399,#6366f1)}
h1{margin:14px 0 4px;font-size:30px;line-height:1.15;letter-spacing:-.3px}
h2{font-size:18px;margin:36px 0 12px}
.lead{color:var(--dim);margin:0}
.meta{display:grid;grid-template-columns:auto auto;gap:4px 16px;font-size:13px;color:var(--dim);
background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 16px}
.meta dt{color:var(--mute)}.meta dd{margin:0;color:var(--text)}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px;margin-top:28px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.card .n{font-size:30px;font-weight:800;line-height:1.1}
.card .l{font-size:13px;color:var(--dim);margin-top:4px}
.t-good .n{color:var(--good)}.t-warn .n{color:var(--warn)}.t-bad .n{color:var(--bad)}
.t-info .n{color:var(--info)}.t-muted .n{color:var(--mute)}
.banner{margin-top:20px;border-radius:12px;padding:12px 16px;border:1px solid var(--line);
background:var(--panel)}
.banner.bad{border-color:var(--bad)}.banner.good{border-color:var(--good)}
.banner.warn{border-color:var(--warn)}
.banner b{margin-right:6px}
.tablewrap{overflow-x:auto;background:var(--panel);border:1px solid var(--line);border-radius:14px}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th{text-align:left;font-weight:600;color:var(--mute);padding:10px 12px;
border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:10px 12px;border-top:1px solid var(--soft);vertical-align:top}
tr.flagged td:first-child{box-shadow:inset 3px 0 0 var(--bad)}
.nowrap{white-space:nowrap}.title{display:inline-block;min-width:260px}
code{font:12.5px ui-monospace,SFMono-Regular,Consolas,monospace;color:var(--dim)}
.chip{display:inline-block;padding:1px 9px;border-radius:999px;font-size:12px;font-weight:600;
border:1px solid var(--line);background:var(--chip);white-space:nowrap}
.c-good{color:var(--good);border-color:var(--good)}.c-warn{color:var(--warn);border-color:var(--warn)}
.c-bad{color:var(--bad);border-color:var(--bad)}.c-info{color:var(--info);border-color:var(--info)}
.c-muted{color:var(--mute)}
.empty{padding:28px;text-align:center;color:var(--mute)}
ul.lim{color:var(--dim);padding-left:20px}ul.lim li{margin:4px 0}
footer{margin-top:32px;padding-top:16px;border-top:1px solid var(--line);color:var(--mute);
font-size:13px}
footer a{color:var(--info)}
"""

# Same fields as the Markdown table, ordered so verdicts come before details: a reviewer
# should see "approved? stale? checks?" without scrolling sideways.
_HTML_ORDER: tuple[str, ...] = (
    "number",
    "sha",
    "title",
    "subject",
    "approved_by_other",
    "stale_approval",
    "self_approved",
    "self_merged",
    "checks_passed",
    "ai_assisted",
    "matched_rule",
    "approvals",
    "author",
    "commit_authors",
    "merged_by",
    "merged_at",
    "date",
    "head_sha",
)


def html_fields(fields: tuple[str, ...]) -> tuple[str, ...]:
    """Reorder report fields for display; any field not listed keeps its place at the end."""
    ordered = tuple(f for f in _HTML_ORDER if f in fields)
    return ordered + tuple(f for f in fields if f not in ordered)


# How a boolean column reads: (tone when True, tone when False, text when True, text when False)
_BOOL_STYLE: dict[str, tuple[Tone, Tone, str, str]] = {
    "ai_assisted": ("info", "muted", "AI-assisted", "no"),
    "approved_by_other": ("good", "bad", "yes", "no"),
    "stale_approval": ("warn", "muted", "stale", "no"),
    "self_approved": ("bad", "muted", "yes", "no"),
    "self_merged": ("muted", "muted", "yes", "no"),  # merging alone is not a finding
}


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def _chip(text: str, tone: Tone) -> str:
    return f'<span class="chip c-{tone}">{_e(text)}</span>'


def _cell(name: str, value: Value) -> str:
    if name in ("sha", "head_sha") and isinstance(value, str):
        return f"<code>{_e(value[:12])}</code>"
    if name == "number":
        return f"<b>#{_e(value)}</b>"
    if name in ("merged_at", "date") and isinstance(value, str) and len(value) >= 16:
        short = value[:16].replace("T", " ")
        return f'<span class="nowrap" title="{_e(value)}">{_e(short)}</span>'
    if name in ("title", "subject"):
        return f'<span class="title">{_e(value)}</span>'
    if name == "checks_passed":
        if value is True:
            return _chip("passed", "good")
        if value is False:
            return _chip("failed / pending", "bad")
        return _chip("none reported", "muted")
    if name in _BOOL_STYLE and isinstance(value, bool):
        t_tone, f_tone, t_text, f_text = _BOOL_STYLE[name]
        return _chip(t_text, t_tone) if value else _chip(f_text, f_tone)
    if name == "approvals" and isinstance(value, list):
        if not value:
            return '<span class="c-muted">none</span>'
        parts = []
        for a in value:
            if isinstance(a, dict):
                bot = " (bot)" if a.get("bot") else ""
                parts.append(
                    f"{_e(a['reviewer'])}{_e(bot)} @ <code>{_e(str(a['commit_id'])[:7])}</code>"
                )
        return "<br>".join(parts)
    if name == "commit_authors" and isinstance(value, list):
        return ", ".join(_e(v) for v in value) if value else '<span class="c-muted">—</span>'
    if name == "matched_rule":
        return f"<code>{_e(value)}</code>" if value else '<span class="c-muted">—</span>'
    if value is None:
        return '<span class="c-muted">—</span>'
    return _e(value)


@dataclass(frozen=True)
class _Card:
    label: str
    value: int | None
    tone_if_nonzero: Tone


def _card(c: _Card) -> str:
    if c.value is None:
        return (
            f'<div class="card t-muted"><div class="n">n/a</div>'
            f'<div class="l">{_e(c.label)} · local mode</div></div>'
        )
    tone: Tone = c.tone_if_nonzero if c.value else "muted"
    return (
        f'<div class="card t-{tone}"><div class="n">{c.value}</div>'
        f'<div class="l">{_e(c.label)}</div></div>'
    )


def render_html(report: Report) -> str:
    s = report.summary()
    is_prs = report.mode == "prs"
    source = (
        "GitHub pull requests merged in the period"
        if is_prs
        else "Local git commits reachable from HEAD"
    )
    period = f"{report.since.isoformat()} to {report.until.isoformat()} (UTC, inclusive)"

    cards = [
        _Card("Total changes", s.total, "info"),
        _Card("AI-assisted", s.ai_assisted, "info"),
        _Card("Approved by another person", s.approved_by_other, "good"),
        _Card("Approval on an older commit", s.stale_approval, "warn"),
        _Card("Approved by one of its authors", s.self_approved, "bad"),
        _Card("Merged by an author, no independent approval", s.self_merged_unapproved, "bad"),
        _Card("Checks failed or pending", s.checks_not_passed, "bad"),
        _Card("No checks reported", s.checks_not_reported, "warn"),
        _Card("AI-assisted without independent approval", s.ai_unreviewed, "bad"),
    ]
    if s.total == 0:  # avoid a misleading "info" colour on an empty report
        cards[0] = _Card("Total changes", 0, "muted")

    out: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{_e(_CSP)}">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta name="referrer" content="no-referrer">',
        f"<title>provex evidence report · {_e(report.repo)} · {_e(report.since)} to "
        f"{_e(report.until)}</title>",
        f'<style>{_CSS}</style></head><body><div class="wrap">',
        "<header><div>",
        '<div class="brand"><div class="mark">p</div>provex</div>',
        f"<h1>Evidence report: {_e(report.repo)}</h1>",
        f'<p class="lead">{_e(period)}</p>',
        '</div><dl class="meta">',
        f"<dt>Source</dt><dd>{_e(source)}</dd>",
        f"<dt>Generated</dt><dd>{_e(_iso(report.generated_at))}</dd>",
        f"<dt>Detection rules</dt><dd>{_e(report.rules_source)}</dd>",
        f"<dt>Tool</dt><dd>provex {_e(__version__)}</dd>",
        "</dl></header>",
        '<section class="cards">',
        *(_card(c) for c in cards),
        "</section>",
    ]

    if report.fail_on:
        flagged = report.flagged()
        flags = ", ".join(report.fail_on)
        if flagged:
            labels = ", ".join(label for label, _ in flagged[:20])
            more = f" and {len(flagged) - 20} more" if len(flagged) > 20 else ""
            out.append(
                f'<div class="banner bad"><b>Fail-on ({_e(flags)}): FAILED</b>'
                f"{len(flagged)} row(s): {_e(labels)}{_e(more)}</div>"
            )
        else:
            out.append(
                f'<div class="banner good"><b>Fail-on ({_e(flags)}): passed</b>'
                "no rows raised these flags.</div>"
            )
    for warning in report.warnings:
        out.append(f'<div class="banner warn"><b>Warning:</b>{_e(warning)}</div>')

    out.append("<h2>Changes</h2>")
    if not report.records:
        out.append(
            '<div class="tablewrap"><div class="empty">No changes found in this period.</div></div>'
        )
    else:
        fields = html_fields(report.fields)
        flagged_rows = {label for label, _ in report.flagged()}
        out.append('<div class="tablewrap"><table><thead><tr>')
        out.extend(f"<th>{_e(_MD_HEADERS[f])}</th>" for f in fields)
        out.append("</tr></thead><tbody>")
        for rec in report.records:
            values = row_values(rec)
            cls = ' class="flagged"' if row_label(rec) in flagged_rows else ""
            cells = "".join(f"<td>{_cell(f, values[f])}</td>" for f in fields)
            out.append(f"<tr{cls}>{cells}</tr>")
        out.append("</tbody></table></div>")

    out.append('<h2>Limitations</h2><ul class="lim">')
    out.extend(f"<li>{_e(item)}</li>" for item in limitations(report.mode))
    out.append("</ul>")

    footer = f"Generated by provex {_e(__version__)}."
    if not report.licensed:
        link = f'<a href="{_e(PRICING_URL)}" rel="noopener noreferrer">{_e(PRICING_URL)}</a>'
        notice = _e(LICENSE_NOTICE).replace(_e(PRICING_URL), link)
        footer += f" {notice}"
    out.append(f"<footer>{footer}</footer></div></body></html>")
    return "\n".join(out) + "\n"
