import json
import unittest

import helpers  # noqa: F401
from helpers import example, rules_of
from sql_explain_doctor.analyzer import analyze_text
from sql_explain_doctor.models import Finding
from sql_explain_doctor.rules import sql_antipatterns
from sql_explain_doctor.scoring import grade_for, overall_score, score_findings


def analyze_one(text, dialect="auto"):
    return analyze_text(text, dialect=dialect).statements


class PgRuleTests(unittest.TestCase):
    def setUp(self):
        self.stmt = analyze_one(example("pg_explain_analyze.json"))[0]
        self.rules = rules_of(self.stmt)

    def test_expected_rules(self):
        for r in ("seq_scan", "row_estimate_mismatch", "disk_sort", "nested_loop_amplification",
                  "filter_rows_removed", "low_cache_hit"):
            self.assertIn(r, self.rules)

    def test_findings_have_severity_and_evidence(self):
        for f in self.stmt.findings:
            self.assertIn(f.severity, ("critical", "high", "medium", "low", "info"))
            self.assertTrue(f.message)
            self.assertIsInstance(f.evidence, dict)

    def test_sorted_by_severity(self):
        order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
        sev = [order[f.severity] for f in self.stmt.findings]
        self.assertEqual(sev, sorted(sev))

    def test_nested_loop_rows_reasonable(self):
        f = [f for f in self.stmt.findings if f.rule == "nested_loop_amplification"][0]
        # 5000 loops * 25.75 rows + 1,999,974 removed rows
        self.assertLess(f.evidence["rows_examined_total"], 3_000_000)
        self.assertGreater(f.evidence["rows_examined_total"], 2_000_000)

    def test_disk_sort_evidence(self):
        f = [f for f in self.stmt.findings if f.rule == "disk_sort"][0]
        self.assertEqual(f.evidence["sort_space_type"], "Disk")
        self.assertEqual(f.severity, "high")

    def test_pg_text_rules(self):
        stmt = analyze_one(example("pg_explain_analyze.txt"))[0]
        rs = rules_of(stmt)
        for r in ("seq_scan", "disk_sort", "row_estimate_mismatch", "filter_rows_removed", "temp_spill",
                  "low_cache_hit"):
            self.assertIn(r, rs)
        # estimation is not reported for Sort nodes
        self.assertFalse(any(f.rule == "row_estimate_mismatch" and f.node == "Sort" for f in stmt.findings))

    def test_healthy_index_scan(self):
        text = json.dumps([{"Plan": {"Node Type": "Index Scan", "Index Name": "orders_pkey",
                                     "Relation Name": "orders", "Plan Rows": 1, "Actual Rows": 1,
                                     "Actual Loops": 1, "Shared Hit Blocks": 3, "Shared Read Blocks": 0},
                            "Execution Time": 0.03}])
        stmt = analyze_one(text)[0]
        self.assertEqual(stmt.findings, [])
        self.assertEqual(stmt.score, 100)
        self.assertEqual(stmt.grade, "A")

    def test_small_seq_scan_is_low(self):
        text = "Seq Scan on tiny  (cost=0.00..2.00 rows=50 width=4)"
        stmt = analyze_one(text)[0]
        self.assertEqual(rules_of(stmt), ["seq_scan"])
        self.assertEqual(stmt.findings[0].severity, "low")

    def test_temp_blocks_rule(self):
        text = json.dumps([{"Plan": {"Node Type": "Aggregate", "Plan Rows": 1, "Actual Rows": 1, "Actual Loops": 1,
                                     "Temp Written Blocks": 500, "Temp Read Blocks": 500}}])
        self.assertIn("temp_spill", rules_of(analyze_one(text)[0]))


class MysqlRuleTests(unittest.TestCase):
    def test_mysql_json_rules(self):
        stmt = analyze_one(example("mysql_explain.json"))[0]
        rs = rules_of(stmt)
        for r in ("full_table_scan", "missing_index", "filesort", "temporary_table", "nested_loop_amplification"):
            self.assertIn(r, rs)

    def test_mysql_table_rules(self):
        stmt = analyze_one(example("mysql_explain_table.txt"))[0]
        rs = rules_of(stmt)
        for r in ("full_table_scan", "missing_index", "filesort", "temporary_table", "nested_loop_amplification"):
            self.assertIn(r, rs)

    def test_full_index_scan(self):
        text = ("| id | select_type | table | type | possible_keys | key | key_len | ref | rows | Extra |\n"
                "| 1 | SIMPLE | orders | index | NULL | idx_created | 8 | NULL | 50000 | Using index |\n")
        stmt = analyze_one(text)[0]
        self.assertIn("full_index_scan", rules_of(stmt))

    def test_good_mysql_plan(self):
        text = json.dumps({"query_block": {"select_id": 1, "table": {
            "table_name": "t", "access_type": "const", "key": "PRIMARY", "rows_examined_per_scan": 1,
            "filtered": "100.00"}}})
        stmt = analyze_one(text)[0]
        self.assertEqual(stmt.findings, [])
        self.assertEqual(stmt.score, 100)


class SlowLogRuleTests(unittest.TestCase):
    def test_mysql_slowlog(self):
        stmts = analyze_one(example("mysql_slow.log"))
        rs = rules_of(stmts[0])
        self.assertIn("slow_query", rs)
        self.assertIn("high_examine_ratio", rs)
        self.assertIn("leading_wildcard_like", rs)
        self.assertIn("select_star", rs)
        self.assertIn("lock_wait", rules_of(stmts[1]))
        self.assertEqual(stmts[2].findings, [])

    def test_pg_slowlog(self):
        stmts = analyze_one(example("pg_slow.log"))
        self.assertIn("function_on_column", rules_of(stmts[1]))
        last = stmts[3]
        self.assertIn("large_offset", rules_of(last))
        self.assertEqual(last.findings[0].severity, "critical")

    def test_antipatterns(self):
        rs = [f.rule for f in sql_antipatterns("SELECT * FROM t WHERE name LIKE '%x' OR id NOT IN (SELECT id FROM u)")]
        self.assertIn("leading_wildcard_like", rs)
        self.assertIn("select_star", rs)
        self.assertIn("not_in_subquery", rs)
        self.assertEqual(sql_antipatterns("SELECT id FROM t WHERE id = 1"), [])
        self.assertEqual([f.rule for f in sql_antipatterns("SELECT id FROM t LIMIT 10, 20")], [])


class ScoringTests(unittest.TestCase):
    def f(self, sev, rule="r"):
        return Finding(rule=rule, severity=sev, title="t", message="m")

    def test_no_findings(self):
        self.assertEqual(score_findings([]), 100)

    def test_penalties(self):
        self.assertEqual(score_findings([self.f("high")]), 82)
        self.assertEqual(score_findings([self.f("medium"), self.f("low", "x")]), 88)
        self.assertEqual(score_findings([self.f("info")]), 100)

    def test_repeated_rule_diminishing(self):
        one = score_findings([self.f("high")])
        two = score_findings([self.f("high"), self.f("high")])
        self.assertEqual(two, 73)
        self.assertLess(two, one)

    def test_floor_zero(self):
        self.assertEqual(score_findings([self.f("critical", "a%d" % i) for i in range(10)]), 0)

    def test_grades(self):
        self.assertEqual([grade_for(x) for x in (100, 90, 89, 75, 74, 60, 59, 40, 39, 0)],
                         ["A", "A", "B", "B", "C", "C", "D", "D", "F", "F"])

    def test_overall(self):
        self.assertEqual(overall_score([]), 100)
        self.assertEqual(overall_score([100]), 100)
        self.assertEqual(overall_score([50, 100]), 62)


class IndexSuggestionTests(unittest.TestCase):
    def sqls(self, stmt):
        return [s.sql for s in stmt.index_suggestions]

    def test_pg_json(self):
        stmt = analyze_one(example("pg_explain_analyze.json"))[0]
        sqls = self.sqls(stmt)
        self.assertIn("CREATE INDEX idx_orders_status_customer_id_created_at ON orders (status, customer_id, created_at);", sqls)
        self.assertTrue(any("ON customers (country, status" in s for s in sqls))

    def test_pg_text_equality_before_range(self):
        stmt = analyze_one(example("pg_explain_analyze.txt"))[0]
        sug = [s for s in stmt.index_suggestions if s.table == "orders"][0]
        self.assertEqual(sug.columns, ["status", "created_at"])
        self.assertTrue(sug.reason)

    def test_mysql_json(self):
        stmt = analyze_one(example("mysql_explain.json"))[0]
        tables = {s.table: s.columns for s in stmt.index_suggestions}
        self.assertEqual(tables["orders"], ["status", "customer_id", "created_at"])
        self.assertEqual(tables["customers"], ["country", "id"])

    def test_slowlog_suggestions(self):
        stmt = analyze_one(example("mysql_slow.log"))[0]
        self.assertEqual(self.sqls(stmt), ["CREATE INDEX idx_orders_status_created_at ON orders (status, created_at);"])

    def test_slowlog_join_resolution(self):
        stmt = analyze_one(example("pg_slow.log"))[3]
        tables = {s.table: s.columns for s in stmt.index_suggestions}
        self.assertEqual(tables["orders"][0], "customer_id")
        self.assertIn("country", tables["customers"])

    def test_deduplicated(self):
        stmt = analyze_one(example("pg_explain_analyze.json"))[0]
        keys = [(s.table, tuple(s.columns)) for s in stmt.index_suggestions]
        self.assertEqual(len(keys), len(set(keys)))

    def test_healthy_plan_no_suggestions(self):
        text = json.dumps([{"Plan": {"Node Type": "Index Scan", "Index Name": "orders_pkey",
                                     "Relation Name": "orders", "Plan Rows": 1, "Actual Rows": 1, "Actual Loops": 1}}])
        self.assertEqual(analyze_one(text)[0].index_suggestions, [])

    def test_model_sql(self):
        from sql_explain_doctor.models import IndexSuggestion
        s = IndexSuggestion(table="t", columns=["a", "b"], reason="r")
        self.assertEqual(s.sql, "CREATE INDEX idx_t_a_b ON t (a, b);")
        self.assertEqual(s.to_dict()["index_name"], "idx_t_a_b")


if __name__ == "__main__":
    unittest.main()
