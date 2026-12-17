"""Parser for PostgreSQL EXPLAIN (FORMAT JSON) output."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..models import PlanNode, Statement
from ..predicates import split_sort_keys


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> Optional[int]:
    n = _num(v)
    return int(n) if n is not None else None


def build_node(d: Dict[str, Any], parent: Optional[PlanNode] = None, depth: int = 0,
               relationship: Optional[str] = None) -> PlanNode:
    node = PlanNode(
        node_type=str(d.get("Node Type", "Unknown")),
        relation=d.get("Relation Name"),
        alias=d.get("Alias"),
        schema=d.get("Schema"),
        index_name=d.get("Index Name"),
        plan_rows=_num(d.get("Plan Rows")),
        actual_rows=_num(d.get("Actual Rows")),
        actual_loops=_num(d.get("Actual Loops")),
        actual_total_time=_num(d.get("Actual Total Time")),
        total_cost=_num(d.get("Total Cost")),
        startup_cost=_num(d.get("Startup Cost")),
        filter=d.get("Filter"),
        index_cond=d.get("Index Cond"),
        recheck_cond=d.get("Recheck Cond"),
        join_filter=d.get("Join Filter"),
        hash_cond=d.get("Hash Cond"),
        merge_cond=d.get("Merge Cond"),
        rows_removed_by_filter=_num(d.get("Rows Removed by Filter")),
        rows_removed_by_join_filter=_num(d.get("Rows Removed by Join Filter")),
        sort_method=d.get("Sort Method"),
        sort_space_type=d.get("Sort Space Type"),
        sort_space_used_kb=_num(d.get("Sort Space Used")),
        sort_keys=split_sort_keys(d.get("Sort Key")),
        group_keys=split_sort_keys(d.get("Group Key")),
        shared_hit_blocks=_num(d.get("Shared Hit Blocks")),
        shared_read_blocks=_num(d.get("Shared Read Blocks")),
        temp_read_blocks=_num(d.get("Temp Read Blocks")),
        temp_written_blocks=_num(d.get("Temp Written Blocks")),
        hash_batches=_int(d.get("Hash Batches")),
        disk_usage_kb=_num(d.get("Disk Usage")),
        never_executed=d.get("Actual Loops") == 0,
        parent_relationship=d.get("Parent Relationship") or relationship,
        parent=parent,
        depth=depth,
    )
    if node.node_type == "Bitmap Index Scan" and d.get("Index Cond") and not node.index_cond:
        node.index_cond = d.get("Index Cond")
    for child in d.get("Plans", []) or []:
        if isinstance(child, dict):
            node.children.append(build_node(child, node, depth + 1))
    return node


def parse(obj: Any) -> List[Statement]:
    if isinstance(obj, dict):
        items = [obj]
    elif isinstance(obj, list):
        items = [x for x in obj if isinstance(x, dict)]
    else:
        items = []
    out: List[Statement] = []
    for it in items:
        plan = it.get("Plan")
        if not isinstance(plan, dict):
            continue
        root = build_node(plan)
        out.append(
            Statement(
                kind="plan",
                dialect="postgres",
                format="pg_json",
                root=root,
                query=it.get("Query Text"),
                planning_time_ms=_num(it.get("Planning Time")),
                execution_time_ms=_num(it.get("Execution Time")),
            )
        )
    return out
