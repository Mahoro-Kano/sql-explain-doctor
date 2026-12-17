"""High-level analysis pipeline: parse -> diagnose -> suggest -> score."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import __version__, index_advisor, rules, scoring
from .models import Statement
from .parsers import parse


@dataclass
class SourceResult:
    source: str
    format: str
    statements: List[Statement] = field(default_factory=list)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "format": self.format,
            "error": self.error,
            "statements": [_statement_dict(s, i) for i, s in enumerate(self.statements, 1)],
        }


@dataclass
class AnalysisResult:
    sources: List[SourceResult] = field(default_factory=list)

    @property
    def statements(self) -> List[Statement]:
        return [s for src in self.sources for s in src.statements]

    @property
    def score(self) -> int:
        return scoring.overall_score([s.score for s in self.statements])

    @property
    def grade(self) -> str:
        return scoring.grade_for(self.score)

    @property
    def errors(self) -> List[SourceResult]:
        return [s for s in self.sources if s.error]

    def to_dict(self) -> Dict[str, Any]:
        stmts = self.statements
        return {
            "tool": "sql-explain-doctor",
            "version": __version__,
            "overall_score": self.score,
            "overall_grade": self.grade,
            "summary": {
                "sources": len(self.sources),
                "statements": len(stmts),
                "findings": sum(len(s.findings) for s in stmts),
                "index_suggestions": sum(len(s.index_suggestions) for s in stmts),
                "errors": len(self.errors),
            },
            "sources": [s.to_dict() for s in self.sources],
        }


def _node_dict(n) -> Dict[str, Any]:
    d: Dict[str, Any] = {"node": n.label}
    for k in ("plan_rows", "actual_rows", "actual_loops", "access_type", "key"):
        v = getattr(n, k)
        if v is not None:
            d[k] = v
    if n.children:
        d["children"] = [_node_dict(c) for c in n.children]
    return d


def _statement_dict(s: Statement, idx: int) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "index": idx,
        "kind": s.kind,
        "dialect": s.dialect,
        "format": s.format,
        "score": s.score,
        "grade": s.grade,
    }
    if s.query:
        d["query"] = s.query
    if s.planning_time_ms is not None:
        d["planning_time_ms"] = s.planning_time_ms
    if s.execution_time_ms is not None:
        d["execution_time_ms"] = s.execution_time_ms
    if s.slow_query is not None:
        q = s.slow_query
        d["slow_query"] = {
            "duration_ms": q.duration_ms,
            "lock_time_ms": q.lock_time_ms,
            "rows_sent": q.rows_sent,
            "rows_examined": q.rows_examined,
            "timestamp": q.timestamp,
            "user": q.user,
            "database": q.database,
            "line": q.line,
        }
    if s.root is not None:
        d["plan"] = [_node_dict(c) for c in s.root.children] if s.root.node_type == "MySQL plan" else _node_dict(s.root)
    d["findings"] = [f.to_dict() for f in s.findings]
    d["index_suggestions"] = [i.to_dict() for i in s.index_suggestions]
    return d


def analyze_statement(stmt: Statement) -> Statement:
    stmt.findings = rules.evaluate(stmt)
    stmt.index_suggestions = index_advisor.suggest(stmt)
    stmt.score = scoring.score_findings(stmt.findings)
    stmt.grade = scoring.grade_for(stmt.score)
    return stmt


def analyze_text(text: str, dialect: str = "auto", source: str = "<stdin>") -> SourceResult:
    fmt, stmts = parse(text, dialect=dialect, source=source)
    for s in stmts:
        analyze_statement(s)
    return SourceResult(source=source, format=fmt, statements=stmts)
