import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
EXAMPLES = os.path.join(ROOT, "examples")
if SRC not in sys.path:
    sys.path.insert(0, SRC)


def example(name):
    with open(os.path.join(EXAMPLES, name), "r", encoding="utf-8") as fh:
        return fh.read()


def rules_of(stmt):
    return [f.rule for f in stmt.findings]
