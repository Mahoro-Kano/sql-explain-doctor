"""Data model shared by parsers, rules and renderers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
SEVERITY_PENALTY = {"critical": 30, "high": 18, "medium": 9, "low": 3, "info": 0}


@dataclass
class PlanNode:
    """A normalized plan node (PostgreSQL plan node or MySQL table access)."""

    node_type: str
    relation: Optional[str] = None
    alias: Optional[str] = None
    schema: Optional[str] = None
    index_name: Optional[str] = None
    plan_rows: Optional[float] = None
    actual_rows: Optional[float] = None
    actual_loops: Optional[float] = None
    actual_total_time: Optional[float] = None
    total_cost: Optional[float] = None
    startup_cost: Optional[float] = None
    filter: Optional[str] = None
    index_cond: Optional[str] = None
    recheck_cond: Optional[str] = None
    join_filter: Optional[str] = None
    hash_cond: Optional[str] = None
    merge_cond: Optional[str] = None
    rows_removed_by_filter: Optional[float] = None
    rows_removed_by_join_filter: Optional[float] = None
    sort_method: Optional[str] = None
    sort_space_type: Optional[str] = None
    sort_space_used_kb: Optional[float] = None
    sort_keys: List[str] = field(default_factory=list)
    group_keys: List[str] = field(default_factory=list)
    shared_hit_blocks: Optional[float] = None
    shared_read_blocks: Optional[float] = None
    temp_read_blocks: Optional[float] = None
    temp_written_blocks: Optional[float] = None
    hash_batches: Optional[int] = None
    disk_usage_kb: Optional[float] = None
    never_executed: bool = False
    # MySQL specific
    access_type: Optional[str] = None
    key: Optional[str] = None
    possible_keys: List[str] = field(default_factory=list)
    extra: Optional[str] = None
    filtered_pct: Optional[float] = None
    rows_examined_per_scan: Optional[float] = None
    attached_condition: Optional[str] = None
    mysql_loops: Optional[float] = None
    using_filesort: bool = False
    using_temporary: bool = False
    join_order: Optional[int] = None
    parent_relationship: Optional[str] = None
    children: List["PlanNode"] = field(default_factory=list)
    parent: Optional["PlanNode"] = field(default=None, repr=False, compare=False)
    depth: int = 0

    @property
    def label(self) -> str:
        name = self.relation or ""
        if self.alias and self.alias != self.relation:
            name = f"{name} {self.alias}".strip()
        if self.access_type and self.node_type == "Table":
            base = f"table {name}" if name else "table"
            return f"{base} (type={self.access_type})"
        return f"{self.node_type} on {name}" if name else self.node_type

    @property
    def table_key(self) -> Optional[str]:
        return self.alias or self.relation

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def ancestors(self):
        p = self.parent
        while p is not None:
            yield p
            p = p.parent


@dataclass
class SlowQuery:
    """One entry from a MySQL or PostgreSQL slow query log."""

    dialect: str
    sql: str
    duration_ms: Optional[float] = None
    lock_time_ms: Optional[float] = None
    rows_sent: Optional[int] = None
    rows_examined: Optional[int] = None
    timestamp: Optional[str] = None
    user: Optional[str] = None
    database: Optional[str] = None
    flags: Dict[str, Any] = field(default_factory=dict)
    line: Optional[int] = None


@dataclass
class Finding:
    rule: str
    severity: str
    title: str
    message: str
    evidence: Dict[str, Any] = field(default_factory=dict)
    node: Optional[str] = None
    recommendation: Optional[str] = None
    impact: float = 0.0
    statement: Optional[int] = None

    def sort_key(self):
        return (SEVERITY_ORDER.get(self.severity, 9), -self.impact, self.rule)

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "rule": self.rule,
            "severity": self.severity,
            "title": self.title,
            "message": self.message,
            "evidence": self.evidence,
            "node": self.node,
            "recommendation": self.recommendation,
        }
        if self.statement is not None:
            d["statement"] = self.statement
        return d


@dataclass
class IndexSuggestion:
    table: str
    columns: List[str]
    reason: str
    dialect: str = "postgres"
    sources: List[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        cols = [c.split()[0].strip('"`') for c in self.columns]
        return "idx_" + "_".join([self.table.strip('"`')] + cols)

    @property
    def sql(self) -> str:
        return f"CREATE INDEX {self.name} ON {self.table} ({', '.join(self.columns)});"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "table": self.table,
            "columns": list(self.columns),
            "index_name": self.name,
            "sql": self.sql,
            "reason": self.reason,
            "sources": list(self.sources),
        }


@dataclass
class Statement:
    """One analyzed unit: an execution plan or a slow-log entry."""

    kind: str  # "plan" | "slowlog"
    dialect: str  # "postgres" | "mysql"
    format: str
    root: Optional[PlanNode] = None
    slow_query: Optional[SlowQuery] = None
    query: Optional[str] = None
    planning_time_ms: Optional[float] = None
    execution_time_ms: Optional[float] = None
    findings: List[Finding] = field(default_factory=list)
    index_suggestions: List[IndexSuggestion] = field(default_factory=list)
    score: int = 100
    grade: str = "A"
    label: Optional[str] = None

    def nodes(self) -> List[PlanNode]:
        return list(self.root.walk()) if self.root is not None else []
