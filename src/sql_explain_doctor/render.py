"""Render analysis results as text, Markdown or JSON."""

from __future__ import annotations

import json
import os
import sys
from typing import List, Optional

from .analyzer import AnalysisResult
from .models import Statement
from .scoring import grade_label

FORMATS = ("text", "markdown", "json")
FENCE = "```"

_COLORS = {
    "critical": "\033[1;35m",
    "high": "\033[1;31m",
    "medium": "\033[33m",
    "low": "\033[36m",
    "info": "\033[2m",
    "good": "\033[1;32m",
    "bold": "\033[1m",
    "reset": "\033[0m",
}


class _Palette:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def __call__(self, text: str, key: str) -> str:
        if not self.enabled or key not in _COLORS:
            return text
        return _COLORS[key] + text + _COLORS["reset"]


def color_enabled(no_color: bool, stream=None) -> bool:
    if no_color or os.environ.get("NO_COLOR"):
        return False
    stream = stream or sys.stdout
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _score_key(score: int) -> str:
    if score >= 75:
        return "good"
    if score >= 40:
        return "medium"
    return "high"


def _bar(score: int, width: int = 20) -> str:
    filled = int(round(score / 100 * width))
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def _short(sql: Optional[str], n: int = 120) -> str:
    if not sql:
        return ""
    s = " ".join(sql.split())
    return s if len(s) <= n else s[: n - 3] + "..."


def _stmt_title(s: Statement, i: int) -> str:
    kind = "Slow query" if s.kind == "slowlog" else "Plan"
    return "%s #%d (%s, %s)" % (kind, i, s.dialect, s.format)


def _stmt_meta(s: Statement) -> List[str]:
    meta = []
    if s.execution_time_ms is not None:
        meta.append("execution time %.3f ms" % s.execution_time_ms)
    if s.planning_time_ms is not None:
        meta.append("planning time %.3f ms" % s.planning_time_ms)
    if s.slow_query is not None:
        q = s.slow_query
        if q.duration_ms is not None:
            meta.append("duration %.3f ms" % q.duration_ms)
        if q.rows_examined is not None:
            meta.append("rows examined %s" % q.rows_examined)
        if q.rows_sent is not None:
            meta.append("rows sent %s" % q.rows_sent)
        if q.lock_time_ms:
            meta.append("lock time %.3f ms" % q.lock_time_ms)
    return meta


def render_text(result: AnalysisResult, color: bool = False) -> str:
    c = _Palette(color)
    out: List[str] = []
    out.append(c("sql-explain-doctor report", "bold"))
    out.append("=" * 60)
    score = result.score
    out.append("Overall health: %s %d/100  grade %s (%s)" % (
        _bar(score), score, c(result.grade, _score_key(score)), grade_label(result.grade)))
    stmts = result.statements
    out.append("Sources: %d   Statements: %d   Findings: %d" % (
        len(result.sources), len(stmts), sum(len(s.findings) for s in stmts)))
    for src in result.sources:
        out.append("")
        out.append(c("Source: %s" % src.source, "bold") + ("  [format: %s]" % src.format if not src.error else ""))
        if src.error:
            out.append("  ERROR: %s" % src.error)
            continue
        for i, s in enumerate(src.statements, 1):
            out.append("-" * 60)
            out.append("%s  score %s %d/100 grade %s" % (
                _stmt_title(s, i), _bar(s.score, 10), s.score, c(s.grade, _score_key(s.score))))
            meta = _stmt_meta(s)
            if meta:
                out.append("  " + ", ".join(meta))
            if s.query:
                out.append("  SQL: " + _short(s.query))
            if s.findings:
                out.append("  Bottlenecks (most severe first):")
                for j, f in enumerate(s.findings, 1):
                    tag = c("[%-8s]" % f.severity.upper(), f.severity)
                    where = " @ %s" % f.node if f.node else ""
                    out.append("   %d. %s %s%s" % (j, tag, f.title, where))
                    out.append("      %s" % f.message)
                    if f.recommendation:
                        out.append("      -> %s" % f.recommendation)
            else:
                out.append("  No performance problems detected.")
            if s.index_suggestions:
                out.append("  Index suggestions:")
                for sug in s.index_suggestions:
                    out.append("   * %s" % sug.sql)
                    out.append("     reason: %s" % sug.reason)
    out.append("")
    return "\n".join(out)


def _md(text: Optional[str]) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def render_markdown(result: AnalysisResult) -> str:
    out: List[str] = []
    score = result.score
    out.append("# sql-explain-doctor report")
    out.append("")
    out.append("**Overall health:** %d/100 (grade %s, %s)" % (score, result.grade, grade_label(result.grade)))
    stmts = result.statements
    out.append("")
    out.append("| Sources | Statements | Findings | Index suggestions |")
    out.append("| ---: | ---: | ---: | ---: |")
    out.append("| %d | %d | %d | %d |" % (len(result.sources), len(stmts), sum(len(s.findings) for s in stmts),
                                         sum(len(s.index_suggestions) for s in stmts)))
    for src in result.sources:
        out.append("")
        out.append("## Source: `%s`" % src.source)
        if src.error:
            out.append("")
            out.append("> **Error:** %s" % _md(src.error))
            continue
        out.append("")
        out.append("Detected format: `%s`" % src.format)
        for i, s in enumerate(src.statements, 1):
            out.append("")
            out.append("### %s - score %d/100 (grade %s)" % (_stmt_title(s, i), s.score, s.grade))
            meta = _stmt_meta(s)
            if meta:
                out.append("")
                out.append(", ".join(meta))
            if s.query:
                out.append("")
                out.append(FENCE + "sql")
                out.append(s.query.strip())
                out.append(FENCE)
            out.append("")
            if s.findings:
                out.append("#### Bottlenecks")
                out.append("")
                out.append("| # | Severity | Finding | Location | Details |")
                out.append("| ---: | --- | --- | --- | --- |")
                for j, f in enumerate(s.findings, 1):
                    out.append("| %d | %s | %s | %s | %s |" % (
                        j, f.severity.upper(), _md(f.title), _md(f.node or ""), _md(f.message)))
                recs: List[str] = []
                for f in s.findings:
                    if f.recommendation and f.recommendation not in recs:
                        recs.append(f.recommendation)
                if recs:
                    out.append("")
                    out.append("**Recommendations:**")
                    out.append("")
                    for r in recs:
                        out.append("- %s" % r)
            else:
                out.append("No performance problems detected.")
            if s.index_suggestions:
                out.append("")
                out.append("#### Index suggestions")
                out.append("")
                out.append(FENCE + "sql")
                for sug in s.index_suggestions:
                    out.append(sug.sql)
                out.append(FENCE)
                out.append("")
                for sug in s.index_suggestions:
                    out.append("- `%s`: %s" % (sug.name, sug.reason))
    out.append("")
    return "\n".join(out)


def render_json(result: AnalysisResult) -> str:
    return json.dumps(result.to_dict(), indent=2, ensure_ascii=False) + "\n"


def render(result: AnalysisResult, fmt: str = "text", color: bool = False) -> str:
    if fmt == "json":
        return render_json(result)
    if fmt == "markdown":
        return render_markdown(result)
    if fmt == "text":
        return render_text(result, color=color)
    raise ValueError("unknown format %r" % fmt)
