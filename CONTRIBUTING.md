# Contributing to sql-explain-doctor

Thanks for your interest in contributing!

## Development setup

```bash
git clone https://github.com/Mahoro-Kano/sql-explain-doctor.git
cd sql-explain-doctor
python3 -m venv .venv && . .venv/bin/activate   # optional
PYTHONPATH=src python3 -m sql_explain_doctor --help
```

The project uses **only the Python standard library** at runtime and supports Python 3.9+.
Please do not add third-party runtime dependencies.

## Running tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

All tests must pass on Python 3.9 - 3.13 (CI runs this matrix).

## Project layout

| Path | Purpose |
| --- | --- |
| `src/sql_explain_doctor/parsers/` | Format detection and parsers (PG JSON/text, MySQL JSON/table, slow logs) |
| `src/sql_explain_doctor/predicates.py` | Lightweight SQL predicate / clause extraction |
| `src/sql_explain_doctor/rules.py` | Diagnostic rules |
| `src/sql_explain_doctor/index_advisor.py` | `CREATE INDEX` suggestions |
| `src/sql_explain_doctor/scoring.py` | Health score and grade |
| `src/sql_explain_doctor/render.py` | text / markdown / json output |
| `src/sql_explain_doctor/cli.py` | Command line interface |
| `examples/` | Sample plans and slow logs |

## Adding a diagnostic rule

1. Add the rule in `rules.py` and emit `Finding` objects with a stable `rule` id,
   a severity (`critical`, `high`, `medium`, `low`, `info`), a plain-language message,
   quantitative `evidence` and a recommendation.
2. Add unit tests in `tests/` (and an example file if a new input shape is needed).
3. Document the rule in `README.md` / `README_ZH.md` and add an entry to `CHANGELOG.md`.

## Pull requests

- Keep changes focused and include tests.
- Use `from __future__ import annotations` and stay compatible with Python 3.9.
- Describe user-visible changes in the PR description.

By contributing you agree that your contributions are licensed under the MIT License.
