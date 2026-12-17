"""Parser for MySQL EXPLAIN FORMAT=JSON output."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..models import PlanNode, Statement


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _keys(v: Any) -> List[str]:
    if isinstance(v, list):
        return [str(x) for x in v]
    if isinstance(v, str):
        return [v]
    return []


def _table_node(t: Dict[str, Any], parent: Optional[PlanNode], depth: int, order: int) -> PlanNode:
    extra_bits: List[str] = []
    if t.get("using_index"):
        extra_bits.append("Using index")
    if t.get("using_index_for_group_by"):
        extra_bits.append("Using index for group-by")
    if t.get("using_join_buffer"):
        extra_bits.append("Using join buffer (%s)" % t.get("using_join_buffer"))
    if t.get("attached_condition"):
        extra_bits.append("Using where")
    node = PlanNode(
        node_type="Table",
        relation=t.get("table_name"),
        alias=t.get("table_name"),
        access_type=t.get("access_type"),
        key=t.get("key"),
        index_name=t.get("key"),
        possible_keys=_keys(t.get("possible_keys")),
        rows_examined_per_scan=_num(t.get("rows_examined_per_scan")),
        plan_rows=_num(t.get("rows_examined_per_scan", t.get("rows"))),
        actual_rows=_num(t.get("rows_produced_per_join")),
        filtered_pct=_num(t.get("filtered")),
        attached_condition=t.get("attached_condition"),
        filter=t.get("attached_condition"),
        extra=", ".join(extra_bits) if extra_bits else None,
        join_order=order,
        parent=parent,
        depth=depth,
    )
    ci = t.get("cost_info")
    if isinstance(ci, dict):
        node.total_cost = _num(ci.get("prefix_cost", ci.get("query_cost")))
    mfs = t.get("materialized_from_subquery")
    if isinstance(mfs, dict) and isinstance(mfs.get("query_block"), dict):
        _walk_block(mfs["query_block"], node, depth + 1)
    return node


_OP_LABELS = {
    "ordering_operation": "Ordering operation",
    "grouping_operation": "Grouping operation",
    "duplicates_removal": "Duplicates removal",
    "buffer_result": "Buffer result",
    "windowing": "Windowing",
}


def _attach(parent: PlanNode, child: PlanNode) -> None:
    child.parent = parent
    child.depth = parent.depth + 1
    parent.children.append(child)


def _walk_container(obj: Dict[str, Any], parent: PlanNode, depth: int, counter: List[int]) -> None:
    """Walk a dict that may contain nested operations / nested_loop / table."""
    for key, label in _OP_LABELS.items():
        op = obj.get(key)
        if isinstance(op, dict):
            opnode = PlanNode(node_type=label, parent=parent, depth=depth)
            if op.get("using_filesort"):
                opnode.using_filesort = True
                opnode.extra = "Using filesort"
            if op.get("using_temporary_table"):
                opnode.using_temporary = True
                opnode.extra = ((opnode.extra + "; ") if opnode.extra else "") + "Using temporary"
            _attach(parent, opnode)
            _walk_container(op, opnode, depth + 1, counter)
            return
    nl = obj.get("nested_loop")
    if isinstance(nl, list):
        nlnode = PlanNode(node_type="Nested loop", parent=parent, depth=depth)
        _attach(parent, nlnode)
        for item in nl:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("table"), dict):
                counter[0] += 1
                t = _table_node(item["table"], nlnode, depth + 2, counter[0])
                _attach(nlnode, t)
                for sq in item["table"].get("attached_subqueries", []) or []:
                    if isinstance(sq, dict) and isinstance(sq.get("query_block"), dict):
                        _walk_block(sq["query_block"], t, t.depth + 1)
            else:
                _walk_container(item, nlnode, depth + 2, counter)
        return
    if isinstance(obj.get("table"), dict):
        counter[0] += 1
        _attach(parent, _table_node(obj["table"], parent, depth + 1, counter[0]))
        for sq in obj["table"].get("attached_subqueries", []) or []:
            if isinstance(sq, dict) and isinstance(sq.get("query_block"), dict):
                _walk_block(sq["query_block"], parent.children[-1], depth + 2)
        return
    ur = obj.get("union_result")
    if isinstance(ur, dict):
        unode = PlanNode(node_type="Union result", relation=ur.get("table_name"), parent=parent, depth=depth)
        if ur.get("using_temporary_table"):
            unode.using_temporary = True
        _attach(parent, unode)
        for spec in ur.get("query_specifications", []) or []:
            if isinstance(spec, dict) and isinstance(spec.get("query_block"), dict):
                _walk_block(spec["query_block"], unode, depth + 1)
        return
    qs = obj.get("query_specifications")
    if isinstance(qs, list):
        for spec in qs:
            if isinstance(spec, dict) and isinstance(spec.get("query_block"), dict):
                _walk_block(spec["query_block"], parent, depth)
        return


def _walk_block(qb: Dict[str, Any], parent: PlanNode, depth: int) -> None:
    counter = [0]
    bnode = PlanNode(node_type="Query block", parent=parent, depth=depth)
    if qb.get("select_id") is not None:
        bnode.alias = "select#%s" % qb.get("select_id")
    ci = qb.get("cost_info")
    if isinstance(ci, dict):
        bnode.total_cost = _num(ci.get("query_cost"))
    _attach(parent, bnode)
    if qb.get("message"):
        bnode.extra = str(qb.get("message"))
    _walk_container(qb, bnode, depth + 1, counter)
    for sq in qb.get("select_list_subqueries", []) or []:
        if isinstance(sq, dict) and isinstance(sq.get("query_block"), dict):
            _walk_block(sq["query_block"], bnode, depth + 1)


def parse(obj: Any) -> List[Statement]:
    if not isinstance(obj, dict):
        return []
    root = PlanNode(node_type="MySQL plan")
    if isinstance(obj.get("query_block"), dict):
        _walk_block(obj["query_block"], root, 1)
    elif isinstance(obj.get("query_specifications"), list):
        u = PlanNode(node_type="Union result", parent=root, depth=1)
        root.children.append(u)
        for spec in obj["query_specifications"]:
            if isinstance(spec, dict) and isinstance(spec.get("query_block"), dict):
                _walk_block(spec["query_block"], u, 2)
    return [Statement(kind="plan", dialect="mysql", format="mysql_json", root=root)]
