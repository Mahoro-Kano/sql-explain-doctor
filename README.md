# sql-explain-doctor

[简体中文](README_ZH.md) | English

**Offline diagnostics for PostgreSQL and MySQL execution plans and slow query logs.**
`sql-explain-doctor` reads `EXPLAIN` output or slow logs from files or stdin, detects common
performance problems, and explains them in plain language with a health score, a ranked list of
bottlenecks and ready-to-review `CREATE INDEX` suggestions.

- Pure Python 3.9+ standard library, **zero runtime dependencies**
- Works fully offline: no database connection required
- Output as text, Markdown or JSON

## Features

### Supported inputs (auto-detected)

| Format | Example |
| --- | --- |
| PostgreSQL `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` (array or object) | `examples/pg_explain_analyze.json` |
| PostgreSQL text `EXPLAIN` / `EXPLAIN ANALYZE` / `EXPLAIN (ANALYZE, BUFFERS)` | `examples/pg_explain_analyze.txt` |
| MySQL `EXPLAIN FORMAT=JSON` | `examples/mysql_explain.json` |
| MySQL tabular `EXPLAIN` (ASCII box, pipe, tab-separated, `\G` vertical) | `examples/mysql_explain_table.txt` |
| MySQL slow query log | `examples/mysql_slow.log` |
| PostgreSQL slow query log (`duration: ... ms  statement: ...`) | `examples/pg_slow.log` |

### Detected problems

| Rule | What it means |
| --- | --- |
| Full table scan | PostgreSQL `Seq Scan`, MySQL `type=ALL`, full index scan `type=index` |
| Row estimate mismatch | `Plan Rows` vs `Actual Rows` differ by 10x or more (run `ANALYZE`) |
| Disk sort / temp spill | `external merge`, `Sort Space Type: Disk`, hash batches > 1, temp blocks written |
| Nested Loop amplification | Inner side executed many times (high `Actual Loops`), or MySQL inner table fully scanned |
| Using filesort / Using temporary | MySQL extra sort pass or temporary table |
| Missing index / high filter discard | `Rows Removed by Filter`, `attached_condition` + `key=NULL` + low `filtered` |
| Disk I/O | Low shared buffer cache hit ratio, temporary blocks |
| Slow log | High duration, high `Rows_examined / Rows_sent`, lock waits, SQL anti-patterns (leading-wildcard `LIKE '%...'`, `SELECT *`, functions on columns, large `OFFSET`) |

Each finding has a severity (`critical`, `high`, `medium`, `low`, `info`), quantitative evidence and a
recommendation. The health score starts at 100 and subtracts severity penalties (repeated findings of
the same rule count less). Grades: A (90-100), B (75-89), C (60-74), D (40-59), F (0-39).

Index suggestions are derived from filter, join and sort/group columns: equality and join columns
come first, range columns next, `ORDER BY`/`GROUP BY` columns last. Suggestions are de-duplicated and
include the reason. **Always validate suggestions** on a staging system (e.g. with
`EXPLAIN` or `hypopg`) before creating indexes in production.

## Installation

```bash
pip install sql-explain-doctor
# or from a checkout
pip install .
```

Or run without installing:

```bash
PYTHONPATH=src python3 -m sql_explain_doctor --help
```

## Usage

```text
usage: sql-explain-doctor [-h] [-f {text,markdown,json}]
                          [-d {auto,postgres,mysql,slowlog}] [--fail-under SCORE]
                          [--no-color] [--version]
                          [FILE ...]
```

```bash
# One or more files
sql-explain-doctor examples/pg_explain_analyze.json
sql-explain-doctor examples/*.json examples/*.log

# From stdin (pipe or '-')
psql -c 'EXPLAIN (ANALYZE, BUFFERS) SELECT ...' | sql-explain-doctor
mysql -e 'EXPLAIN SELECT ...' | sql-explain-doctor -
cat /var/log/mysql/mysql-slow.log | sql-explain-doctor --dialect slowlog

# Output formats
sql-explain-doctor plan.txt --format markdown > report.md
sql-explain-doctor plan.json --format json | jq .overall_score

# CI gate: exit code 1 when the overall score is below 70
sql-explain-doctor plan.json --fail-under 70
```

### Options

| Option | Description |
| --- | --- |
| `FILE ...` | Input files; reads stdin if omitted or if `-` is given |
| `-f, --format text|markdown|json` | Output format (default: `text`) |
| `-d, --dialect auto|postgres|mysql|slowlog` | Restrict/verify the input dialect (default: `auto`) |
| `--fail-under SCORE` | Exit with code 1 if the overall score is below `SCORE` (0-100) |
| `--no-color` | Disable ANSI colors (also honors `NO_COLOR`) |
| `--version` | Show version |

Exit codes: `0` success, `1` score below `--fail-under`, `2` input/usage error.

## Sample output

```console
$ sql-explain-doctor examples/pg_explain_analyze.txt
sql-explain-doctor report
============================================================
Overall health: [--------------------] 1/100  grade F (critical)
Sources: 1   Statements: 1   Findings: 8

Source: examples/pg_explain_analyze.txt  [format: pg_text]
------------------------------------------------------------
Plan #1 (postgres, pg_text)  score [----------] 1/100 grade F
  execution time 3145.882 ms, planning time 0.523 ms
  Bottlenecks (most severe first):
   1. [HIGH    ] Full table scan (Seq Scan) @ Seq Scan on orders o
      Sequential scan reads the whole table orders (about 98,211 rows per loop). Filter: ((status = 'refunded'::text) AND (created_at >= '2025-01-01 00:00:00'::timestamp)).
      -> Consider an index on the filtered/joined columns of orders if the scan discards most rows.
   2. [HIGH    ] High filter discard rate (possible missing index) @ Seq Scan on orders o
      Seq Scan on orders o removed 1,901,789 rows by filter ((status = 'refunded'::text) AND (created_at >= '2025-01-01 00:00:00'::timestamp)) and kept 98,211 (95.1% discarded).
      -> An index on the filter column(s) would let the database skip rows that do not match.
   3. [HIGH    ] Low shared buffer cache hit ratio @ Sort
      Only 1.2% of block accesses were served from cache (812 hits, 64,520 reads from disk/OS cache).
      -> Reduce the blocks touched (indexes, narrower scans), or review shared_buffers and table/index bloat.
   4. [HIGH    ] Sort spilled to disk @ Sort
      Sort used 'external merge' (11,264 kB on disk), which writes temporary files to disk and is much slower than an in-memory sort.
      -> Increase work_mem for this query, or add an index matching the ORDER BY columns so rows are read in order.
   5. [MEDIUM  ] Full table scan (Seq Scan) @ Seq Scan on customers c
      Sequential scan reads the whole table customers (about 87,200 rows per loop). Filter: (country = 'US'::text).
      -> Consider an index on the filtered/joined columns of customers if the scan discards most rows.
   6. [MEDIUM  ] Row estimate off by 31x @ Hash Join
      The planner underestimated rows for Hash Join: estimated 3,200, actual 98,211 (31x off). Bad estimates lead to poor join/scan choices.
      -> Run ANALYZE on the involved table(s), consider extended statistics (CREATE STATISTICS) for correlated columns, or raise the statistics target.
   7. [MEDIUM  ] Row estimate off by 82x @ Seq Scan on orders o
      The planner underestimated rows for Seq Scan on orders o: estimated 1,200, actual 98,211 (82x off). Bad estimates lead to poor join/scan choices.
      -> Run ANALYZE on the involved table(s), consider extended statistics (CREATE STATISTICS) for correlated columns, or raise the statistics target.
   8. [MEDIUM  ] Operation spilled to temporary files @ Hash
      Hash wrote 512 temporary blocks in 2 hash batches.
      -> Increase work_mem or reduce the number of rows processed before this step.
  Index suggestions:
   * CREATE INDEX idx_orders_status_created_at ON orders (status, created_at);
     reason: filter on Seq Scan on orders o is not supported by an index; sort on disk (Sort) (equality/join columns first, range/prefix columns after equality columns)
   * CREATE INDEX idx_customers_country ON customers (country);
     reason: filter on Seq Scan on customers c is not supported by an index (equality/join columns first)
```

Markdown output (excerpt):

```markdown
# sql-explain-doctor report

**Overall health:** 62/100 (grade C, needs attention)

| Sources | Statements | Findings | Index suggestions |
| ---: | ---: | ---: | ---: |
| 1 | 3 | 8 | 3 |

## Source: `examples/mysql_slow.log`

Detected format: `mysql_slowlog`

### Slow query #1 (mysql, mysql_slowlog) - score 49/100 (grade D)

duration 6482.113 ms, rows examined 1985445, rows sent 25, lock time 0.212 ms

```sql
SELECT * FROM orders WHERE status = 'refunded' AND note LIKE '%urgent%' ORDER BY created_at DESC LIMIT 25;
```

#### Bottlenecks

| # | Severity | Finding | Location | Details |
| ---: | --- | --- | --- | --- |
| 1 | HIGH | Many rows examined per row returned |  | Examined 1,985,445 rows to return 25 (ratio 79418:1), a strong sign of missing indexes or unselective filters. |
| 2 | HIGH | Slow query (6482 ms) |  | The statement took 6,482.11 ms to execute. |
| 3 | MEDIUM | LIKE with leading wildcard |  | A LIKE pattern starts with % or _, so a normal B-tree index cannot be used and the table/index is scanned. |
| 4 | LOW | ORDER BY over many examined rows |  | The query sorts results after examining 1,985,445 rows; an index providing the ORDER BY order can help. |
| 5 | LOW | SELECT * fetches all columns |  | SELECT * reads every column, increasing I/O and preventing index-only (covering) scans. |

**Recommendations:**
...
```

JSON output (excerpt):

```json
{
  "tool": "sql-explain-doctor",
  "version": "0.1.0",
  "overall_score": 0,
  "overall_grade": "F",
  "summary": {
    "sources": 1,
    "statements": 1,
    "findings": 7,
    "index_suggestions": 2,
    "errors": 0
  },
  "sources": [
    {
      "source": "examples/mysql_explain.json",
      "format": "mysql_json",
      "error": null,
      "statements": [
        {
          "index": 1,
          "kind": "plan",
          "dialect": "mysql",
          "format": "mysql_json",
          "score": 0,
          "grade": "F",
          "plan": "...",
          "findings": [
            {
              "rule": "nested_loop_amplification",
              "severity": "high",
              "title": "Nested loop inner table full scan",
              "message": "In the nested-loop join, inner table customers is fully scanned (type=ALL, about 150,000 rows) for each of about 19,854 outer rows, roughly 2,978,100,000 row reads.",
              "evidence": {
                "inner_table": "customers",
                "access_type": "ALL",
                "inner_rows": 150000.0,
                "outer_rows": 19854.0,
                "estimated_row_reads": 2978100000.0
              },
              "node": "table customers (type=ALL)",
              "recommendation": "Add an index on the join column(s) of customers so each lookup uses the index."
            },
            {
              "rule": "filesort",
              "severity": "high",
              "title": "Using filesort",
              "message": "Ordering operation sorts the result with filesort (using_filesort=true).",
              "evidence": {
                "operation": "Ordering operation",
                "using_filesort": true,
                "rows": 2135420.0
              },
              "node": "Ordering operation",
              "recommendation": "Add an index whose column order matches WHERE equality columns followed by ORDER BY columns."
            }
          ],
          "index_suggestions": [
            {
              "table": "orders",
              "columns": [
                "status",
                "customer_id",
                "created_at"
              ],
              "index_name": "idx_orders_status_customer_id_created_at",
              "sql": "CREATE INDEX idx_orders_status_customer_id_created_at ON orders (status, customer_id, created_at);",
              "reason": "table orders (type=ALL) has no usable index for its WHERE condition; join condition on table customers (type=ALL) (equality/join columns first, range/prefix columns after equality columns)",
              "sources": [
                "table orders (type=ALL) has no usable index for its WHERE condition",
                "join condition on table customers (type=ALL)"
              ]
            },
            {
              "table": "customers",
              "columns": [
                "country",
                "id"
              ],
              "index_name": "idx_customers_country_id",
              "sql": "CREATE INDEX idx_customers_country_id ON customers (country, id);",
              "reason": "table customers (type=ALL) has no usable index for its WHERE condition; join condition on table customers (type=ALL) (equality/join columns first)",
              "sources": [
                "table customers (type=ALL) has no usable index for its WHERE condition",
                "join condition on table customers (type=ALL)"
              ]
            }
          ]
        }
      ]
    }
  ]
}
```

## Python API

```python
from sql_explain_doctor import analyze_text

result = analyze_text(open("plan.json").read(), source="plan.json")
print(result.score, result.grade)
for stmt in result.statements:
    for finding in stmt.findings:
        print(finding.severity, finding.title)
```

## Limitations

- Parsing is heuristic and based on common output formats; unusual or localized client output may not be recognized.
- Tabular MySQL `EXPLAIN` does not include filter conditions, so index suggestions may be missing for that format; prefer `EXPLAIN FORMAT=JSON`.
- Suggestions are starting points, not guarantees. Check write overhead and existing indexes.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). Run the tests with:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE) (c) 2026 sql-explain-doctor contributors
