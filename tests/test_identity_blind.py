"""AST-enforced invariant: the resolution path is blind to the planted answer key.

`identity.py` claims in its docstring that it must never import `truth`, and more
broadly the resolve -> gate -> clear decision path must not -- only the generator
(`emit`), the scorer (`proof`), and the leverage measurement (`epsilon`) may import
it. This test parses each module's AST (no import side effects) and fails if a
decision-path module reaches for `truth`. The exit code is the assertion: the
hold-don't-guess doctrine is worthless if the thing making the decision can peek.
"""

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "moneyscalar"

# Modules that MAKE or EXECUTE reconciliation decisions -- must be blind to `truth`.
DECISION_PATH = [
    "identity",
    "normalize",
    "detectors",
    "gate",
    "review",
    "clearing",
    "aliases",
    "ingest",
    "pipeline",
]

# Modules sanctioned to see the answer key: the generator, the scorer, the measurement.
SANCTIONED = ["emit", "proof", "epsilon"]


def _imports_truth(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module and "truth" in node.module.split("."):
                return True
            # `from . import truth` / `from moneyscalar import truth`
            if any(alias.name == "truth" for alias in node.names):
                return True
        elif isinstance(node, ast.Import):
            if any("truth" in alias.name.split(".") for alias in node.names):
                return True
    return False


def test_decision_path_never_imports_truth():
    offenders = [m for m in DECISION_PATH if _imports_truth(PKG / f"{m}.py")]
    assert not offenders, (
        "decision-path modules must be blind to the answer key, but these import "
        f"`truth`: {offenders}"
    )


def test_identity_is_blind_to_truth():
    # The specific invariant identity.py's docstring asserts.
    assert not _imports_truth(PKG / "identity.py")


def test_sanctioned_scorer_still_imports_truth():
    # Guards against the invariant being trivially "satisfied" by truth.py being
    # renamed or the scorer silently losing its grader.
    assert _imports_truth(PKG / "proof.py"), "proof.py is the scorer; it must import `truth`"
