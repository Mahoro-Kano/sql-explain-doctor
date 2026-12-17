"""Input detection, parsing and splitting into analyzable statements."""

from __future__ import annotations

import json
import re
from typing import List, Optional, Tuple

from ..models import Statement
from . import mysql_json, mysql_table, pg_json, pg_text, slowlog

DIALECTS = ("auto", "postgres", "mysql", "slowlog")

_JSON_ROW_RE = re.compile(r"^\s*[\[\]{}]")


class ParseError(ValueError):
    """Raised when input cannot be parsed as an execution plan or slow log."""


def _strip_psql_json(text: str) -> str:
    """Extract JSON from psql output of EXPLAIN (FORMAT JSON)."""
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("[") or s.startswith("{"):
            start = i
            break
    if start is None:
        return text
    body = []
    for ln in lines[start:]:
        if re.match(r"^\(\d+ rows?\)\s*$", ln.strip()):
            break
        body.append(ln)
    return "\n".join(body)


def try_load_json(text: str):
    t = text.strip()
    if not t:
        return None
    for candidate in (t, _strip_psql_json(t)):
        c = candidate.strip()
        if c[:1] in "[{":
            try:
                return json.loads(c)
            except ValueError:
                continue
    return None


def _json_kind(obj) -> Optional[str]:
    if isinstance(obj, list) and obj and isinstance(obj[0], dict) and "Plan" in obj[0]:
        return "pg_json"
    if isinstance(obj, dict):
        if "Plan" in obj and isinstance(obj["Plan"], dict):
            return "pg_json"
        if any(k in obj for k in ("query_block", "query_specifications")):
            return "mysql_json"
    return None


def detect_format(text: str) -> str:
    """Return one of pg_json, mysql_json, pg_text, mysql_table, mysql_slowlog, pg_slowlog."""
    obj = try_load_json(text)
    if obj is not None:
        k = _json_kind(obj)
        if k:
            return k
    if slowlog.is_mysql_slowlog(text):
        return "mysql_slowlog"
    if slowlog.is_pg_slowlog(text):
        return "pg_slowlog"
    if mysql_table.looks_like_mysql_table(text):
        return "mysql_table"
    if pg_text.looks_like_pg_text(text):
        return "pg_text"
    if re.search(r"\bcost=\d", text) and re.search(r"\brows=\d", text):
        return "pg_text"
    raise ParseError(
        "unable to detect input format; expected a PostgreSQL/MySQL EXPLAIN output "
        "or a slow query log (use --dialect to force a dialect)"
    )


def parse(text: str, dialect: str = "auto", source: Optional[str] = None) -> Tuple[str, List[Statement]]:
    """Parse input text. Returns (detected format, statements)."""
    if dialect not in DIALECTS:
        raise ParseError(f"unknown dialect {dialect!r}; choose from {', '.join(DIALECTS)}")
    if not text or not text.strip():
        raise ParseError("empty input")
    fmt = detect_format(text)
    if dialect == "postgres" and fmt not in ("pg_json", "pg_text", "pg_slowlog"):
        raise ParseError(f"input detected as {fmt}, which is not a PostgreSQL format")
    if dialect == "mysql" and fmt not in ("mysql_json", "mysql_table", "mysql_slowlog"):
        raise ParseError(f"input detected as {fmt}, which is not a MySQL format")
    if dialect == "slowlog" and fmt not in ("pg_slowlog", "mysql_slowlog"):
        raise ParseError(f"input detected as {fmt}, which is not a slow query log")

    if fmt == "pg_json":
        stmts = pg_json.parse(try_load_json(text))
    elif fmt == "mysql_json":
        stmts = mysql_json.parse(try_load_json(text))
    elif fmt == "pg_text":
        stmts = pg_text.parse(text)
    elif fmt == "mysql_table":
        stmts = mysql_table.parse(text)
    elif fmt == "mysql_slowlog":
        stmts = slowlog.parse_mysql(text)
    else:
        stmts = slowlog.parse_pg(text)
    if not stmts:
        raise ParseError(f"no statements found in {fmt} input")
    for s in stmts:
        if source and not s.label:
            s.label = source
    return fmt, stmts
