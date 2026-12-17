"""Deterministic Python source mover and line-budget guard.

Moves AST-selected declarations without regenerating their bodies. Source spans
are checked against a SHA-256 captured when the plan is created; updates are
staged, syntax-checked, size-checked, and then atomically replaced.

Usage:
    python tools/refactor_python.py inventory harness
    python tools/refactor_python.py check harness --limit 600
    python tools/refactor_python.py plan harness --limit 600 > refactor-plan.json
    python tools/refactor_python.py apply refactor-plan.json

Plan schema (paths are relative to the plan's root):
    {"root": "harness", "limit": 600, "moves": [{
      "source": "mini_harness/example.py",
      "destination": "mini_harness/example_part.py",
      "symbols": ["Example", "helper"],
      "destination_header": "from __future__ import annotations\\n...",
      "source_insert": "from .example_part import Example, helper\\n"
    }]}

For an existing destination, include its ``destination_sha256`` plus a
1-based ``destination_line`` (insertion before that line; N+1 appends) and an
optional ``destination_indent`` measured in spaces. Stale destination plans
are rejected before writing.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import os
import tempfile
import textwrap
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


DEFAULT_LIMIT = 600
SKIP_DIRS = {
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".mini-harness", "build", "dist",
}


@dataclass(frozen=True)
class Declaration:
    qualname: str
    kind: str
    start: int
    end: int
    indent: int


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _source_files(root: Path) -> Iterable[Path]:
    for path in sorted(root.rglob("*.py")):
        if not any(part in SKIP_DIRS for part in path.parts):
            yield path


def _declarations(tree: ast.AST) -> list[Declaration]:
    result: list[Declaration] = []

    def visit(nodes: list[ast.stmt], prefix: str = "") -> None:
        for node in nodes:
            if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            name = f"{prefix}.{node.name}" if prefix else node.name
            decorators = [item.lineno for item in node.decorator_list]
            start = min(decorators, default=node.lineno)
            result.append(
                Declaration(
                    name,
                    type(node).__name__,
                    start,
                    node.end_lineno or node.lineno,
                    node.col_offset,
                )
            )
            if isinstance(node, ast.ClassDef):
                visit(node.body, name)

    visit(tree.body)
    return result


def _line_count(text: str) -> int:
    return len(text.splitlines())


def inventory(root: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in _source_files(root):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        records.append(
            {
                "path": path.relative_to(root).as_posix(),
                "lines": _line_count(source),
                "sha256": _sha(source),
                "declarations": [item.__dict__ for item in _declarations(tree)],
            }
        )
    return records


def check(root: Path, limit: int) -> list[tuple[Path, int]]:
    failures: list[tuple[Path, int]] = []
    for path in _source_files(root):
        lines = _line_count(path.read_text(encoding="utf-8"))
        if lines > limit:
            failures.append((path, lines))
    return failures


def _module_preamble(lines: list[str]) -> int:
    """Return insertion point after a module docstring and future imports."""
    tree = ast.parse("\n".join(lines))
    body = tree.body
    index = 0
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        index = body[0].end_lineno or body[0].lineno
    for node in body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            index = max(index, node.end_lineno or node.lineno)
    return index


def _leading_comment_start(lines: list[str], line_number: int, lower_bound: int) -> int:
    """Attach directly preceding comment blocks to the declaration."""
    start = line_number - 1
    while start > lower_bound:
        previous = lines[start - 1]
        if not previous.strip():
            break
        if previous.lstrip().startswith("#"):
            start -= 1
            continue
        break
    return start


def _resolve_declarations(tree: ast.Module) -> dict[str, tuple[ast.AST, Declaration]]:
    result: dict[str, tuple[ast.AST, Declaration]] = {}

    def visit(nodes: list[ast.stmt], prefix: str = "") -> None:
        for node in nodes:
            if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            qualname = f"{prefix}.{node.name}" if prefix else node.name
            decorators = [item.lineno for item in node.decorator_list]
            declaration = Declaration(
                qualname,
                type(node).__name__,
                min(decorators, default=node.lineno),
                node.end_lineno or node.lineno,
                node.col_offset,
            )
            result[qualname] = (node, declaration)
            if isinstance(node, ast.ClassDef):
                visit(node.body, qualname)

    visit(tree.body)
    return result


def _add_class_base(source: str, tree: ast.Module, class_name: str, base: str) -> str:
    resolved = _resolve_declarations(tree)
    entry = resolved.get(class_name)
    if entry is None or not isinstance(entry[0], ast.ClassDef):
        raise ValueError(f"Classe de origem n\u00e3o encontrada: {class_name}")
    node = entry[0]
    if any(ast.unparse(item).split(".")[-1] == base.split(".")[-1] for item in node.bases):
        return source

    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    class_token = next(
        (
            index
            for index, token in enumerate(tokens[:-1])
            if token.type == tokenize.NAME
            and token.string == "class"
            and token.start[0] == node.lineno
            and tokens[index + 1].type == tokenize.NAME
            and tokens[index + 1].string == node.name
        ),
        None,
    )
    if class_token is None:
        raise ValueError(f"Cabe\u00e7alho da classe n\u00e3o localizado: {class_name}")

    depth = 0
    colon = None
    for token in tokens[class_token + 2:]:
        if token.type != tokenize.OP:
            continue
        if token.string in "([{":
            depth += 1
        elif token.string in ")]}":
            depth -= 1
        elif token.string == ":" and depth == 0:
            colon = token
            break
    if colon is None:
        raise ValueError(f"Dois-pontos do cabe\u00e7alho n\u00e3o localizado: {class_name}")

    lines = source.splitlines(keepends=True)
    offset = sum(len(line) for line in lines[: colon.start[0] - 1]) + colon.start[1]
    insertion = f", {base}" if node.bases else f"({base})"
    return source[:offset] + insertion + source[offset:]


def _apply_move(root: Path, move: dict[str, Any], limit: int) -> dict[Path, str]:
    source_path = root / move["source"]
    destination_path = root / move["destination"]
    original = source_path.read_text(encoding="utf-8")
    expected_hash = move.get("source_sha256")
    if not expected_hash or _sha(original) != expected_hash:
        raise ValueError(f"Origem mudou desde o plano: {source_path}")

    source_tree = ast.parse(original, filename=str(source_path))
    source_lines = original.splitlines()
    resolved = _resolve_declarations(source_tree)
    selected: list[tuple[str, ast.AST, Declaration]] = []
    for name in move["symbols"]:
        if name not in resolved:
            raise ValueError(f"S\u00edmbolo n\u00e3o encontrado em {source_path}: {name}")
        node, declaration = resolved[name]
        selected.append((name, node, declaration))

    spans: list[tuple[int, int, str, ast.AST, Declaration]] = []
    for name, node, declaration in selected:
        lower_bound = 0
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and "." in name:
            parent_name = name.rsplit(".", 1)[0]
            parent = resolved.get(parent_name)
            if parent:
                lower_bound = parent[1].start
        start = _leading_comment_start(source_lines, declaration.start, lower_bound)
        end = declaration.end
        spans.append((start, end, name, node, declaration))

    if any("." in name for name, *_ in selected) and not move.get("destination_class"):
        raise ValueError("Mover m\u00e9todo exige destination_class para preservar seu escopo")

    spans.sort()
    for first, second in zip(spans, spans[1:]):
        if first[1] >= second[0]:
            raise ValueError("S\u00edmbolos selecionados se sobrep\u00f5em ou est\u00e3o aninhados")

    chunks: list[str] = []
    for start, end, _name, _node, declaration in spans:
        chunk = "\n".join(source_lines[start:end])
        if declaration.indent:
            chunk = textwrap.dedent(chunk)
        chunks.append(chunk.rstrip())

    remove = [False] * len(source_lines)
    for start, end, *_ in spans:
        for index in range(start, end):
            remove[index] = True
    remaining = [line for index, line in enumerate(source_lines) if not remove[index]]
    source_text = "\n".join(remaining).rstrip() + "\n"
    if move.get("source_class") and move.get("add_base"):
        source_text = _add_class_base(
            source_text,
            source_tree,
            str(move["source_class"]),
            str(move["add_base"]),
        )
    source_insert = str(move.get("source_insert", ""))
    if source_insert:
        source_lines_after = source_text.splitlines()
        point = _module_preamble(source_lines_after)
        source_lines_after[point:point] = source_insert.rstrip().splitlines() + [""]
        source_text = "\n".join(source_lines_after).rstrip() + "\n"

    moved_text = "\n\n".join(chunks).rstrip()
    wrapper = move.get("destination_class")
    destination_exists = destination_path.exists()
    if destination_exists:
        destination_original = destination_path.read_text(encoding="utf-8")
        destination_hash = move.get("destination_sha256")
        if not destination_hash or _sha(destination_original) != destination_hash:
            raise ValueError(f"Destino mudou desde o plano: {destination_path}")
        insertion_line = move.get("destination_line")
        destination_lines = destination_original.splitlines()
        if not isinstance(insertion_line, int) or not 1 <= insertion_line <= len(destination_lines) + 1:
            raise ValueError("destination_line deve ser uma linha 1-based existente ou N+1 para anexar")
        indent = move.get("destination_indent", 0)
        if not isinstance(indent, int) or indent < 0:
            raise ValueError("destination_indent deve ser um inteiro >= 0")
        if wrapper:
            indent = move.get("destination_indent", 4)
            if not isinstance(indent, int) or indent < 1:
                raise ValueError("M\u00e9todos precisam de destination_indent >= 1 no destino existente")
        moved_text = textwrap.indent(moved_text, " " * indent) if indent else moved_text
        insert_at = insertion_line - 1
        moved_lines = moved_text.splitlines()
        destination_lines[insert_at:insert_at] = moved_lines + ([""] if insert_at < len(destination_lines) else [])
        destination_text = "\n".join(destination_lines).rstrip() + "\n"
    elif wrapper:
        moved_text = f"class {wrapper}:\n" + textwrap.indent(moved_text, "    ")
        destination_header = str(move.get("destination_header", "")).rstrip()
        destination_text = (destination_header + "\n\n" if destination_header else "")
        destination_text += moved_text + "\n"
    else:
        destination_header = str(move.get("destination_header", "")).rstrip()
        destination_text = (destination_header + "\n\n" if destination_header else "")
        destination_text += moved_text + "\n"

    if _line_count(source_text) > limit:
        raise ValueError(f"Origem ainda excede {limit} linhas: {source_path} ({_line_count(source_text)})")
    if _line_count(destination_text) > limit:
        raise ValueError(f"Destino excede {limit} linhas: {destination_path} ({_line_count(destination_text)})")
    ast.parse(source_text, filename=str(source_path))
    ast.parse(destination_text, filename=str(destination_path))
    return {source_path: source_text, destination_path: destination_text}


def apply_plan(plan_path: Path) -> None:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    root = (plan_path.parent / plan.get("root", ".")).resolve()
    limit = int(plan.get("limit", DEFAULT_LIMIT))
    sources = [move["source"] for move in plan.get("moves", [])]
    if len(sources) != len(set(sources)):
        raise ValueError("Use um plano por arquivo de origem; isso evita aplicar offsets sobre linhas j\u00e1 movidas")
    staged: dict[Path, str] = {}
    for move in plan.get("moves", []):
        staged.update(_apply_move(root, move, limit))

    # Validate the complete staged workspace before touching any source file.
    for path, text in staged.items():
        ast.parse(text, filename=str(path))
    originals = {path: path.read_bytes() if path.exists() else None for path in staged}
    written: list[Path] = []
    try:
      for path, text in staged.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
            ) as temp:
                temp.write(text)
                temp_name = temp.name
            os.replace(temp_name, path)
            written.append(path)
        finally:
            if temp_name and os.path.exists(temp_name):
                os.unlink(temp_name)
    except Exception:
        for path in reversed(written):
            previous = originals[path]
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(previous)
        raise


def make_plan(root: Path, limit: int) -> dict[str, Any]:
    records = inventory(root)
    return {
        "root": str(root.resolve()),
        "limit": limit,
        "files": records,
        "moves": [],
        "over_limit": [item for item in records if item["lines"] > limit],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("inventory", "check", "plan"):
        cmd = sub.add_parser(name)
        cmd.add_argument("root", type=Path)
        cmd.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    apply = sub.add_parser("apply")
    apply.add_argument("plan", type=Path)
    args = parser.parse_args(argv)

    if args.command == "inventory":
        print(json.dumps(inventory(args.root.resolve()), ensure_ascii=False, indent=2))
    elif args.command == "check":
        failures = check(args.root.resolve(), args.limit)
        if failures:
            for path, lines in failures:
                print(f"{lines:5} {path}")
            return 1
        print(f"OK: todos os arquivos Python t\u00eam at\u00e9 {args.limit} linhas.")
    elif args.command == "plan":
        print(json.dumps(make_plan(args.root, args.limit), ensure_ascii=False, indent=2))
    else:
        apply_plan(args.plan.resolve())
        print("Plano aplicado; origens e destinos passaram pela valida\u00e7\u00e3o AST e pelo limite.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
