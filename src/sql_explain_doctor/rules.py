"""Diagnostic rules for execution plans and slow query logs."""

from __future__ import annotations

import re
from typing import List, Optional

from .models import Finding, PlanNode, Statement

SEQ_SCAN_MIN_ROWS = 1000
ESTIMATE_RATIO = 10.0
ESTIMATE_MIN_ROWS = 100
FILTER_REMOVED_MIN = 1000
NESTED_LOOP_MIN_LOOPS = 100
LOW_CACHE_HIT_RATIO = 0.90
CACHE_MIN_READ_BLOCKS = 100
SLOW_MS_MEDIUM = 1000.0
SLOW_MS_HIGH = 5000.0
EXAMINE_RATIO = 100.0


def _fmt(n: Optional[float]) -> str:
    if n is None:
        return "?"
    if float(n).is_integer():
        return "{:,}".format(int(n))
    return "{:,.2f}".format(n)


def _rows_of(n: PlanNode) -> float:
    vals = [v for v in (n.plan_rows, n.actual_rows) if v is not None]
    return max(vals) if vals else 0.0


def _pg_rules(stmt: Statement) -> List[Finding]:
    out: List[Finding] = []
    nodes = stmt.nodes()
    for n in nodes:
        if n.never_executed:
            continue
        rows = _rows_of(n)
        # 1. sequential scan
        if n.node_type in ("Seq Scan", "Parallel Seq Scan"):
            removed = n.rows_removed_by_filter or 0
            if rows >= 100000 or removed >= 100000:
                sev = "high"
            elif rows >= SEQ_SCAN_MIN_ROWS or removed >= SEQ_SCAN_MIN_ROWS:
                sev = "medium"
            else:
                sev = "low"
            msg = "Sequential scan reads the whole table %s (about %s rows per loop)." % (
                n.relation or "?", _fmt(rows))
            if n.filter:
                msg += " Filter: %s." % n.filter
            out.append(Finding(
                rule="seq_scan", severity=sev, title="Full table scan (Seq Scan)", message=msg,
                evidence={"relation": n.relation, "plan_rows": n.plan_rows, "actual_rows": n.actual_rows,
                          "filter": n.filter, "rows_removed_by_filter": n.rows_removed_by_filter},
                node=n.label,
                recommendation="Consider an index on the filtered/joined columns of %s if the scan "
                               "discards most rows." % (n.relation or "the table"),
                impact=rows + removed,
            ))
        # 2. estimation error
        if n.plan_rows is not None and n.actual_rows is not None and n.node_type not in (
                "Aggregate", "Sort", "Incremental Sort", "Limit", "Materialize", "Gather", "Gather Merge",
                "Unique", "Hash", "Memoize"):
            est, act = n.plan_rows, n.actual_rows
            hi, lo = max(est, act), min(est, act)
            if hi >= ESTIMATE_MIN_ROWS:
                ratio = hi / max(lo, 1.0)
                if ratio >= ESTIMATE_RATIO:
                    sev = "high" if ratio >= 100 else "medium"
                    direction = "underestimated" if act > est else "overestimated"
                    out.append(Finding(
                        rule="row_estimate_mismatch", severity=sev,
                        title="Row estimate off by %.0fx" % ratio,
                        message="The planner %s rows for %s: estimated %s, actual %s (%.0fx off). "
                                "Bad estimates lead to poor join/scan choices." % (
                                    direction, n.label, _fmt(est), _fmt(act), ratio),
                        evidence={"plan_rows": est, "actual_rows": act, "ratio": round(ratio, 1)},
                        node=n.label,
                        recommendation="Run ANALYZE on the involved table(s), consider extended statistics "
                                       "(CREATE STATISTICS) for correlated columns, or raise the statistics target.",
                        impact=hi,
                    ))
        # 3. disk sort / temp spill
        sort_disk = (n.sort_space_type or "").lower() == "disk" or "external" in (n.sort_method or "").lower()
        hash_spill = (n.hash_batches or 1) > 1
        if sort_disk:
            out.append(Finding(
                rule="disk_sort", severity="high", title="Sort spilled to disk",
                message="%s used '%s'%s, which writes temporary files to disk and is much slower than an "
                        "in-memory sort." % (n.label, n.sort_method or "external sort",
                                             " (%s kB on disk)" % _fmt(n.sort_space_used_kb)
                                             if n.sort_space_used_kb else ""),
                evidence={"sort_method": n.sort_method, "sort_space_type": n.sort_space_type,
                          "sort_space_used_kb": n.sort_space_used_kb, "sort_keys": n.sort_keys},
                node=n.label,
                recommendation="Increase work_mem for this query, or add an index matching the ORDER BY "
                               "columns so rows are read in order.",
                impact=(n.sort_space_used_kb or 0) * 10 + _rows_of(n),
            ))
        elif hash_spill or (n.temp_written_blocks or 0) > 0 and n.node_type in ("Hash", "HashAggregate", "Aggregate", "Materialize", "CTE Scan"):
            out.append(Finding(
                rule="temp_spill", severity="medium", title="Operation spilled to temporary files",
                message="%s wrote %s temporary blocks%s." % (
                    n.label, _fmt(n.temp_written_blocks or 0),
                    " in %d hash batches" % n.hash_batches if hash_spill else ""),
                evidence={"temp_written_blocks": n.temp_written_blocks, "hash_batches": n.hash_batches,
                          "disk_usage_kb": n.disk_usage_kb},
                node=n.label,
                recommendation="Increase work_mem or reduce the number of rows processed before this step.",
                impact=(n.temp_written_blocks or 0) * 8,
            ))
        # 4. nested loop amplification
        if n.node_type in ("Nested Loop",):
            inner = n.children[-1] if len(n.children) >= 2 else None
            if inner is not None and not inner.never_executed:
                loops = inner.actual_loops or 1
                inner_rows = inner.actual_rows if inner.actual_rows is not None else (inner.plan_rows or 0)
                # Actual Rows is per loop; Rows Removed by Filter is already a total over all loops.
                rescanned = loops * inner_rows + (inner.rows_removed_by_filter or 0)
                inner_seq = any(c.node_type.endswith("Seq Scan") for c in inner.walk())
                if loops >= NESTED_LOOP_MIN_LOOPS and (inner_seq or rescanned >= 10000 or inner.join_filter):
                    sev = "high" if loops >= 10000 or rescanned >= 1e6 else "medium"
                    out.append(Finding(
                        rule="nested_loop_amplification", severity=sev, title="Nested Loop amplification",
                        message="The inner side (%s) of a Nested Loop was executed %s times%s, examining about "
                                "%s rows in total." % (inner.label, _fmt(loops),
                                                       " with a sequential scan" if inner_seq else "",
                                                       _fmt(rescanned)),
                        evidence={"inner_node": inner.label, "actual_loops": loops,
                                  "inner_seq_scan": inner_seq, "rows_examined_total": rescanned},
                        node=n.label,
                        recommendation="Index the inner table's join column(s), or check row estimates: a hash "
                                       "or merge join may be cheaper for large inputs.",
                        impact=rescanned,
                    ))
            if n.rows_removed_by_join_filter and n.rows_removed_by_join_filter >= FILTER_REMOVED_MIN:
                out.append(Finding(
                    rule="join_filter_discard", severity="medium", title="Join filter discards many rows",
                    message="Nested Loop join filter removed %s rows, meaning join candidates were produced "
                            "and then thrown away." % _fmt(n.rows_removed_by_join_filter),
                    evidence={"join_filter": n.join_filter, "rows_removed_by_join_filter": n.rows_removed_by_join_filter},
                    node=n.label,
                    recommendation="Add an index on the join columns so the join condition can be used as an index condition.",
                    impact=n.rows_removed_by_join_filter,
                ))
        # 6. filter discard / missing index
        removed = n.rows_removed_by_filter or 0
        if removed >= FILTER_REMOVED_MIN and n.filter:
            kept = (n.actual_rows or 0)
            total = removed + kept
            discard = removed / total if total else 0
            if discard >= 0.5:
                sev = "high" if removed >= 100000 else "medium"
                out.append(Finding(
                    rule="filter_rows_removed", severity=sev, title="High filter discard rate (possible missing index)",
                    message="%s removed %s rows by filter %s and kept %s (%.1f%% discarded)." % (
                        n.label, _fmt(removed), n.filter, _fmt(kept), discard * 100),
                    evidence={"filter": n.filter, "rows_removed_by_filter": removed,
                              "rows_kept": kept, "discard_ratio": round(discard, 3)},
                    node=n.label,
                    recommendation="An index on the filter column(s) would let the database skip rows that do not match.",
                    impact=removed,
                ))
        # 7. disk I/O / cache hit ratio (only on root to avoid double counting; buffers are cumulative)
    if nodes:
        root = nodes[0]
        hit = root.shared_hit_blocks
        read = root.shared_read_blocks
        if hit is not None and read is not None and read >= CACHE_MIN_READ_BLOCKS:
            ratio = hit / (hit + read)
            if ratio < LOW_CACHE_HIT_RATIO:
                sev = "high" if ratio < 0.5 and read >= 10000 else "medium"
                out.append(Finding(
                    rule="low_cache_hit", severity=sev, title="Low shared buffer cache hit ratio",
                    message="Only %.1f%% of block accesses were served from cache (%s hits, %s reads from disk/OS cache)." % (
                        ratio * 100, _fmt(hit), _fmt(read)),
                    evidence={"shared_hit_blocks": hit, "shared_read_blocks": read, "hit_ratio": round(ratio, 3)},
                    node=root.label,
                    recommendation="Reduce the blocks touched (indexes, narrower scans), or review shared_buffers "
                                   "and table/index bloat.",
                    impact=read * 8,
                ))
        tw = root.temp_written_blocks or 0
        if tw > 0 and not any(f.rule in ("disk_sort", "temp_spill") for f in out):
            out.append(Finding(
                rule="temp_blocks", severity="medium" if tw < 10000 else "high", title="Temporary blocks written",
                message="The query wrote %s temporary blocks (%s read), i.e. intermediate results spilled to disk." % (
                    _fmt(tw), _fmt(root.temp_read_blocks or 0)),
                evidence={"temp_written_blocks": tw, "temp_read_blocks": root.temp_read_blocks},
                node=root.label,
                recommendation="Increase work_mem or reduce intermediate result sizes (filter earlier, add indexes).",
                impact=tw * 8,
            ))
    return out


def _mysql_tables(stmt: Statement) -> List[PlanNode]:
    return [n for n in stmt.nodes() if n.node_type == "Table"]


def _mysql_rules(stmt: Statement) -> List[Finding]:
    out: List[Finding] = []
    tables = _mysql_tables(stmt)
    for n in tables:
        access = (n.access_type or "").lower()
        rows = n.plan_rows or 0
        name = n.relation or "?"
        cond = n.attached_condition if n.attached_condition and not n.attached_condition.startswith("(condition in") else None
        if access == "all":
            sev = "high" if rows >= 100000 else ("medium" if rows >= SEQ_SCAN_MIN_ROWS else "low")
            msg = "Table %s is read with a full table scan (type=ALL), examining about %s rows." % (name, _fmt(rows))
            if cond:
                msg += " Condition: %s." % cond
            out.append(Finding(
                rule="full_table_scan", severity=sev, title="Full table scan (type=ALL)", message=msg,
                evidence={"table": name, "access_type": n.access_type, "rows": n.plan_rows, "key": n.key,
                          "possible_keys": n.possible_keys, "attached_condition": cond},
                node=n.label,
                recommendation="Add an index that matches the WHERE/JOIN columns of %s." % name,
                impact=rows,
            ))
        elif access == "index":
            sev = "medium" if rows >= SEQ_SCAN_MIN_ROWS else "low"
            out.append(Finding(
                rule="full_index_scan", severity=sev, title="Full index scan (type=index)",
                message="Table %s is read by scanning the whole index %s (type=index, about %s rows)." % (
                    name, n.key or "?", _fmt(rows)),
                evidence={"table": name, "access_type": n.access_type, "key": n.key, "rows": n.plan_rows},
                node=n.label,
                recommendation="Check whether a more selective index or a covering condition can reduce the scanned range.",
                impact=rows / 2,
            ))
        # missing index: condition + no key + low filtered
        if n.key is None and (cond or (n.attached_condition and access == "all")) and access in ("all", "index", ""):
            filt = n.filtered_pct
            if (filt is None or filt < 50.0) and (rows >= 100 or filt is not None):
                sev = "high" if rows >= 100000 else "medium"
                out.append(Finding(
                    rule="missing_index", severity=sev, title="Possible missing index",
                    message="Table %s has a filter condition but no index is used (key=NULL)%s." % (
                        name, ", only %s%% of rows pass the filter" % _fmt(filt) if filt is not None else ""),
                    evidence={"table": name, "key": n.key, "possible_keys": n.possible_keys,
                              "filtered_pct": filt, "attached_condition": cond, "rows": n.plan_rows},
                    node=n.label,
                    recommendation="Create an index on the columns used in the condition for %s." % name,
                    impact=rows,
                ))
        if n.using_filesort:
            out.append(Finding(
                rule="filesort", severity="medium" if rows < 100000 else "high", title="Using filesort",
                message="Rows from %s are sorted with filesort (an extra sort pass that cannot use an index order)." % name,
                evidence={"table": name, "extra": n.extra, "rows": n.plan_rows},
                node=n.label,
                recommendation="Add an index whose column order matches WHERE equality columns followed by ORDER BY columns.",
                impact=rows,
            ))
        if n.using_temporary:
            out.append(Finding(
                rule="temporary_table", severity="medium" if rows < 100000 else "high", title="Using temporary",
                message="A temporary table is created to process %s (GROUP BY / DISTINCT / UNION), which may spill to disk." % name,
                evidence={"table": name, "extra": n.extra, "rows": n.plan_rows},
                node=n.label,
                recommendation="Add an index on the GROUP BY/DISTINCT columns, or simplify the query.",
                impact=rows,
            ))
    # operation-level filesort/temporary from JSON plans
    for n in stmt.nodes():
        if n.node_type == "Table":
            continue
        inner_rows = sum((t.plan_rows or 0) for t in n.walk() if t.node_type == "Table")
        if n.using_filesort:
            out.append(Finding(
                rule="filesort", severity="medium" if inner_rows < 100000 else "high", title="Using filesort",
                message="%s sorts the result with filesort (using_filesort=true)." % n.node_type,
                evidence={"operation": n.node_type, "using_filesort": True, "rows": inner_rows},
                node=n.node_type,
                recommendation="Add an index whose column order matches WHERE equality columns followed by ORDER BY columns.",
                impact=inner_rows,
            ))
        if n.using_temporary:
            out.append(Finding(
                rule="temporary_table", severity="medium" if inner_rows < 100000 else "high", title="Using temporary",
                message="%s uses a temporary table (using_temporary_table=true)." % n.node_type,
                evidence={"operation": n.node_type, "using_temporary_table": True, "rows": inner_rows},
                node=n.node_type,
                recommendation="Add an index on the GROUP BY/DISTINCT columns, or simplify the query.",
                impact=inner_rows,
            ))
    # nested loop: inner table (2nd and later in join order) with full scan
    for i, n in enumerate(tables):
        if (n.join_order or 0) >= 2 and (n.access_type or "").lower() in ("all", "index"):
            prev = tables[i - 1]
            outer = prev.actual_rows if prev.actual_rows is not None else (prev.plan_rows or 0)
            inner = n.plan_rows or 0
            total = outer * inner
            if total >= 10000 or inner >= SEQ_SCAN_MIN_ROWS:
                sev = "high" if total >= 1e7 else "medium"
                out.append(Finding(
                    rule="nested_loop_amplification", severity=sev, title="Nested loop inner table full scan",
                    message="In the nested-loop join, inner table %s is fully scanned (type=%s, about %s rows) "
                            "for each of about %s outer rows, roughly %s row reads." % (
                                n.relation or "?", n.access_type, _fmt(inner), _fmt(outer), _fmt(total)),
                    evidence={"inner_table": n.relation, "access_type": n.access_type, "inner_rows": inner,
                              "outer_rows": outer, "estimated_row_reads": total},
                    node=n.label,
                    recommendation="Add an index on the join column(s) of %s so each lookup uses the index." % (n.relation or "the inner table"),
                    impact=total,
                ))
    return out


_LEADING_WILDCARD_RE = re.compile(r"\b(?:LIKE|ILIKE)\s+(?:[Ee])?'[%_]", re.I)
_SELECT_STAR_RE = re.compile(r"^\s*SELECT\s+(?:DISTINCT\s+)?(?:[\w`\".]+\.)?\*", re.I)
_OR_RE = re.compile(r"\bWHERE\b.*\bOR\b", re.I | re.S)
_FUNC_COL_RE = re.compile(
    r"\bWHERE\b.*?\b(?:DATE|LOWER|UPPER|YEAR|MONTH|DATE_FORMAT|SUBSTR|SUBSTRING|CAST|COALESCE|TRIM)\s*\(\s*[\w`\".]+\s*[,)]",
    re.I | re.S)
_NOT_IN_RE = re.compile(r"\bNOT\s+IN\s*\(", re.I)
_OFFSET_RE = re.compile(r"\b(?:OFFSET\s+(\d+)|LIMIT\s+(\d+)\s*,\s*\d+)", re.I)


def sql_antipatterns(sql: str) -> List[Finding]:
    out: List[Finding] = []
    s = sql or ""
    if _LEADING_WILDCARD_RE.search(s):
        out.append(Finding(
            rule="leading_wildcard_like", severity="medium", title="LIKE with leading wildcard",
            message="A LIKE pattern starts with % or _, so a normal B-tree index cannot be used and the table/index is scanned.",
            evidence={"pattern": "LIKE '%...'"},
            recommendation="Avoid leading wildcards; consider full-text search (PostgreSQL pg_trgm / MySQL FULLTEXT) "
                           "or a reversed-string index for suffix search.",
            impact=5,
        ))
    if _SELECT_STAR_RE.search(s):
        out.append(Finding(
            rule="select_star", severity="low", title="SELECT * fetches all columns",
            message="SELECT * reads every column, increasing I/O and preventing index-only (covering) scans.",
            evidence={"pattern": "SELECT *"},
            recommendation="Select only the columns you need.",
            impact=1,
        ))
    if _FUNC_COL_RE.search(s):
        out.append(Finding(
            rule="function_on_column", severity="medium", title="Function applied to a filtered column",
            message="A function is applied to a column in WHERE, which usually prevents the use of a plain index.",
            evidence={"pattern": "FUNC(column) in WHERE"},
            recommendation="Rewrite the predicate as a range on the bare column, or create an expression index.",
            impact=4,
        ))
    m = _OFFSET_RE.search(s)
    if m:
        off = int(m.group(1) or m.group(2) or 0)
        if off >= 10000:
            out.append(Finding(
                rule="large_offset", severity="medium", title="Large OFFSET pagination",
                message="OFFSET %s forces the database to read and discard many rows before returning the page." % "{:,}".format(off),
                evidence={"offset": off},
                recommendation="Use keyset (seek) pagination: WHERE id > :last_id ORDER BY id LIMIT n.",
                impact=off,
            ))
    if _NOT_IN_RE.search(s):
        out.append(Finding(
            rule="not_in_subquery", severity="low", title="NOT IN may be inefficient or NULL-unsafe",
            message="NOT IN (subquery) can perform poorly and returns no rows if the subquery contains NULLs.",
            evidence={"pattern": "NOT IN"},
            recommendation="Prefer NOT EXISTS or a LEFT JOIN ... IS NULL anti-join.",
            impact=1,
        ))
    return out


def _slowlog_rules(stmt: Statement) -> List[Finding]:
    out: List[Finding] = []
    q = stmt.slow_query
    if q is None:
        return out
    d = q.duration_ms or 0.0
    if d >= SLOW_MS_MEDIUM:
        sev = "critical" if d >= 30000 else ("high" if d >= SLOW_MS_HIGH else "medium")
        out.append(Finding(
            rule="slow_query", severity=sev, title="Slow query (%.0f ms)" % d,
            message="The statement took %s ms to execute." % _fmt(d),
            evidence={"duration_ms": d, "timestamp": q.timestamp},
            recommendation="Inspect its execution plan with EXPLAIN (ANALYZE) and check the suggestions below.",
            impact=d,
        ))
    if q.rows_examined is not None and q.rows_sent is not None:
        ratio = q.rows_examined / max(q.rows_sent, 1)
        if q.rows_examined >= 1000 and ratio >= EXAMINE_RATIO:
            sev = "high" if ratio >= 10000 or q.rows_examined >= 1000000 else "medium"
            out.append(Finding(
                rule="high_examine_ratio", severity=sev, title="Many rows examined per row returned",
                message="Examined %s rows to return %s (ratio %.0f:1), a strong sign of missing indexes or unselective filters." % (
                    _fmt(q.rows_examined), _fmt(q.rows_sent), ratio),
                evidence={"rows_examined": q.rows_examined, "rows_sent": q.rows_sent, "ratio": round(ratio, 1)},
                recommendation="Add indexes for the WHERE/JOIN/ORDER BY columns so fewer rows are examined.",
                impact=q.rows_examined,
            ))
    if q.lock_time_ms is not None and q.lock_time_ms >= 100 and (d <= 0 or q.lock_time_ms >= 0.1 * d or q.lock_time_ms >= 1000):
        sev = "high" if q.lock_time_ms >= 1000 else "medium"
        out.append(Finding(
            rule="lock_wait", severity=sev, title="Lock wait",
            message="The statement waited %s ms for locks." % _fmt(q.lock_time_ms),
            evidence={"lock_time_ms": q.lock_time_ms, "duration_ms": d},
            recommendation="Look for long-running transactions holding locks on the same rows/tables and keep transactions short.",
            impact=q.lock_time_ms,
        ))
    if q.dialect == "mysql" and q.flags:
        if q.flags.get("Rows_affected") is not None:
            pass
    if re.search(r"\bORDER\s+BY\b", q.sql, re.I) and q.rows_examined and q.rows_sent is not None and \
            q.rows_examined >= 10000 and q.rows_examined / max(q.rows_sent, 1) >= EXAMINE_RATIO:
        out.append(Finding(
            rule="sort_many_rows", severity="low", title="ORDER BY over many examined rows",
            message="The query sorts results after examining %s rows; an index providing the ORDER BY order can help." % _fmt(q.rows_examined),
            evidence={"rows_examined": q.rows_examined},
            recommendation="Consider an index matching WHERE equality columns + ORDER BY columns.",
            impact=q.rows_examined / 10,
        ))
    out.extend(sql_antipatterns(q.sql))
    return out


def evaluate(stmt: Statement) -> List[Finding]:
    if stmt.kind == "slowlog":
        findings = _slowlog_rules(stmt)
    elif stmt.dialect == "postgres":
        findings = _pg_rules(stmt)
        if stmt.query:
            findings.extend(sql_antipatterns(stmt.query))
    else:
        findings = _mysql_rules(stmt)
        if stmt.query:
            findings.extend(sql_antipatterns(stmt.query))
    findings.sort(key=lambda f: f.sort_key())
    return findings
