"""Parser for MySQL traditional (tabular) EXPLAIN output.

Supports ASCII box tables (border lines of +---+), pipe-separated tables and
tab-separated output (e.g. mysql -B -e 'EXPLAIN ...'), as well as the
vertical layout produced by the \\G terminator.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from ..models import PlanNode, Statement


def _null(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    v = v.strip()
    if v == "" or v.upper() == "NULL":
        return None
    return v


def _num(v: Optional[str]) -> Optional[float]:
    v = _null(v)
    if v is None:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _split_row(line: str) -> Optional[List[str]]:
    s = line.rstrip("\r\n")
    st = s.strip()
    if st.startswith("|") and st.endswith("|"):
        return [c.strip() for c in st[1:-1].split("|")]
    if "\t" in s:
        return [c.strip() for c in s.split("\t")]
    return None


def _is_border(line: str) -> bool:
    return bool(re.fullmatch(r"\s*\+[+\-=]+\+\s*", line))


def looks_like_mysql_table(text: str) -> bool:
    low = text.lower()
    if "select_type" in low:
        return True
    if re.search(r"^\s*\*+\s*\d+\.\s*row\s*\*+", text, re.M | re.I) and re.search(r"^\s*type:\s", text, re.M):
        return True
    return False


def _valid_row(row: Dict[str, str]) -> bool:
    """Skip client trailer lines such as '2 rows in set (0.00 sec)'."""
    rid = (row.get("id") or "").strip()
    if "id" in row and rid and not rid.isdigit():
        return False
    t = (row.get("type") or "").strip().lower()
    if t and t not in ("all", "index", "range", "ref", "eq_ref", "const", "system", "ref_or_null",
                       "index_merge", "unique_subquery", "index_subquery", "fulltext", "null"):
        return False
    return any((v or "").strip() for v in row.values())


def _row_to_node(row: Dict[str, str], order: int, parent: PlanNode) -> PlanNode:
    access = _null(row.get("type")) or _null(row.get("access_type"))
    extra = _null(row.get("extra"))
    table = _null(row.get("table"))
    node = PlanNode(
        node_type="Table",
        relation=table,
        alias=table,
        access_type=access,
        possible_keys=[k.strip() for k in (_null(row.get("possible_keys")) or "").split(",") if k.strip()],
        key=_null(row.get("key")),
        index_name=_null(row.get("key")),
        plan_rows=_num(row.get("rows")),
        rows_examined_per_scan=_num(row.get("rows")),
        filtered_pct=_num(row.get("filtered")),
        extra=extra,
        join_order=order,
        parent=parent,
        depth=parent.depth + 1,
    )
    if extra:
        el = extra.lower()
        node.using_filesort = "using filesort" in el
        node.using_temporary = "using temporary" in el
        if "using where" in el:
            node.attached_condition = "(condition in Extra: Using where)"
    st = _null(row.get("select_type"))
    if st:
        node.parent_relationship = st
    ref = _null(row.get("ref"))
    if ref:
        node.index_cond = ref
    parent.children.append(node)
    return node


def _parse_vertical(text: str) -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    cur: Optional[Dict[str, str]] = None
    last_key: Optional[str] = None
    for ln in text.splitlines():
        if re.match(r"^\s*\*+\s*\d+\.\s*row\s*\*+", ln, re.I):
            cur = {}
            rows.append(cur)
            last_key = None
            continue
        m = re.match(r"^\s*([A-Za-z_]+):\s?(.*)$", ln)
        if m and cur is not None:
            last_key = m.group(1).lower()
            cur[last_key] = m.group(2).strip()
        elif cur is not None and last_key:
            cur[last_key] += " " + ln.strip()
    return rows


def parse(text: str) -> List[Statement]:
    root = PlanNode(node_type="MySQL plan")
    rows: List[Dict[str, str]] = []
    if re.search(r"^\s*\*+\s*\d+\.\s*row\s*\*+", text, re.M | re.I):
        rows = _parse_vertical(text)
    else:
        header: Optional[List[str]] = None
        for ln in text.splitlines():
            if _is_border(ln) or not ln.strip():
                continue
            cells = _split_row(ln)
            if cells is None:
                if header is None and "select_type" in ln.lower():
                    cells = ln.strip().split()
                elif header is not None:
                    cells = re.split(r"\s+", ln.strip(), maxsplit=len(header) - 1)
                else:
                    continue
            low = [c.lower() for c in cells]
            if header is None:
                if any(h in low for h in ("select_type", "table", "type")):
                    header = low
                continue
            if low == header:
                continue
            if len(cells) < len(header):
                cells = cells + [""] * (len(header) - len(cells))
            row = dict(zip(header, cells[: len(header)]))
            if not _valid_row(row):
                continue
            rows.append(row)
    rows = [r for r in rows if _valid_row(r)]
    for i, r in enumerate(rows, 1):
        _row_to_node(r, i, root)
    if not root.children:
        return []
    return [Statement(kind="plan", dialect="mysql", format="mysql_table", root=root)]
