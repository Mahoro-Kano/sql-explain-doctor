# sql-explain-doctor

简体中文 | [English](README.md)

**离线诊断 PostgreSQL 与 MySQL 执行计划和慢查询日志的命令行工具。**
`sql-explain-doctor` 从文件或标准输入读取 `EXPLAIN` 输出或慢查询日志，自动发现常见性能问题，
用通俗易懂的语言给出健康评分、按严重程度排序的瓶颈列表，以及可直接参考的 `CREATE INDEX` 优化建议。

- 纯 Python 3.9+ 标准库实现，**零第三方运行时依赖**
- 完全离线工作，无需连接数据库
- 支持 text、Markdown、JSON 三种输出格式

## 功能

### 支持的输入（自动识别）

| 格式 | 示例文件 |
| --- | --- |
| PostgreSQL `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`（数组或对象形式） | `examples/pg_explain_analyze.json` |
| PostgreSQL 文本格式 `EXPLAIN` / `EXPLAIN ANALYZE` / `EXPLAIN (ANALYZE, BUFFERS)` | `examples/pg_explain_analyze.txt` |
| MySQL `EXPLAIN FORMAT=JSON` | `examples/mysql_explain.json` |
| MySQL 传统表格 `EXPLAIN`（ASCII 边框、管道、制表符分隔、`\G` 纵向输出） | `examples/mysql_explain_table.txt` |
| MySQL 慢查询日志 | `examples/mysql_slow.log` |
| PostgreSQL 慢查询日志（`duration: ... ms  statement: ...`） | `examples/pg_slow.log` |

### 可诊断的问题

| 规则 | 说明 |
| --- | --- |
| 全表扫描 | PostgreSQL `Seq Scan`、MySQL `type=ALL`、全索引扫描 `type=index` |
| 估算行数严重偏差 | `Plan Rows` 与 `Actual Rows` 相差 10 倍以上（建议执行 `ANALYZE`） |
| 磁盘排序 / 临时文件溢出 | `external merge`、`Sort Space Type: Disk`、Hash Batches > 1、Temp Written Blocks |
| Nested Loop 放大 | 内表被多次执行（`Actual Loops` 很高），或 MySQL 嵌套循环内表全表扫描 |
| Using filesort / Using temporary | MySQL 额外排序或临时表 |
| 缺失索引 / 过滤丢弃率高 | `Rows Removed by Filter`，`attached_condition` + `key=NULL` + 低 `filtered` |
| 磁盘 I/O | 共享缓冲区缓存命中率低、写入临时块 |
| 慢查询日志 | 高耗时、高 `Rows_examined / Rows_sent` 比值、锁等待、SQL 反模式（前导通配符 `LIKE '%...'`、`SELECT *`、对列使用函数、大 `OFFSET`） |

每条诊断都包含严重等级（`critical`、`high`、`medium`、`low`、`info`）、量化证据和优化建议。
健康评分从 100 分开始，按严重等级扣分（同一规则重复出现时扣分递减）。评级：A（90-100）、B（75-89）、C（60-74）、D（40-59）、F（0-39）。

索引建议根据过滤条件、连接条件和排序/分组字段自动提取：等值与连接列在前，范围列其次，`ORDER BY`/`GROUP BY` 列在后；
建议会去重并附带理由。**请务必先在测试环境验证**（例如使用 `EXPLAIN` 或 `hypopg`），再在生产环境创建索引。

## 安装

```bash
pip install sql-explain-doctor
# 或从源码安装
pip install .
```

也可以免安装直接运行：

```bash
PYTHONPATH=src python3 -m sql_explain_doctor --help
```

## 使用方法

```text
usage: sql-explain-doctor [-h] [-f {text,markdown,json}]
                          [-d {auto,postgres,mysql,slowlog}] [--fail-under SCORE]
                          [--no-color] [--version]
                          [FILE ...]
```

```bash
# 一个或多个文件
sql-explain-doctor examples/pg_explain_analyze.json
sql-explain-doctor examples/*.json examples/*.log

# 标准输入（管道或 '-'）
psql -c 'EXPLAIN (ANALYZE, BUFFERS) SELECT ...' | sql-explain-doctor
cat /var/log/mysql/mysql-slow.log | sql-explain-doctor --dialect slowlog

# 输出格式
sql-explain-doctor plan.txt --format markdown > report.md
sql-explain-doctor plan.json --format json | jq .overall_score

# CI 门禁：总分低于 70 时以退出码 1 结束
sql-explain-doctor plan.json --fail-under 70
```

### 选项

| 选项 | 说明 |
| --- | --- |
| `FILE ...` | 输入文件；省略或使用 `-` 时从标准输入读取 |
| `-f, --format text|markdown|json` | 输出格式（默认 `text`） |
| `-d, --dialect auto|postgres|mysql|slowlog` | 指定/校验输入类型（默认 `auto`） |
| `--fail-under SCORE` | 总分低于 `SCORE`（0-100）时以退出码 1 结束 |
| `--no-color` | 禁用 ANSI 颜色（也支持 `NO_COLOR` 环境变量） |
| `--version` | 显示版本号 |

退出码：`0` 成功，`1` 分数低于 `--fail-under`，`2` 输入或用法错误。

## 输出样例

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

Markdown 输出（节选）：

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

JSON 输出（节选）：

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

## 局限性

- 解析基于常见输出格式的启发式规则，特殊或本地化的客户端输出可能无法识别。
- MySQL 表格格式的 `EXPLAIN` 不包含过滤条件，因此该格式可能无法给出索引建议；建议优先使用 `EXPLAIN FORMAT=JSON`。
- 优化建议仅作为起点，并不保证有效，请同时评估写入开销和已有索引。

## 开发

参见 [CONTRIBUTING.md](CONTRIBUTING.md)。运行测试：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 许可证

[MIT](LICENSE) (c) 2026 sql-explain-doctor contributors
