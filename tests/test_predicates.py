import unittest

import helpers  # noqa: F401
from sql_explain_doctor.predicates import (
    extract_join_conditions,
    extract_predicates,
    extract_tables,
    group_by_clause,
    order_by_clause,
    parse_sort_key,
    where_clause,
)


class PredicateTests(unittest.TestCase):
    def kinds(self, expr):
        return [(p.qualifier, p.column, p.kind) for p in extract_predicates(expr)]

    def test_equality_and_range(self):
        self.assertEqual(
            self.kinds("((status = 'paid'::text) AND (created_at >= '2025-01-01'::timestamp))"),
            [(None, "status", "eq"), (None, "created_at", "range")],
        )

    def test_qualified_columns(self):
        self.assertEqual(self.kinds("orders.status = 'refunded' and o.total > 300"),
                         [("orders", "status", "eq"), ("o", "total", "range")])

    def test_mysql_schema_qualified(self):
        expr = "((`shop`.`orders`.`status` = 'refunded') and " \
               "(`shop`.`orders`.`created_at` >= TIMESTAMP'2025-01-01 00:00:00'))"
        self.assertEqual(self.kinds(expr), [("orders", "status", "eq"), ("orders", "created_at", "range")])

    def test_in_between_and_null(self):
        self.assertEqual(self.kinds("x.y IN (1, 2) AND a BETWEEN 1 AND 2"),
                         [("x", "y", "eq"), (None, "a", "range")])
        self.assertEqual(self.kinds("(customer_id = 5)"), [(None, "customer_id", "eq")])
        self.assertEqual(self.kinds("id IS NULL"), [(None, "id", "null")])

    def test_like_prefix_vs_leading_wildcard(self):
        self.assertEqual(self.kinds("name LIKE 'abc%'"), [(None, "name", "prefix_like")])
        self.assertEqual(self.kinds("name LIKE '%abc'"), [(None, "name", "pattern")])
        preds = extract_predicates("name LIKE '%abc'")
        self.assertFalse(preds[0].usable_for_index)

    def test_function_wrapped_not_usable(self):
        preds = extract_predicates("lower(email) = 'a@b.c'")
        self.assertTrue(preds)
        self.assertTrue(preds[0].function_wrapped)
        self.assertFalse(preds[0].usable_for_index)

    def test_reversed_comparison(self):
        self.assertEqual(self.kinds("5 < age"), [(None, "age", "range")])

    def test_join_conditions_skipped_as_predicates(self):
        self.assertEqual(extract_predicates("customer_id = c.id"), [])

    def test_join_conditions(self):
        js = extract_join_conditions("((customer_id = c.id) AND (status = 'paid'::text))")
        self.assertEqual(len(js), 1)
        self.assertEqual((js[0].left_col, js[0].right_qual, js[0].right_col), ("customer_id", "c", "id"))
        js = extract_join_conditions("(`shop`.`customers`.`id` = `shop`.`orders`.`customer_id`)")
        self.assertEqual((js[0].left_qual, js[0].left_col, js[0].right_qual, js[0].right_col),
                         ("customers", "id", "orders", "customer_id"))

    def test_empty(self):
        self.assertEqual(extract_predicates(None), [])
        self.assertEqual(extract_predicates(""), [])
        self.assertEqual(extract_join_conditions(None), [])


class SqlHelperTests(unittest.TestCase):
    SQL = "SELECT * FROM orders o, customers AS c WHERE c.id=o.customer_id AND o.status = 'x' " \
          "GROUP BY c.country ORDER BY o.created_at DESC, o.id LIMIT 10"

    def test_clauses(self):
        self.assertIn("o.status", where_clause(self.SQL))
        self.assertNotIn("GROUP", where_clause(self.SQL))
        self.assertEqual(order_by_clause(self.SQL), ["o.created_at DESC", "o.id"])
        self.assertEqual(group_by_clause(self.SQL), ["c.country"])

    def test_tables_and_aliases(self):
        aliases, tables = extract_tables(self.SQL)
        self.assertEqual(tables, ["orders", "customers"])
        self.assertEqual(aliases["o"], "orders")
        self.assertEqual(aliases["c"], "customers")

    def test_join_syntax(self):
        aliases, tables = extract_tables(
            "SELECT 1 FROM orders JOIN customers c ON c.id = orders.customer_id LEFT JOIN items i ON i.order_id = orders.id")
        self.assertEqual(tables, ["orders", "customers", "items"])
        self.assertEqual(aliases["i"], "items")

    def test_sort_key(self):
        self.assertEqual(parse_sort_key("o.created_at DESC"), ("o", "created_at", "DESC"))
        self.assertEqual(parse_sort_key("id"), (None, "id", ""))
        self.assertEqual(parse_sort_key("(amount)::numeric DESC NULLS LAST")[1], "amount")
        self.assertEqual(parse_sort_key("lower(name)")[1], "")


if __name__ == "__main__":
    unittest.main()
