"""What a chat adapter does with a pressed button, by its syntax tree.

Two tests held the exact text ``action.kind in ("hitl", "swarm", "run",
"xreply")``, so a new kind of button failed both in every adapter's name.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import NamedTuple

ADAPTERS = Path(__file__).resolve().parents[1] / "kazma-gateway" / "kazma_gateway" / "adapters"
NAMES = ("telegram", "discord", "slack", "whatsapp")


class KindTest(NamedTuple):
    """One ``action.kind in (...)`` of an adapter."""

    line: int
    kinds: frozenset[str]
    #: ``and press_needs_admin(...)`` stands beside it.
    asks_admin: bool

    @property
    def is_press_gate(self) -> bool:
        """The gate every approval press goes through, whoever pressed."""
        return {"hitl", "swarm"} <= self.kinds


def kind_tests(source: str) -> list[KindTest]:
    tree = ast.parse(source)
    asking = {
        id(value): any(isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "press_needs_admin"
                       for other in node.values for n in ast.walk(other))
        for node in ast.walk(tree) if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And)
        for value in node.values
    }
    return sorted(
        KindTest(node.lineno, frozenset(e.value for e in node.comparators[0].elts if isinstance(e, ast.Constant)),
                 asking.get(id(node), False))
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare) and isinstance(node.ops[0], ast.In)
        and ast.unparse(node.left) == "action.kind" and isinstance(node.comparators[0], (ast.Tuple, ast.Set, ast.List))
    )


def adapter_kind_tests(name: str) -> list[KindTest]:
    return kind_tests((ADAPTERS / f"{name}.py").read_text(encoding="utf-8"))
