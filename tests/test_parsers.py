import json
import unittest

import helpers
from helpers import example
from sql_explain_doctor.parsers import ParseError, detect_format, parse


def labels(stmt):
    return [(n.depth, n.label) for n in stmt.nodes()]


class DetectionTests(unittest.TestCase):
    def test_detect_all_example_formats(self):
        self.assertEqual(detect_format(example("pg_explain_analyze.json")), "pg_json")
        self.assertEqual(detect_format(example("pg_explain_analyze.txt")), "pg_text")
        self.assertEqual(detect_format(example("mysql_explain.json")), "mysql_json")
        self.assertEqual(detect_format(example("mysql_explain_table.txt")), "mysql_table")
        self.assertEqual(detect_format(example("mysql_slow.log")), "mysql_slowlog")
        self.assertEqual(detect_format(example("pg_slow.log")), "pg_slowlog")

    def test_unknown_input(self):
        with self.assertRaises(ParseError):
            detect_format("hello world, nothing to see")

    def test_empty_input(self):
        with self.assertRaises(ParseError):
            parse("   \n")

    def test_dialect_mismatch(self):
        with self.assertRaises(ParseError):
            parse(example("mysql_explain.json"), dialect="postgres")
        with self.assertRaises(ParseError):
            parse(example("pg_explain_analyze.json"), dialect="slowlog")
        with self.assertRaises(ParseError):
            parse(example("pg_explain_analyze.json"), dialect="oracle")

    def test_dialect_ok(self):
        fmt, stmts = parse(example("pg_slow.log"), dialect="slowlog")
        self.assertEqual(fmt, "pg_slowlog")
        fmt, stmts = parse(example("mysql_explain_table.txt"), dialect="mysql")
        self.assertEqual(len(stmts), 1)


class PgJsonTests(unittest.TestCase):
    def test_array_format(self):
        fmt, stmts = parse(example("pg_explain_analyze.json"))
        self.assertEqual(fmt, "pg_json")
        s = stmts[0]
        self.assertEqual(s.dialect, "postgres")
        self.assertEqual(s.root.node_type, "Sort")
        self.assertEqual(s.execution_time_ms, 4852.907)
        self.assertEqual(s.planning_time_ms, 0.412)
        self.assertEqual(s.root.sort_method, "external merge")
        self.assertEqual(s.root.sort_space_type, "Disk")
        self.assertEqual(s.root.sort_keys, ["o.created_at DESC"])
        nodes = s.nodes()
        self.assertEqual(len(nodes), 4)
        inner = [n for n in nodes if n.relation == "orders"][0]
        self.assertEqual(inner.actual_loops, 5000)
        self.assertEqual(inner.alias, "o")
        self.assertEqual(inner.parent.node_type, "Nested Loop")
        self.assertEqual(inner.depth, 2)

    def test_object_format(self):
        obj = json.loads(example("pg_explain_analyze.json"))[0]
        fmt, stmts = parse(json.dumps(obj))
        self.assertEqual(fmt, "pg_json")
        self.assertEqual(stmts[0].root.node_type, "Sort")

    def test_psql_wrapped(self):
        text = "                 QUERY PLAN\n---------------------------------------------\n " + \
            example("pg_explain_analyze.json").replace("\n", "\n ") + "(1 row)\n"
        fmt, stmts = parse(text)
        self.assertEqual(fmt, "pg_json")
        self.assertEqual(len(stmts[0].nodes()), 4)

    def test_multiple_plans(self):
        obj = json.loads(example("pg_explain_analyze.json"))
        fmt, stmts = parse(json.dumps(obj + obj))
        self.assertEqual(len(stmts), 2)

    def test_plan_without_analyze(self):
        text = '[{"Plan": {"Node Type": "Seq Scan", "Relation Name": "t", "Plan Rows": 5000, "Total Cost": 10.0}}]'
        fmt, stmts = parse(text)
        n = stmts[0].root
        self.assertIsNone(n.actual_rows)
        self.assertEqual(n.plan_rows, 5000)


class PgTextTests(unittest.TestCase):
    def test_tree(self):
        fmt, stmts = parse(example("pg_explain_analyze.txt"))
        self.assertEqual(fmt, "pg_text")
        s = stmts[0]
        self.assertEqual(labels(s), [
            (0, "Sort"),
            (1, "Hash Join"),
            (2, "Seq Scan on orders o"),
            (2, "Hash"),
            (3, "Seq Scan on customers c"),
        ])
        self.assertEqual(s.execution_time_ms, 3145.882)
        self.assertEqual(s.planning_time_ms, 0.523)

    def test_details(self):
        s = parse(example("pg_explain_analyze.txt"))[1][0]
        root = s.root
        self.assertEqual(root.sort_method, "external merge")
        self.assertEqual(root.sort_space_type, "Disk")
        self.assertEqual(root.sort_space_used_kb, 11264)
        self.assertEqual(root.sort_keys, ["o.created_at DESC"])
        self.assertEqual(root.shared_hit_blocks, 812)
        self.assertEqual(root.shared_read_blocks, 64520)
        self.assertEqual(root.temp_written_blocks, 1416)
        orders = [n for n in s.nodes() if n.relation == "orders"][0]
        self.assertEqual(orders.alias, "o")
        self.assertEqual(orders.plan_rows, 1200)
        self.assertEqual(orders.actual_rows, 98211)
        self.assertEqual(orders.rows_removed_by_filter, 1901789)
        self.assertIn("refunded", orders.filter)
        h = [n for n in s.nodes() if n.node_type == "Hash"][0]
        self.assertEqual(h.hash_batches, 2)
        hj = [n for n in s.nodes() if n.node_type == "Hash Join"][0]
        self.assertEqual(hj.hash_cond, "(o.customer_id = c.id)")

    def test_plain_explain_without_analyze(self):
        text = """Seq Scan on orders  (cost=0.00..35811.00 rows=1200 width=40)
  Filter: (status = 'refunded'::text)
"""
        fmt, stmts = parse(text)
        self.assertEqual(fmt, "pg_text")
        n = stmts[0].root
        self.assertEqual(n.node_type, "Seq Scan")
        self.assertEqual(n.relation, "orders")
        self.assertIsNone(n.actual_rows)
        self.assertEqual(n.filter, "(status = 'refunded'::text)")

    def test_index_scan_and_never_executed(self):
        text = """Nested Loop  (cost=0.29..16.35 rows=1 width=8) (actual time=0.020..0.021 rows=0 loops=1)
  ->  Seq Scan on a  (cost=0.00..1.05 rows=1 width=4) (actual time=0.010..0.011 rows=0 loops=1)
  ->  Index Scan using b_pkey on b  (cost=0.29..8.30 rows=1 width=4) (never executed)
        Index Cond: (id = a.id)
Execution Time: 0.050 ms
"""
        s = parse(text)[1][0]
        b = s.nodes()[2]
        self.assertEqual(b.node_type, "Index Scan")
        self.assertEqual(b.index_name, "b_pkey")
        self.assertEqual(b.relation, "b")
        self.assertTrue(b.never_executed)
        self.assertEqual(b.index_cond, "(id = a.id)")
        self.assertEqual(s.execution_time_ms, 0.05)

    def test_schema_qualified_and_buffers_analyze_only(self):
        text = """Index Only Scan using t_idx on sales.orders o  (cost=0.42..8.44 rows=1 width=4) (actual time=0.030..0.031 rows=1 loops=1)
  Index Cond: (id = 5)
  Buffers: shared hit=3
Execution Time: 0.1 ms
"""
        n = parse(text)[1][0].root
        self.assertEqual(n.schema, "sales")
        self.assertEqual(n.relation, "orders")
        self.assertEqual(n.alias, "o")
        self.assertEqual(n.shared_hit_blocks, 3)


class MysqlJsonTests(unittest.TestCase):
    def test_structure(self):
        fmt, stmts = parse(example("mysql_explain.json"))
        self.assertEqual(fmt, "mysql_json")
        s = stmts[0]
        self.assertEqual(s.dialect, "mysql")
        nodes = s.nodes()
        types = [n.node_type for n in nodes]
        self.assertIn("Ordering operation", types)
        self.assertIn("Grouping operation", types)
        self.assertIn("Nested loop", types)
        tables = [n for n in nodes if n.node_type == "Table"]
        self.assertEqual([t.relation for t in tables], ["orders", "customers"])
        self.assertEqual(tables[0].access_type, "ALL")
        self.assertIsNone(tables[0].key)
        self.assertEqual(tables[0].plan_rows, 1985420)
        self.assertEqual(tables[0].filtered_pct, 1.0)
        self.assertEqual(tables[0].possible_keys, ["idx_orders_customer"])
        self.assertIn("refunded", tables[0].attached_condition)
        ops = {n.node_type: n for n in nodes}
        self.assertTrue(ops["Ordering operation"].using_filesort)
        self.assertTrue(ops["Grouping operation"].using_temporary)

    def test_simple_single_table(self):
        text = json.dumps({"query_block": {"select_id": 1, "table": {
            "table_name": "t", "access_type": "ref", "key": "idx_a", "rows_examined_per_scan": 3,
            "rows_produced_per_join": 3, "filtered": "100.00"}}})
        s = parse(text)[1][0]
        t = [n for n in s.nodes() if n.node_type == "Table"][0]
        self.assertEqual(t.key, "idx_a")
        self.assertEqual(t.access_type, "ref")

    def test_union(self):
        text = json.dumps({"query_block": {"union_result": {"table_name": "<union1,2>",
            "using_temporary_table": True, "query_specifications": [
                {"query_block": {"select_id": 1, "table": {"table_name": "a", "access_type": "ALL", "rows_examined_per_scan": 10}}},
                {"query_block": {"select_id": 2, "table": {"table_name": "b", "access_type": "ALL", "rows_examined_per_scan": 10}}}]}}})
        s = parse(text)[1][0]
        tables = [n.relation for n in s.nodes() if n.node_type == "Table"]
        self.assertEqual(tables, ["a", "b"])


class MysqlTableTests(unittest.TestCase):
    def rows(self, text):
        s = parse(text)[1][0]
        return [n for n in s.nodes() if n.node_type == "Table"]

    def test_ascii_table(self):
        fmt, stmts = parse(example("mysql_explain_table.txt"))
        self.assertEqual(fmt, "mysql_table")
        rows = self.rows(example("mysql_explain_table.txt"))
        self.assertEqual([r.relation for r in rows], ["o", "c"])
        self.assertEqual(rows[0].access_type, "ALL")
        self.assertIsNone(rows[0].key)
        self.assertEqual(rows[0].possible_keys, ["idx_customer"])
        self.assertEqual(rows[0].plan_rows, 1985420)
        self.assertEqual(rows[0].filtered_pct, 1.0)
        self.assertTrue(rows[0].using_filesort)
        self.assertTrue(rows[0].using_temporary)
        self.assertFalse(rows[1].using_filesort)

    def test_tab_separated(self):
        text = ("id\tselect_type\ttable\ttype\tpossible_keys\tkey\tkey_len\tref\trows\tExtra\n"
                "1\tSIMPLE\torders\tALL\tNULL\tNULL\tNULL\tNULL\t20000\tUsing where; Using filesort\n"
                "1\tSIMPLE\tusers\teq_ref\tPRIMARY\tPRIMARY\t4\tshop.orders.user_id\t1\tNULL\n")
        self.assertEqual(detect_format(text), "mysql_table")
        rows = self.rows(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1].key, "PRIMARY")
        self.assertEqual(rows[1].access_type, "eq_ref")
        self.assertTrue(rows[0].using_filesort)

    def test_pipe_separated_without_borders(self):
        text = ("| id | select_type | table | type | possible_keys | key | key_len | ref | rows | filtered | Extra |\n"
                "| 1 | SIMPLE | orders | index | NULL | idx_created | 8 | NULL | 50000 | 100.00 | Using index |\n")
        rows = self.rows(text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].access_type, "index")
        self.assertEqual(rows[0].key, "idx_created")

    def test_vertical_format(self):
        text = """*************************** 1. row ***************************
           id: 1
  select_type: SIMPLE
        table: orders
         type: ALL
possible_keys: NULL
          key: NULL
         rows: 12345
        Extra: Using where; Using temporary
"""
        self.assertEqual(detect_format(text), "mysql_table")
        rows = self.rows(text)
        self.assertEqual(rows[0].relation, "orders")
        self.assertEqual(rows[0].plan_rows, 12345)
        self.assertTrue(rows[0].using_temporary)


class SlowLogTests(unittest.TestCase):
    def test_mysql_slowlog(self):
        fmt, stmts = parse(example("mysql_slow.log"))
        self.assertEqual(fmt, "mysql_slowlog")
        self.assertEqual(len(stmts), 3)
        q = stmts[0].slow_query
        self.assertAlmostEqual(q.duration_ms, 6482.113)
        self.assertAlmostEqual(q.lock_time_ms, 0.212)
        self.assertEqual(q.rows_sent, 25)
        self.assertEqual(q.rows_examined, 1985445)
        self.assertTrue(q.sql.startswith("SELECT * FROM orders"))
        self.assertNotIn("SET timestamp", q.sql)
        self.assertEqual(q.user, "app[app]")
        self.assertEqual(stmts[1].slow_query.database, "shop")
        self.assertTrue(stmts[1].slow_query.sql.startswith("UPDATE inventory"))

    def test_pg_slowlog(self):
        fmt, stmts = parse(example("pg_slow.log"))
        self.assertEqual(fmt, "pg_slowlog")
        self.assertEqual(len(stmts), 4)
        q = stmts[0].slow_query
        self.assertAlmostEqual(q.duration_ms, 6482.113)
        self.assertEqual(q.database, "shop")
        self.assertEqual(q.user, "app")
        self.assertIn("LIKE '%urgent%'", q.sql)
        q2 = stmts[1].slow_query
        self.assertIn("lower(email)", q2.sql)
        self.assertEqual(q2.flags.get("kind"), "execute <unnamed>")
        self.assertAlmostEqual(stmts[3].slow_query.duration_ms, 32150.9)

    def test_multiline_mysql_query(self):
        text = """# Time: 2026-01-01T00:00:00.000000Z
# User@Host: root[root] @ localhost []
# Query_time: 2.5  Lock_time: 0.0 Rows_sent: 1  Rows_examined: 100
SELECT *
FROM t
WHERE a = 1;
"""
        stmts = parse(text)[1]
        self.assertEqual(len(stmts), 1)
        self.assertEqual(stmts[0].query, "SELECT *\nFROM t\nWHERE a = 1;")


if __name__ == "__main__":
    unittest.main()
