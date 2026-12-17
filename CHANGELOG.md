# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-17

### Added
- Offline parsing of PostgreSQL `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` (array or object form)
  and text-format `EXPLAIN` / `EXPLAIN ANALYZE`.
- Offline parsing of MySQL `EXPLAIN FORMAT=JSON` and traditional tabular `EXPLAIN`
  (ASCII box, pipe-separated, tab-separated and vertical `\G` layouts).
- Parsing of MySQL slow query logs and PostgreSQL slow query logs (`duration: ... ms  statement: ...`).
- Diagnostic rules: full table scans (Seq Scan, type=ALL, type=index), row estimate mismatches,
  disk sorts and temp spills, Nested Loop amplification, Using filesort / Using temporary,
  missing indexes / high filter discard rates, low buffer cache hit ratio, slow queries,
  high rows-examined ratio, lock waits and SQL anti-patterns.
- Health score (0-100) with letter grade, bottleneck ranking and `CREATE INDEX` suggestions.
- CLI with file/stdin input, `--format text|markdown|json`, `--dialect`, `--fail-under`,
  `--no-color` and `--version`.
- Unit test suite, GitHub Actions CI, examples and documentation (English and Chinese).
