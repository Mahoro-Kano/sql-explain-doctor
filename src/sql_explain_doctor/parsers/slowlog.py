"""Parsers for MySQL and PostgreSQL slow query logs."""

from __future__ import annotations

import re
from typing import List, Optional

from ..models import SlowQuery, Statement

_MYSQL_HEADER_RE = re.compile(r"^#\s+(Time|User@Host|Query_time|administrator command):", re.M)
_MYSQL_QT_RE = re.compile(
    r"^#\s+Query_time:\s+(?P<qt>[\d.]+)\s+Lock_time:\s+(?P<lt>[\d.]+)\s+"
    r"Rows_sent:\s+(?P<sent>\d+)\s+Rows_examined:\s+(?P<exam>\d+)(?P<rest>.*)$"
)
_PG_DUR_RE = re.compile(
    r"duration:\s+(?P<ms>[\d.]+)\s*ms\s+(?:(?P<kind>statement|execute\s+[^:]+|parse\s+[^:]+|bind\s+[^:]+):)\s?(?P<sql>.*)$"
)


def is_mysql_slowlog(text: str) -> bool:
    return bool(_MYSQL_HEADER_RE.search(text)) and bool(re.search(r"^#\s+Query_time:", text, re.M))


def is_pg_slowlog(text: str) -> bool:
    return bool(re.search(r"duration:\s+[\d.]+\s*ms\s+(statement|execute|parse|bind)", text))


def _clean_sql(sql: str) -> str:
    lines = []
    for ln in sql.splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^(SET\s+timestamp=\d+;?|use\s+\S+;?)$", s, re.I):
            continue
        if s.startswith("#"):
            continue
        lines.append(ln.rstrip())
    return "\n".join(lines).strip()


def parse_mysql(text: str) -> List[Statement]:
    out: List[Statement] = []
    lines = text.splitlines()
    i = 0
    n = len(lines)
    cur_time: Optional[str] = None
    cur_user: Optional[str] = None
    while i < n:
        ln = lines[i]
        m = re.match(r"^#\s+Time:\s+(.*)$", ln)
        if m:
            cur_time = m.group(1).strip()
            i += 1
            continue
        m = re.match(r"^#\s+User@Host:\s+(\S+)", ln)
        if m:
            cur_user = m.group(1)
            i += 1
            continue
        m = _MYSQL_QT_RE.match(ln)
        if m:
            start_line = i + 1
            rest = m.group("rest") or ""
            flags = {}
            for kv in re.finditer(r"(\w+):\s+(\S+)", rest):
                flags[kv.group(1)] = kv.group(2)
            i += 1
            body: List[str] = []
            while i < n and not lines[i].startswith("# Time:") and not lines[i].startswith("# User@Host:") \
                    and not _MYSQL_QT_RE.match(lines[i]):
                body.append(lines[i])
                i += 1
            sql = _clean_sql("\n".join(body))
            if not sql:
                continue
            db = None
            for b in body:
                dm = re.match(r"^\s*use\s+`?([\w$]+)`?\s*;", b, re.I)
                if dm:
                    db = dm.group(1)
            q = SlowQuery(
                dialect="mysql",
                sql=sql,
                duration_ms=float(m.group("qt")) * 1000.0,
                lock_time_ms=float(m.group("lt")) * 1000.0,
                rows_sent=int(m.group("sent")),
                rows_examined=int(m.group("exam")),
                timestamp=cur_time,
                user=cur_user,
                database=db,
                flags=flags,
                line=start_line,
            )
            out.append(Statement(kind="slowlog", dialect="mysql", format="mysql_slowlog", slow_query=q, query=sql))
            continue
        i += 1
    return out


def parse_pg(text: str) -> List[Statement]:
    out: List[Statement] = []
    lines = text.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        m = _PG_DUR_RE.search(ln)
        if not m:
            i += 1
            continue
        start_line = i + 1
        prefix = ln[: m.start()]
        body = [m.group("sql")]
        i += 1
        while i < n and not _PG_DUR_RE.search(lines[i]) and not re.match(
                r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}", lines[i]) and not lines[i].lstrip().startswith(
                ("DETAIL:", "HINT:", "STATEMENT:", "CONTEXT:")):
            body.append(lines[i])
            i += 1
        sql = "\n".join(body).strip()
        pm = re.search(r"\bparameters:\s*(.*)$", sql)
        if pm:
            sql = sql[: pm.start()].rstrip().rstrip(",")
        ts = None
        tm = re.match(r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T][\d:.]+)", prefix)
        if tm:
            ts = tm.group("ts")
        um = re.search(r"user=([^,\s]+)", prefix)
        dm = re.search(r"db=([^,\s]+)", prefix)
        if not um or not dm:
            ud = re.search(r"(?:^|\s|\])(?P<u>[^\s\[\]=]+)@(?P<d>[^\s\[\]=]+)\s", prefix + " ")
            if ud:
                um = um or ud.group("u")
                dm = dm or ud.group("d")
        if not sql:
            continue
        q = SlowQuery(
            dialect="postgres",
            sql=sql,
            duration_ms=float(m.group("ms")),
            timestamp=ts,
            user=um.group(1) if hasattr(um, "group") else um,
            database=dm.group(1) if hasattr(dm, "group") else dm,
            line=start_line,
        )
        if m.group("kind") and not m.group("kind").startswith("statement"):
            q.flags["kind"] = m.group("kind")
        out.append(Statement(kind="slowlog", dialect="postgres", format="pg_slowlog", slow_query=q, query=sql))
    return out
