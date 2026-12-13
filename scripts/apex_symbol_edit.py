"""Project an exact Python definition and reconstruct a full-file proposal."""

import ast
import io
from pathlib import Path

_DEFINITIONS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def parse_symbol_targets(values: list[str], files: list[str]) -> dict[str, str]:
    targets = {}
    for value in values:
        path, separator, symbol = value.rpartition(":")
        if (
            not separator
            or path not in files
            or path in targets
            or Path(path).suffix != ".py"
            or not all(part.isidentifier() for part in symbol.split("."))
        ):
            raise ValueError(
                "Use --edit-symbol FILE.py:Qualified.name once per corresponding --file"
            )
        targets[path] = symbol
    return targets


def _definition(tree: ast.Module, symbol: str):
    node = tree
    for part in symbol.split("."):
        body = node.body
        matches = [
            index
            for index, child in enumerate(body)
            if isinstance(child, _DEFINITIONS) and child.name == part
        ]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one definition for {symbol}")
        index = matches[0]
        node = body[index]
    return body, index, node


def _span(lines: list[str], node) -> tuple[int, int]:
    start = node.lineno - 1
    if node.decorator_list:
        indent = lines[start][: node.col_offset]
        start = node.decorator_list[0].lineno - 1
        while start >= 0 and not lines[start].startswith(indent + "@"):
            start -= 1
        if start < 0:
            raise ValueError("Cannot locate the first decorator")
    return start, node.end_lineno


def project(source: str, symbol: str) -> str:
    lines = io.StringIO(source, newline="").readlines()
    _, _, node = _definition(ast.parse(source), symbol)
    start, end = _span(lines, node)
    return "".join(lines[start:end])


def replace_symbol(source: str, symbol: str, replacement: str) -> str:
    lines = io.StringIO(source, newline="").readlines()
    original_tree = ast.parse(source)
    body, index, original = _definition(original_tree, symbol)
    start, end = _span(lines, original)
    replacement = replacement.strip("\r\n")
    parsed = ast.parse(
        "if True:\n" + replacement if original.col_offset else replacement
    )
    definitions = parsed.body
    if original.col_offset:
        if len(definitions) != 1:
            raise ValueError("Replacement must stay within its original indentation")
        definitions = definitions[0].body
    if len(definitions) != 1 or type(definitions[0]) is not type(original):
        raise ValueError(
            "Return exactly the selected definition with its original kind"
        )
    revised = definitions[0]
    if revised.name != original.name:
        raise ValueError("The selected definition must keep its original name")
    last = lines[end - 1]
    line_ending = (
        "\r\n" if last.endswith("\r\n") else "\r" if last.endswith("\r") else "\n"
    )
    replacement = replacement.replace("\r\n", "\n").replace("\r", "\n")
    if line_ending != "\n":
        replacement = replacement.replace("\n", line_ending)
    if end < len(lines) or lines[end - 1].endswith(("\r", "\n")):
        replacement += line_ending
    result = "".join(lines[:start]) + replacement + "".join(lines[end:])
    body[index] = revised
    if ast.dump(ast.parse(result)) != ast.dump(original_tree):
        raise ValueError(
            "Replacement must keep the original indentation and edit only the selected definition"
        )
    return result
