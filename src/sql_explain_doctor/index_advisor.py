"""Generate CREATE INDEX suggestions from plan nodes and SQL text."""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from .models import IndexSuggestion, PlanNode, Statement
from .predicates import (
    extract_join_conditions,
    extract_predicates,
    extract_tables,
    group_by_clause,
    order_by_clause,
    parse_sort_key,
    unquote,
    where_clause,
)

_MYSQL_SCHEMA_RE = re.compile(r'`[^`]+`\.(?=`[^`]+`\.)')

_KIND_ORDER = {"eq": 0, "null": 0, "join": 1, "range": 2, "prefix_like": 2, "sort": 3}


class _Collector:
    def __init__(self, dialect: str) -> None:
        self.dialect = dialect
        # table -> column(lower) -> (column, kind, reason sources)
        self.cols: Dict[str, Dict[str, Tuple[str, str, List[str]]]] = {}
        self.table_order: List[str] = []

    def add(self, table: Optional[str], column: str, kind: str, source: str) -> None:
        if not table or not column:
            return
        table = table.strip().strip('"`')
        column = column.strip().strip('"`')
        if not table or not column or column == "*":
            return
        if table not in self.cols:
            self.cols[table] = {}
            self.table_order.append(table)
        key = column.lower()
        existing = self.cols[table].get(key)
        if existing is None:
            self.cols[table][key] = (column, kind, [source])
        else:
            col, k, srcs = existing
            if _KIND_ORDER.get(kind, 9) < _KIND_ORDER.get(k, 9):
                k = kind
            if source not in srcs:
                srcs.append(source)
            self.cols[table][key] = (col, k, srcs)

    def build(self) -> List[IndexSuggestion]:
        out: List[IndexSuggestion] = []
        for table in self.table_order:
            items = list(self.cols[table].values())
            items.sort(key=lambda it: _KIND_ORDER.get(it[1], 9))
            cols = [it[0] for it in items]
            if not cols:
                continue
            reasons = []
            kinds = {it[1] for it in items}
            srcs: List[str] = []
            for it in items:
                for s in it[2]:
                    if s not in srcs:
                        srcs.append(s)
            if kinds & {"eq", "null", "join"}:
                reasons.append("equality/join columns first")
            if kinds & {"range", "prefix_like"}:
                reasons.append("range/prefix columns after equality columns")
            if "sort" in kinds:
                reasons.append("ORDER BY/GROUP BY columns last to avoid a sort")
            reason = "; ".join(srcs)
            if reasons:
                reason += " (" + ", ".join(reasons) + ")"
            out.append(IndexSuggestion(table=table, columns=cols, reason=reason, dialect=self.dialect, sources=srcs))
        return out


def _resolve(qual: Optional[str], default: Optional[str], aliases: Dict[str, str]) -> Optional[str]:
    if qual:
        q = unquote(qual) or qual
        return aliases.get(q, q)
    return default


def _node_aliases(stmt: Statement) -> Dict[str, str]:
    aliases: Dict[str, str] = {}
    for n in stmt.nodes():
        if n.relation:
            aliases[n.relation] = n.relation
            if n.alias:
                aliases[n.alias] = n.relation
    if stmt.query:
        a, _ = extract_tables(stmt.query)
        aliases.update(a)
    return aliases


def _base_table(node: PlanNode) -> Optional[str]:
    return node.relation or node.alias


def _add_predicates(col: _Collector, expr: Optional[str], default_table: Optional[str],
                    aliases: Dict[str, str], source: str) -> bool:
    added = False
    for p in extract_predicates(expr):
        if not p.usable_for_index:
            continue
        t = _resolve(p.qualifier, default_table, aliases)
        col.add(t, p.column, p.kind, source)
        added = True
    return added


def _add_joins(col: _Collector, expr: Optional[str], default_table: Optional[str],
               aliases: Dict[str, str], source: str) -> None:
    for j in extract_join_conditions(expr):
        lt = _resolve(j.left_qual, None, aliases)
        rt = _resolve(j.right_qual, None, aliases)
        if lt is None and rt is None:
            lt = default_table
        if lt is not None:
            col.add(lt, j.left_col, "join", source)
        if rt is not None:
            col.add(rt, j.right_col, "join", source)
        if lt is None and rt is not None and default_table and default_table != rt:
            col.add(default_table, j.left_col, "join", source)


def _add_sort_keys(col: _Collector, keys: List[str], default_table: Optional[str],
                   aliases: Dict[str, str], source: str) -> None:
    parsed = [parse_sort_key(k) for k in keys]
    quals = {q for q, c, d in parsed if q}
    for q, c, d in parsed:
        if not c:
            continue
        t = _resolve(q, default_table if len(quals) <= 1 else None, aliases)
        if t is None and len(set(aliases.values())) == 1:
            t = list(aliases.values())[0]
        col.add(t, c, "sort", source)


def _single_table(stmt: Statement) -> Optional[str]:
    tables = []
    for n in stmt.nodes():
        if n.relation and n.relation not in tables:
            tables.append(n.relation)
    return tables[0] if len(tables) == 1 else None


def suggest_for_plan(stmt: Statement) -> List[IndexSuggestion]:
    col = _Collector(stmt.dialect)
    aliases = _node_aliases(stmt)
    single = _single_table(stmt)
    for n in stmt.nodes():
        base = _base_table(n) or single
        if stmt.dialect == "postgres":
            seq = n.node_type in ("Seq Scan", "Parallel Seq Scan")
            removed = n.rows_removed_by_filter or 0
            if n.filter and (seq or removed >= 100):
                _add_predicates(col, n.filter, base, aliases,
                                "filter on %s is not supported by an index" % (n.label,))
                _add_joins(col, n.filter, base, aliases, "join condition in filter on %s" % (n.label,))
            if n.index_cond and n.node_type.startswith("Bitmap") is False and n.filter and seq:
                pass
            # join conditions where the inner side is scanned repeatedly
            for expr, what in ((n.join_filter, "join filter"), (n.hash_cond, "hash condition"),
                               (n.merge_cond, "merge condition"), (n.index_cond, "index condition")):
                if expr and what != "index condition":
                    loops = n.actual_loops or 1
                    if n.join_filter == expr or loops > 1 or n.node_type in ("Nested Loop",):
                        _add_joins(col, expr, base, aliases, "%s on %s" % (what, n.label))
            if n.node_type in ("Nested Loop",):
                inner = n.children[-1] if len(n.children) >= 2 else None
                if inner is not None:
                    for c in inner.walk():
                        cb = _base_table(c)
                        if c.filter and c.node_type.endswith("Seq Scan"):
                            _add_predicates(col, c.filter, cb, aliases,
                                            "inner side of Nested Loop scans %s repeatedly" % (c.label,))
                        if c.join_filter:
                            _add_joins(col, c.join_filter, cb, aliases, "join filter on %s" % c.label)
                if n.join_filter:
                    _add_joins(col, n.join_filter, None, aliases, "join filter on Nested Loop")
            if n.node_type in ("Sort", "Incremental Sort"):
                disk = (n.sort_space_type or "").lower() == "disk" or "external" in (n.sort_method or "").lower()
                if disk and n.sort_keys:
                    child_tables = [c.relation for c in n.walk() if c.relation]
                    dt = single or (child_tables[0] if len(set(child_tables)) == 1 else None)
                    _add_sort_keys(col, n.sort_keys, dt, aliases, "sort on disk (%s)" % n.label)
        else:
            access = (n.access_type or "").lower()
            cond = n.attached_condition if n.attached_condition and not n.attached_condition.startswith("(condition in") else None
            full = access in ("all", "index")
            low_filtered = n.filtered_pct is not None and n.filtered_pct < 50
            if n.node_type == "Table" and (full or (n.key is None and cond)):
                if cond:
                    cond = _MYSQL_SCHEMA_RE.sub("", cond)
                    _add_predicates(col, cond, base, aliases,
                                    "%s has no usable index for its WHERE condition" % n.label)
                    _add_joins(col, cond, base, aliases, "join condition on %s" % n.label)
                elif full and n.key is None and not n.possible_keys:
                    pass
            if n.using_filesort or n.using_temporary:
                pass
    # filesort / temporary: use query text if available, otherwise nothing column-specific
    if stmt.query:
        _add_from_sql(col, stmt.query, stmt, only_sort=True)
    return col.build()


def _add_from_sql(col: _Collector, sql: str, stmt: Statement, only_sort: bool = False) -> None:
    aliases, tables = extract_tables(sql)
    default = tables[0] if len(tables) == 1 else None
    if not only_sort:
        w = where_clause(sql)
        if w:
            _add_predicates(col, w, default, aliases, "WHERE clause filters rows")
            _add_joins(col, w, default, aliases, "JOIN condition in WHERE clause")
        for m in re.finditer(r"\bON\s+(?P<c>.*?)(?=\b(?:JOIN|WHERE|LEFT|RIGHT|INNER|GROUP\s+BY|ORDER\s+BY|LIMIT)\b|$)",
                             sql, re.I | re.S):
            _add_joins(col, m.group("c"), default, aliases, "JOIN ... ON condition")
    order = order_by_clause(sql)
    group = group_by_clause(sql)
    needs_sort = True
    if stmt.kind == "plan":
        needs_sort = any(n.using_filesort or n.using_temporary or
                         (n.sort_space_type or "").lower() == "disk" for n in stmt.nodes())
    if needs_sort:
        if order:
            _add_sort_keys(col, order, default, aliases, "ORDER BY requires a sort")
        if group:
            _add_sort_keys(col, group, default, aliases, "GROUP BY requires a temporary table/sort")


def suggest_for_slowlog(stmt: Statement) -> List[IndexSuggestion]:
    col = _Collector(stmt.dialect)
    sql = stmt.query or ""
    aliases, tables = extract_tables(sql)
    default = tables[0] if len(tables) == 1 else None
    w = where_clause(sql)
    if w:
        _add_predicates(col, w, default, aliases, "WHERE clause filters rows")
        _add_joins(col, w, default, aliases, "JOIN condition in WHERE clause")
    for m in re.finditer(r"\bON\s+(?P<c>.*?)(?=\b(?:JOIN|WHERE|LEFT|RIGHT|INNER|GROUP\s+BY|ORDER\s+BY|LIMIT)\b|$)",
                         sql, re.I | re.S):
        _add_joins(col, m.group("c"), default, aliases, "JOIN ... ON condition")
    order = order_by_clause(sql)
    group = group_by_clause(sql)
    if order:
        _add_sort_keys(col, order, default, aliases, "ORDER BY may require a sort")
    if group:
        _add_sort_keys(col, group, default, aliases, "GROUP BY may require a temporary table")
    return col.build()


def suggest(stmt: Statement) -> List[IndexSuggestion]:
    if stmt.kind == "slowlog":
        res = suggest_for_slowlog(stmt)
    else:
        res = suggest_for_plan(stmt)
    # dedupe identical
    seen = set()
    out = []
    for s in res:
        k = (s.table.lower(), tuple(c.lower() for c in s.columns))
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
    return out
