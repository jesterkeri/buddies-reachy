"""Reject unbounded Starlette request body reads."""

from __future__ import annotations

import ast
from pathlib import Path


ALLOWED = {"_read_body_capped", "_read_body_capped_for_route", "_json_body"}
REQUEST_TYPE_NAMES = {"Request"}


class BodyReadVisitor(ast.NodeVisitor):
    def __init__(self, path: Path):
        self.path = path
        self.errors: list[str] = []
        self.stack: list[ast.AST] = []
        self.request_names: set[str] = {"req", "request"}

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        prior = set(self.request_names)
        for arg in node.args.args + node.args.kwonlyargs:
            annotation = arg.annotation
            if isinstance(annotation, ast.Name) and annotation.id in REQUEST_TYPE_NAMES:
                self.request_names.add(arg.arg)
        self.stack.append(node)
        self.generic_visit(node)
        self.stack.pop()
        self.request_names = prior

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr in {"json", "body"}
            and isinstance(func.value, ast.Name)
            and func.value.id in self.request_names
        ):
            enclosing = next(
                (item for item in reversed(self.stack) if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))),
                None,
            )
            if enclosing is None or enclosing.name not in ALLOWED:
                self.errors.append(f"{self.path}:{node.lineno}: unbounded {func.value.id}.{func.attr}()")
        self.generic_visit(node)


def test_no_unbounded_body_reads() -> None:
    errors: list[str] = []
    for path in Path(__file__).parent.rglob("*.py"):
        if path.name.startswith("test_"):
            continue
        visitor = BodyReadVisitor(path)
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        errors.extend(visitor.errors)
    assert not errors, "\n".join(errors)


if __name__ == "__main__":
    test_no_unbounded_body_reads()
    print("PASS: no unbounded request body reads")
