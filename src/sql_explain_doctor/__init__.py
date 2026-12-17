"""sql-explain-doctor: offline EXPLAIN plan and slow query log diagnostics.

Pure standard library, no runtime dependencies.
"""

from __future__ import annotations

__version__ = "0.1.0"

from .analyzer import AnalysisResult, analyze_text  # noqa: E402

__all__ = ["__version__", "AnalysisResult", "analyze_text"]
