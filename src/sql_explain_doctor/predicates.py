"""Lightweight SQL predicate / clause extraction used for index suggestions.

Dependency-free heuristic extractor: recognises column references in
comparison predicates, LIKE patterns, IN lists, BETWEEN ranges and join
conditions, and classifies them as equality, range or pattern predicates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

IDENT = r'(?:"[^"]+"|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)'
COLREF = rf'(?:(?P<qual>{IDENT})\s*\.\s*)?(?:(?P<mid>{IDENT})\s*\.\s*)?(?P<col>{IDENT})'

_KEYWORDS = {
    "and", "or", "not", "null", "true", "false", "is", "in", "like", "ilike",
    "between", "any", "all", "some", "exists", "case", "when", "then", "else",
    "end", "select", "from", "where", "interval", "cast", "as", "on", "using",
}

_CAST_RE = re.compile(
    r"::\s*[A-Za-z_][\w ]*(?:\[\])?(?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?"
)


def _qual_of(m) -> Optional[str]:
    """Return the table qualifier; for schema.table.column use the table part."""
    gd = m.groupdict()
    if gd.get("mid"):
        return unquote(gd.get("mid"))
    return unquote(gd.get("qual"))


def unquote(ident: Optional[str]) -> Optional[str]:
    if ident is None:
        return None
    ident = ident.strip()
    if len(ident) >= 2 and ident[0] in '"`[' and ident[-1] in '"`]':
        return ident[1:-1]
    return ident


def strip_casts(expr: str) -> str:
    return _CAST_RE.sub("", expr)


@dataclass
class Predicate:
    column: str
    qualifier: Optional[str]
    kind: str  # eq | range | prefix_like | pattern | neq | null
    raw: str = ""
    function_wrapped: bool = False

    @property
    def usable_for_index(self) -> bool:
        return self.kind in ("eq", "range", "prefix_like", "null") and not self.function_wrapped


@dataclass
class JoinCondition:
    left_qual: Optional[str]
    left_col: str
    right_qual: Optional[str]
    right_col: str
    raw: str = ""


def _split_top_level(expr: str) -> List[str]:
    """Split on AND/OR at parenthesis depth 0, respecting quotes."""
    parts: List[str] = []
    buf: List[str] = []
    depth = 0
    i = 0
    in_str: Optional[str] = None
    n = len(expr)
    while i < n:
        ch = expr[i]
        if in_str:
            buf.append(ch)
            if ch == in_str:
                if in_str == "'" and i + 1 < n and expr[i + 1] == "'":
                    buf.append(expr[i + 1])
                    i += 2
                    continue
                in_str = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if depth == 0 and ch.isspace():
            m = re.match(r"\s+(AND|OR)\s+", expr[i:], re.I)
            if m:
                parts.append("".join(buf))
                buf = []
                i += m.end()
                continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p for p in (s.strip() for s in parts) if p]


def _strip_outer_parens(s: str) -> str:
    s = s.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        ok = True
        in_str = None
        for i, ch in enumerate(s):
            if in_str:
                if ch == in_str:
                    in_str = None
                continue
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(s) - 1:
                    ok = False
                    break
        if ok:
            s = s[1:-1].strip()
        else:
            break
    return s


_CMP_RE = re.compile(
    rf'(?<![\w.$"`])(?P<fn>[A-Za-z_]\w*\s*\(\s*)?{COLREF}\s*(?P<close>\))?\s*'
    rf'(?P<op><=|>=|<>|!=|=|<|>|~~\*|~~|!~~\*|!~~|'
    rf'(?i:NOT\s+LIKE|NOT\s+ILIKE|LIKE|ILIKE|NOT\s+IN|IN|IS\s+NOT\s+NULL|IS\s+NULL|IS\s+NOT|IS|BETWEEN))'
    rf'(?P<rhs>.*)$',
    re.S,
)

_REV_RE = re.compile(
    rf"^\s*(?:'(?:[^']|'')*'|[\d.]+)\s*(?P<op><=|>=|=|<|>)\s*{COLREF}\s*$"
)

_COLREF_FULL = re.compile(rf'(?:{IDENT}\s*\.\s*)?(?:{IDENT}\s*\.\s*)?{IDENT}')


def _classify_like(rhs: str) -> str:
    m = re.match(r"\s*(?:[Ee])?'((?:[^']|'')*)'", rhs)
    if not m:
        return "pattern"
    pat = m.group(1)
    if pat.startswith("%") or pat.startswith("_"):
        return "pattern"
    return "prefix_like"


def extract_join_conditions(expr: Optional[str]) -> List[JoinCondition]:
    if not expr:
        return []
    expr = strip_casts(expr)
    out: List[JoinCondition] = []
    for part in _split_top_level(_strip_outer_parens(expr)):
        p = _strip_outer_parens(part)
        m = re.search(
            rf'{COLREF}\s*=\s*(?:(?P<qual2>{IDENT})\s*\.\s*)?(?:(?P<mid2>{IDENT})\s*\.\s*)?(?P<col2>{IDENT})\s*$', p
        )
        if not m:
            continue
        c1 = unquote(m.group("col")) or ""
        c2 = unquote(m.group("col2")) or ""
        if c1.lower() in _KEYWORDS or c2.lower() in _KEYWORDS:
            continue
        if re.fullmatch(r"[\d.]+", c2):
            continue
        out.append(
            JoinCondition(
                left_qual=_qual_of(m),
                left_col=c1,
                right_qual=unquote(m.group("mid2")) if m.groupdict().get("mid2") else unquote(m.group("qual2")),
                right_col=c2,
                raw=p,
            )
        )
    return out


def extract_predicates(expr: Optional[str]) -> List[Predicate]:
    """Extract column predicates from a boolean expression."""
    if not expr:
        return []
    expr = strip_casts(expr)
    out: List[Predicate] = []
    for part in _split_top_level(_strip_outer_parens(expr)):
        p = _strip_outer_parens(part)
        p = re.sub(r"\(\s*SELECT\b.*", "", p, flags=re.I | re.S)
        m = _CMP_RE.search(p)
        if m:
            col = unquote(m.group("col")) or ""
            qual = _qual_of(m)
            fn = m.group("fn")
            if fn and fn.strip(" (").lower() in ("and", "or", "not"):
                fn = None
            if col.lower() in _KEYWORDS:
                continue
            wrapped = bool(fn) and bool(m.group("close"))
            op = re.sub(r"\s+", " ", m.group("op").upper())
            rhs = m.group("rhs")
            if op in ("~~", "LIKE", "~~*", "ILIKE"):
                kind = _classify_like(rhs)
            elif op in ("!~~", "!~~*", "NOT LIKE", "NOT ILIKE", "<>", "!=", "NOT IN"):
                kind = "neq"
            elif op in ("=", "IN"):
                rhs_s = _strip_outer_parens(rhs.strip())
                if (
                    op == "="
                    and _COLREF_FULL.fullmatch(rhs_s)
                    and rhs_s.lower() not in ("true", "false", "null")
                    and not re.fullmatch(r"[\d.]+", rhs_s)
                ):
                    continue  # join condition
                kind = "eq"
            elif op in ("<", ">", "<=", ">=", "BETWEEN"):
                kind = "range"
            elif op in ("IS NULL",):
                kind = "null"
            elif op in ("IS NOT NULL", "IS", "IS NOT"):
                kind = "neq"
            else:
                kind = "neq"
            out.append(
                Predicate(column=col, qualifier=qual, kind=kind, raw=p, function_wrapped=wrapped)
            )
            continue
        m = _REV_RE.match(p)
        if m:
            col = unquote(m.group("col")) or ""
            op = m.group("op")
            kind = "eq" if op == "=" else "range"
            out.append(Predicate(column=col, qualifier=_qual_of(m), kind=kind, raw=p))
    return out


# ---------------------------------------------------------------------------
# SQL statement helpers (slow query logs)
# ---------------------------------------------------------------------------

_CLAUSE_END = (
    r"(?=\b(?:GROUP\s+BY|ORDER\s+BY|HAVING|LIMIT|OFFSET|FOR\s+UPDATE|LOCK\s+IN|"
    r"UNION|RETURNING|ON\s+DUPLICATE)\b|$)"
)


def normalize_sql(sql: str) -> str:
    return re.sub(r"\s+", " ", sql or "").strip().rstrip(";").strip()


def _find_clause(sql: str, keyword_re: str) -> Optional[str]:
    m = re.search(rf"\b{keyword_re}\b(?P<body>.*?){_CLAUSE_END}", sql, re.I | re.S)
    if not m:
        return None
    return m.group("body").strip()


def where_clause(sql: str) -> Optional[str]:
    return _find_clause(sql, "WHERE")


def _split_commas(s: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    buf: List[str] = []
    in_str = None
    for ch in s:
        if in_str:
            buf.append(ch)
            if ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf))
    return parts


def order_by_clause(sql: str) -> List[str]:
    body = _find_clause(sql, r"ORDER\s+BY")
    if not body:
        return []
    return [c.strip() for c in _split_commas(body) if c.strip()]


def group_by_clause(sql: str) -> List[str]:
    body = _find_clause(sql, r"GROUP\s+BY")
    if not body:
        return []
    return [c.strip() for c in _split_commas(body) if c.strip()]


_TABLE_RE = re.compile(
    rf"\b(?:FROM|JOIN|UPDATE|INTO)\s+(?P<t>{IDENT}(?:\s*\.\s*{IDENT})?)"
    rf"(?:\s+(?:AS\s+)?(?!(?:JOIN|LEFT|RIGHT|INNER|OUTER|CROSS|FULL|STRAIGHT_JOIN|WHERE|ON|USING|GROUP|ORDER|"
    rf"LIMIT|HAVING|SET|VALUES|UNION|NATURAL|FOR|WINDOW)\b)(?P<a>{IDENT}))?",
    re.I,
)

_TABLE_STOP = _KEYWORDS | {
    "join", "left", "right", "inner", "outer", "cross", "full", "straight_join",
    "set", "values", "natural", "lateral", "limit", "group", "order", "having",
}


def extract_tables(sql: str) -> Tuple[Dict[str, str], List[str]]:
    """Return (alias -> table, [tables in order]) for a SQL statement."""
    aliases: Dict[str, str] = {}
    tables: List[str] = []
    sql_nc = re.sub(r"'(?:[^']|'')*'", "''", sql or "")

    def add(t: str, a: Optional[str]) -> None:
        if t not in tables:
            tables.append(t)
        aliases[t.split(".")[-1]] = t
        if a:
            aliases[a] = t

    for m in _TABLE_RE.finditer(sql_nc):
        t = ".".join(unquote(x.strip()) or "" for x in m.group("t").split("."))
        a = unquote(m.group("a")) if m.group("a") else None
        if a and a.lower() in _TABLE_STOP:
            a = None
        if t.lower() == "select":
            continue
        add(t, a)
    fm = re.search(
        r"\bFROM\b(?P<body>.*?)(?=\bWHERE\b|\bGROUP\s+BY\b|\bORDER\s+BY\b|\bLIMIT\b|$)",
        sql_nc, re.I | re.S,
    )
    if fm and "," in fm.group("body") and "(" not in fm.group("body"):
        for item in _split_commas(fm.group("body"))[1:]:
            toks = item.strip().split()
            if not toks:
                continue
            t = ".".join(unquote(x) or "" for x in toks[0].split("."))
            a = None
            if len(toks) >= 2 and toks[-1].lower() not in _TABLE_STOP:
                a = unquote(toks[-1])
            elif len(toks) == 3 and toks[1].lower() == "as":
                a = unquote(toks[2])
            add(t, a)
    return aliases, tables


def parse_sort_key(key: str) -> Tuple[Optional[str], str, str]:
    """Parse 'o.created_at DESC' -> (qualifier, column, direction)."""
    k = strip_casts(key.strip())
    direction = ""
    m = re.search(r"\s+(ASC|DESC)\b", k, re.I)
    if m:
        direction = m.group(1).upper()
        k = (k[: m.start()] + k[m.end():]).strip()
    k = re.sub(r"\s+NULLS\s+(FIRST|LAST)\b", "", k, flags=re.I).strip()
    k = _strip_outer_parens(k)
    mm = re.fullmatch(rf'(?:(?P<qual>{IDENT})\s*\.\s*)?(?:(?P<mid>{IDENT})\s*\.\s*)?(?P<col>{IDENT})', k)
    if not mm:
        return None, "", direction
    return _qual_of(mm), unquote(mm.group("col")) or "", direction


def split_sort_keys(keys) -> List[str]:
    if keys is None:
        return []
    if isinstance(keys, (list, tuple)):
        return [str(k) for k in keys]
    return [k.strip() for k in _split_commas(str(keys)) if k.strip()]
