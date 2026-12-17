"""Parser for PostgreSQL text-format EXPLAIN / EXPLAIN ANALYZE output."""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from ..models import PlanNode, Statement
from ..predicates import split_sort_keys

_COST_RE = re.compile(
    r"\(cost=(?P<startup>[\d.]+)\.\.(?P<total>[\d.]+)\s+rows=(?P<rows>\d+)\s+width=(?P<width>\d+)\)"
)
_ACTUAL_RE = re.compile(
    r"\(actual(?:\s+time=(?P<start>[\d.]+)\.\.(?P<end>[\d.]+))?\s+rows=(?P<rows>[\d.]+)\s+loops=(?P<loops>\d+)\)"
)
_NODE_START_RE = re.compile(
    r"^(?:(?:Parallel\s+|Async\s+)?[A-Z][A-Za-z\- ]*(?:Scan|Join|Loop|Sort|Aggregate|Append|Merge|Materialize|"
    r"Gather|Limit|Unique|Result|Hash|Memoize|SetOp|ModifyTable|Insert|Update|Delete|Subquery|Function|"
    r"Table Function|Values Scan|WorkTable Scan|CTE Scan|Named Tuplestore Scan|ProjectSet|WindowAgg|"
    r"Incremental Sort|Group|LockRows|Recursive Union|BitmapAnd|BitmapOr|Custom Scan|Sample Scan|"
    r"Foreign Scan|Seq Scan)|\w[\w ]*)\s*(?:\(|on\b|using\b|$)"
)
_DETAIL_RE = re.compile(r"^(?P<key>[A-Z][A-Za-z0-9 \-/]*?):\s?(?P<val>.*)$")
_FOOTER_RE = re.compile(
    r"^\s*(Planning Time|Execution Time|Planning:|Execution:|JIT:|Settings|Query Identifier|Trigger)\b"
)
_BUFFERS_RE = re.compile(r"(shared|local|temp)\s+((?:[a-z]+=\d+\s*)+)")
_KV_RE = re.compile(r"([a-z]+)=(\d+)")


def looks_like_pg_text(text: str) -> bool:
    if _COST_RE.search(text):
        return True
    if re.search(r"^\s*(?:->\s+)?(?:Seq Scan|Index Scan|Index Only Scan|Bitmap Heap Scan|Nested Loop|"
                 r"Hash Join|Merge Join|Sort|Aggregate|Gather|Limit)\b", text, re.M) and \
            re.search(r"\(actual ", text):
        return True
    return False


def _strip_psql_frame(lines: List[str]) -> List[str]:
    out = []
    for ln in lines:
        s = ln.rstrip("\n")
        st = s.strip()
        if st == "QUERY PLAN" or re.fullmatch(r"-+", st) or re.fullmatch(r"\(\d+ rows?\)", st):
            continue
        if s.endswith("+") and s.lstrip().startswith("") and s.rstrip().endswith("+"):
            pass
        out.append(s)
    # join psql continuation lines ending with '+' (wrapped output)
    joined: List[str] = []
    for s in out:
        if joined and joined[-1].endswith("+") and not s.lstrip().startswith(("->",)):
            joined[-1] = joined[-1][:-1] + s.lstrip() if not s.startswith(" ") else joined[-1][:-1] + s.strip()
            continue
        joined.append(s)
    return joined


def _parse_buffers(val: str, node: PlanNode) -> None:
    for m in _BUFFERS_RE.finditer(val):
        kind = m.group(1)
        kv = dict((k, int(v)) for k, v in _KV_RE.findall(m.group(2)))
        if kind == "shared":
            node.shared_hit_blocks = (node.shared_hit_blocks or 0) + kv.get("hit", 0)
            node.shared_read_blocks = (node.shared_read_blocks or 0) + kv.get("read", 0)
        elif kind == "temp":
            node.temp_read_blocks = (node.temp_read_blocks or 0) + kv.get("read", 0)
            node.temp_written_blocks = (node.temp_written_blocks or 0) + kv.get("written", 0)


_SCAN_ON_RE = re.compile(
    r"^(?P<type>.*?Scan(?:\s+Backward)?)\s+(?:using\s+(?P<index>\S+)\s+)?on\s+(?P<rel>\S+)"
    r"(?:\s+(?P<alias>\S+))?(?:\s+\(.*\))?$"
)
_USING_RE = re.compile(r"^(?P<type>.*?)\s+using\s+(?P<index>\S+)(?:\s+\(.*\))?$")


def _parse_node_name(name: str, node: PlanNode) -> None:
    name = name.strip()
    name = re.sub(r"\s*\((?:never executed|actual.*?)\)\s*$", "", name).strip()
    m = _SCAN_ON_RE.match(name)
    if m:
        node.node_type = m.group("type").replace(" Backward", "")
        node.index_name = m.group("index")
        rel = m.group("rel")
        if "." in rel:
            node.schema, rel = rel.split(".", 1)
        node.relation = rel.strip('"')
        alias = m.group("alias")
        if alias and alias.startswith("("):
            alias = None
        node.alias = alias.strip('"') if alias else node.relation
        return
    m = _USING_RE.match(name)
    if m and m.group("type") in ("Index Scan", "Index Only Scan", "Bitmap Index Scan"):
        node.node_type = m.group("type")
        node.index_name = m.group("index")
        return
    node.node_type = re.sub(r"\s*\(.*\)$", "", name).strip() or name


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_node_line(stripped: str) -> bool:
    if stripped.startswith("->"):
        return True
    if _COST_RE.search(stripped) or _ACTUAL_RE.search(stripped):
        # detail lines never contain (cost=...) except node lines
        return not _DETAIL_RE.match(stripped) or bool(_COST_RE.match(stripped.split(":", 1)[-1].strip()))
    return False


def _apply_detail(node: PlanNode, key: str, val: str) -> None:
    k = key.strip()
    v = val.strip()

    def fnum(s: str) -> Optional[float]:
        try:
            return float(s)
        except ValueError:
            return None

    if k == "Filter":
        node.filter = v
    elif k == "Index Cond":
        node.index_cond = v
    elif k == "Recheck Cond":
        node.recheck_cond = v
    elif k == "Join Filter":
        node.join_filter = v
    elif k == "Hash Cond":
        node.hash_cond = v
    elif k == "Merge Cond":
        node.merge_cond = v
    elif k == "Rows Removed by Filter":
        node.rows_removed_by_filter = fnum(v)
    elif k == "Rows Removed by Join Filter":
        node.rows_removed_by_join_filter = fnum(v)
    elif k == "Sort Key":
        node.sort_keys = split_sort_keys(v)
    elif k == "Group Key":
        node.group_keys = split_sort_keys(v)
    elif k == "Sort Method":
        m = re.match(r"(?P<method>.*?)\s+(?P<space>Memory|Disk):\s+(?P<kb>\d+)kB", v)
        if m:
            node.sort_method = m.group("method").strip()
            node.sort_space_type = m.group("space")
            node.sort_space_used_kb = float(m.group("kb"))
        else:
            node.sort_method = v
    elif k == "Sort Space Type":
        node.sort_space_type = v
    elif k == "Sort Space Used":
        m = re.match(r"(\d+)", v)
        node.sort_space_used_kb = float(m.group(1)) if m else None
    elif k == "Buffers":
        _parse_buffers(v, node)
    elif k == "Batches":
        m = re.match(r"(\d+)", v)
        node.hash_batches = int(m.group(1)) if m else None
    elif k == "Disk Usage":
        m = re.match(r"(\d+)", v)
        node.disk_usage_kb = float(m.group(1)) if m else None
    elif k == "Buckets":
        m = re.search(r"Batches:\s*(\d+)", v)
        if m:
            node.hash_batches = int(m.group(1))
        m = re.search(r"Memory Usage:\s*(\d+)kB", v)
        # ignore
    elif k in ("Memory Usage",) and node.node_type in ("Hash",):
        pass


def parse(text: str) -> List[Statement]:
    lines = _strip_psql_frame(text.splitlines())
    statements: List[Statement] = []
    root: Optional[PlanNode] = None
    stack: List[Tuple[int, PlanNode]] = []  # (indent of node line, node)
    current: Optional[PlanNode] = None
    planning: Optional[float] = None
    execution: Optional[float] = None
    pending_key: Optional[str] = None

    def finish() -> None:
        nonlocal root, planning, execution
        if root is not None:
            statements.append(Statement(kind="plan", dialect="postgres", format="pg_text", root=root,
                                        planning_time_ms=planning, execution_time_ms=execution))
        root = None
        planning = None
        execution = None

    for raw in lines:
        if not raw.strip():
            continue
        stripped = raw.strip()
        indent = _indent_of(raw)
        fm = re.match(r"^(Planning Time|Execution Time):\s*([\d.]+)\s*ms", stripped)
        if fm:
            if fm.group(1) == "Planning Time":
                if root is not None and planning is not None:
                    finish()
                planning = float(fm.group(2))
            else:
                execution = float(fm.group(2))
                finish()
            current = None
            stack = []
            pending_key = None
            continue
        if _FOOTER_RE.match(raw) or stripped.startswith(("Workers Planned", "Workers Launched")):
            if stripped.startswith("Workers"):
                pass
            else:
                current = None
                pending_key = None
                continue

        is_root_candidate = root is None and not stripped.startswith("->")
        if (stripped.startswith("->") or (is_root_candidate and (_COST_RE.search(stripped) or
                                                                  _ACTUAL_RE.search(stripped) or
                                                                  _looks_like_node_name(stripped)))) \
                and not stripped.startswith(("Planning", "Execution")):
            name = stripped[2:].strip() if stripped.startswith("->") else stripped
            node = PlanNode(node_type="", depth=0)
            cm = _COST_RE.search(name)
            if cm:
                node.startup_cost = float(cm.group("startup"))
                node.total_cost = float(cm.group("total"))
                node.plan_rows = float(cm.group("rows"))
            am = _ACTUAL_RE.search(name)
            if am:
                node.actual_rows = float(am.group("rows"))
                node.actual_loops = float(am.group("loops"))
                if am.group("end"):
                    node.actual_total_time = float(am.group("end"))
                node.never_executed = node.actual_loops == 0
            elif "(never executed)" in name:
                node.never_executed = True
                node.actual_loops = 0
            nm = re.split(r"\s+\((?:cost=|actual|never executed)", name, maxsplit=1)[0]
            _parse_node_name(nm, node)
            if root is None:
                root = node
                stack = [(indent, node)]
                node.depth = 0
            else:
                while stack and stack[-1][0] >= indent:
                    stack.pop()
                parent = stack[-1][1] if stack else root
                node.parent = parent
                node.depth = parent.depth + 1
                parent.children.append(node)
                stack.append((indent, node))
            current = node
            pending_key = None
            continue

        if current is None:
            continue
        dm = _DETAIL_RE.match(stripped)
        if dm and not stripped.startswith("->"):
            _apply_detail(current, dm.group("key"), dm.group("val"))
            pending_key = dm.group("key")
        elif pending_key in ("Buffers",) and re.match(r"^(shared|local|temp)\b", stripped):
            _parse_buffers(stripped, current)
        # otherwise continuation; ignore
    finish()
    return statements


def _looks_like_node_name(s: str) -> bool:
    if _DETAIL_RE.match(s):
        return False
    return bool(re.match(
        r"^(?:Parallel |Async |Finalize |Partial )*(?:Seq Scan|Index Scan|Index Only Scan|Bitmap Heap Scan|"
        r"Bitmap Index Scan|Nested Loop|Hash Join|Merge Join|Hash|Sort|Incremental Sort|Aggregate|"
        r"GroupAggregate|HashAggregate|Append|Merge Append|Materialize|Gather|Gather Merge|Limit|Unique|"
        r"Result|Memoize|SetOp|ModifyTable|Insert|Update|Delete|Subquery Scan|Function Scan|Values Scan|"
        r"CTE Scan|WorkTable Scan|WindowAgg|Group|LockRows|Recursive Union|BitmapAnd|BitmapOr|Custom Scan|"
        r"Sample Scan|Foreign Scan|Tid Scan|Tid Range Scan|ProjectSet|Named Tuplestore Scan|Table Function Scan)\b",
        s))
