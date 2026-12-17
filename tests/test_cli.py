import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

import helpers  # noqa: F401
from helpers import EXAMPLES, ROOT, SRC, example
from sql_explain_doctor import __version__
from sql_explain_doctor.cli import main

EX_FILES = ["pg_explain_analyze.json", "pg_explain_analyze.txt", "mysql_explain.json",
            "mysql_explain_table.txt", "mysql_slow.log", "pg_slow.log"]


def run(argv, stdin_text=None):
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdin
    if stdin_text is not None:
        sys.stdin = io.StringIO(stdin_text)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = main(argv)
            except SystemExit as exc:
                rc = exc.code
    finally:
        sys.stdin = old
    return rc, out.getvalue(), err.getvalue()


class OutputFormatTests(unittest.TestCase):
    def test_text_default(self):
        rc, out, err = run([os.path.join(EXAMPLES, "pg_explain_analyze.json")])
        self.assertEqual(rc, 0)
        self.assertIn("sql-explain-doctor report", out)
        self.assertIn("Overall health:", out)
        self.assertIn("Bottlenecks", out)
        self.assertIn("CREATE INDEX", out)
        self.assertNotIn("\033[", out)

    def test_markdown(self):
        rc, out, err = run(["--format", "markdown", os.path.join(EXAMPLES, "mysql_explain.json")])
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("# sql-explain-doctor report"))
        self.assertIn("| # | Severity | Finding |", out)
        self.assertIn("```sql", out)

    def test_json(self):
        rc, out, err = run(["-f", "json", os.path.join(EXAMPLES, "mysql_slow.log")])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["tool"], "sql-explain-doctor")
        self.assertEqual(data["version"], __version__)
        self.assertEqual(data["summary"]["statements"], 3)
        st = data["sources"][0]["statements"][0]
        self.assertIn("findings", st)
        self.assertIn("index_suggestions", st)
        self.assertIn("score", st)
        self.assertTrue(0 <= data["overall_score"] <= 100)

    def test_invalid_format(self):
        rc, out, err = run(["--format", "xml", os.path.join(EXAMPLES, "mysql_slow.log")])
        self.assertEqual(rc, 2)


class CliInputTests(unittest.TestCase):
    def test_stdin_pipe(self):
        rc, out, err = run(["--format", "json"], example("pg_explain_analyze.txt"))
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["sources"][0]["format"], "pg_text")
        self.assertEqual(json.loads(out)["sources"][0]["source"], "<stdin>")

    def test_dash_stdin(self):
        rc, out, err = run(["-", "--format", "json"], example("mysql_explain_table.txt"))
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["sources"][0]["format"], "mysql_table")

    def test_multiple_files(self):
        rc, out, err = run(["-f", "json"] + [os.path.join(EXAMPLES, f) for f in EX_FILES])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["summary"]["sources"], 6)
        self.assertEqual(data["summary"]["errors"], 0)

    def test_file_plus_stdin(self):
        rc, out, err = run(["-f", "json", os.path.join(EXAMPLES, "pg_slow.log"), "-"], example("mysql_slow.log"))
        data = json.loads(out)
        self.assertEqual([s["source"] for s in data["sources"]],
                         [os.path.join(EXAMPLES, "pg_slow.log"), "<stdin>"])

    def test_missing_file(self):
        rc, out, err = run(["does-not-exist.txt"])
        self.assertEqual(rc, 2)
        self.assertIn("does-not-exist.txt", err)

    def test_unparseable_input(self):
        rc, out, err = run([], "this is not a plan")
        self.assertEqual(rc, 2)
        self.assertIn("unable to detect", err)
        rc, out, err = run(["-f", "json"], "")
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["sources"][0]["error"], "empty input")

    def test_dialect_option(self):
        rc, out, err = run(["--dialect", "slowlog", "-f", "json", os.path.join(EXAMPLES, "pg_slow.log")])
        self.assertEqual(rc, 0)
        rc, out, err = run(["--dialect", "postgres", os.path.join(EXAMPLES, "mysql_slow.log")])
        self.assertEqual(rc, 2)

    def test_version(self):
        rc, out, err = run(["--version"])
        self.assertEqual(rc, 0)
        self.assertIn(__version__, out)

    def test_help(self):
        rc, out, err = run(["--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--fail-under", out)


class FailUnderTests(unittest.TestCase):
    def test_fail_under_triggers(self):
        rc, out, err = run(["--fail-under", "50", os.path.join(EXAMPLES, "pg_explain_analyze.json")])
        self.assertEqual(rc, 1)

    def test_fail_under_passes(self):
        rc, out, err = run(["--fail-under", "0", os.path.join(EXAMPLES, "pg_explain_analyze.json")])
        self.assertEqual(rc, 0)
        rc, out, err = run(["--fail-under", "100"],
                           '[{"Plan": {"Node Type": "Index Scan", "Relation Name": "t", "Plan Rows": 1}}]')
        self.assertEqual(rc, 0)

    def test_fail_under_range(self):
        rc, out, err = run(["--fail-under", "101", os.path.join(EXAMPLES, "pg_explain_analyze.json")])
        self.assertEqual(rc, 2)


class EndToEndSubprocessTests(unittest.TestCase):
    def run_mod(self, args, stdin_text=None):
        env = dict(os.environ, PYTHONPATH=SRC)
        return subprocess.run([sys.executable, "-m", "sql_explain_doctor"] + args, input=stdin_text,
                              capture_output=True, text=True, env=env, cwd=ROOT)

    def test_all_examples_all_formats(self):
        for f in EX_FILES:
            for fmt in ("text", "markdown", "json"):
                with self.subTest(file=f, fmt=fmt):
                    p = self.run_mod(["--format", fmt, "--no-color", os.path.join("examples", f)])
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertTrue(p.stdout.strip())
                    if fmt == "json":
                        json.loads(p.stdout)

    def test_stdin_subprocess(self):
        p = self.run_mod(["--format", "json"], example("mysql_explain.json"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["sources"][0]["format"], "mysql_json")

    def test_examples_exist(self):
        for f in EX_FILES:
            self.assertTrue(os.path.exists(os.path.join(EXAMPLES, f)), f)


if __name__ == "__main__":
    unittest.main()
