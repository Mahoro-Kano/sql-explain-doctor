"""Command line interface for sql-explain-doctor."""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional, Sequence

from . import __version__
from .analyzer import AnalysisResult, SourceResult, analyze_text
from .parsers import DIALECTS, ParseError
from .render import FORMATS, color_enabled, render


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sql-explain-doctor",
        description="Offline diagnostics for PostgreSQL/MySQL EXPLAIN plans and slow query logs.",
        epilog="Reads from stdin when no files are given or when a file is '-'.",
    )
    p.add_argument("files", nargs="*", metavar="FILE",
                   help="EXPLAIN output or slow log files (default: stdin)")
    p.add_argument("-f", "--format", choices=FORMATS, default="text",
                   help="output format (default: text)")
    p.add_argument("-d", "--dialect", choices=DIALECTS, default="auto",
                   help="input dialect (default: auto-detect)")
    p.add_argument("--fail-under", type=int, default=None, metavar="SCORE",
                   help="exit with status 1 if the overall health score is below SCORE (0-100)")
    p.add_argument("--no-color", action="store_true", help="disable ANSI colors in text output")
    p.add_argument("--version", action="version", version="sql-explain-doctor " + __version__)
    return p


def _read_file(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.fail_under is not None and not 0 <= args.fail_under <= 100:
        parser.error("--fail-under must be between 0 and 100")

    inputs: List[str] = list(args.files)
    if not inputs:
        inputs = ["-"]
    result = AnalysisResult()
    had_error = False
    stdin_used = False
    for path in inputs:
        if path == "-":
            if stdin_used:
                continue
            stdin_used = True
            text = sys.stdin.read()
            name = "<stdin>"
        else:
            name = path
            try:
                text = _read_file(path)
            except OSError as exc:
                result.sources.append(SourceResult(source=name, format="unknown", error=str(exc)))
                had_error = True
                continue
        try:
            result.sources.append(analyze_text(text, dialect=args.dialect, source=name))
        except ParseError as exc:
            result.sources.append(SourceResult(source=name, format="unknown", error=str(exc)))
            had_error = True

    color = args.format == "text" and color_enabled(args.no_color)
    sys.stdout.write(render(result, args.format, color=color))
    for src in result.errors:
        sys.stderr.write("sql-explain-doctor: %s: %s\n" % (src.source, src.error))
    if had_error:
        return 2
    if args.fail_under is not None and result.score < args.fail_under:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
