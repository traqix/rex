"""Split oversized pytest modules by moving whole AST test functions.

No test body is regenerated. Imports, fixtures, classes, and helpers stay in
one adjacent support module; test functions move as exact source spans, with
decorators, into ordered test modules. The source file hash is checked before
the split is written, and all generated files are parsed and line-checked
before any write occurs.

Usage:
    python tools/split_pytests.py plan harness/tests/test_service.py
    python tools/split_pytests.py apply harness/tests/test_service.py --limit 600
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import os
import tempfile
from pathlib import Path


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _span(node: ast.AST) -> tuple[int, int]:
    decorators = getattr(node, "decorator_list", ())
    start = min((decorator.lineno for decorator in decorators), default=node.lineno)
    return start, node.end_lineno or node.lineno


def build_split(path: Path, limit: int) -> dict[Path, str]:
    source = path.read_text(encoding="utf-8")
    source_hash = _digest(source)
    lines = source.splitlines()
    tree = ast.parse(source, filename=str(path))
    tests = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]
    if not tests:
        raise ValueError(f"Nenhuma fun\u00e7\u00e3o test_* no m\u00f3dulo: {path}")

    module_doc = None
    support_nodes: list[ast.stmt] = []
    for node in tree.body:
        if (
            module_doc is None
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            module_doc = node
        elif node not in tests:
            support_nodes.append(node)

    support_blocks: list[str] = []
    if module_doc is not None:
        a, b = _span(module_doc)
        support_blocks.append("\n".join(lines[a - 1:b]).rstrip())
    for node in support_nodes:
        a, b = _span(node)
        support_blocks.append("\n".join(lines[a - 1:b]).rstrip())
    support_text = "\n\n".join(block for block in support_blocks if block)
    support_text += "\n\n__all__ = [name for name in globals() if not name.startswith('__')]\n"

    module_name = path.stem
    support_path = path.with_name(f"_{module_name}_support.py")
    test_head = f'"""Test cases split from {path.name}; implementations remain in the support module."""\n\nfrom ._{module_name}_support import *\n'
    if len(test_head.splitlines()) > limit:
        raise ValueError("Cabe\u00e7alho excede o limite configurado")

    groups: list[list[str]] = []
    group: list[str] = []
    group_lines = len(test_head.splitlines())
    for node in tests:
        start, end = _span(node)
        block = "\n".join(lines[start - 1:end]).rstrip()
        size = len(block.splitlines()) + 2
        if group and group_lines + size > limit:
            groups.append(group)
            group = []
            group_lines = len(test_head.splitlines())
        if group_lines + size > limit:
            raise ValueError(
                f"Teste individual acima de {limit} linhas: {node.name} ({size})"
            )
        group.append(block)
        group_lines += size
    if group:
        groups.append(group)

    outputs: dict[Path, str] = {support_path: support_text}
    for index, blocks in enumerate(groups, start=1):
        target = path.with_name(f"{module_name}_{index:02d}.py")
        outputs[target] = test_head + "\n\n" + "\n\n".join(blocks).rstrip() + "\n"
    outputs[path] = ""  # Remove the oversized source only after validation.

    for target, text in outputs.items():
        if target != path and target.exists():
            raise FileExistsError(f"Destino j\u00e1 existe: {target}")
        if target != path and len(text.splitlines()) > limit:
            raise ValueError(f"Arquivo gerado excede {limit} linhas: {target}")
        if text:
            ast.parse(text, filename=str(target))
    if _digest(path.read_text(encoding="utf-8")) != source_hash:
        raise RuntimeError("O arquivo de origem mudou durante o planejamento")
    return outputs


def apply_outputs(outputs: dict[Path, str], source: Path) -> None:
    originals = {target: target.read_bytes() if target.exists() else None for target in outputs}
    written: list[Path] = []
    try:
        for target, text in outputs.items():
            if target == source:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", newline="\n", dir=target.parent, delete=False
            ) as temp:
                temp.write(text)
                temporary = Path(temp.name)
            os.replace(temporary, target)
            written.append(target)
        source.unlink()
    except Exception:
        for target in reversed(written):
            previous = originals[target]
            if previous is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(previous)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "apply"):
        command = sub.add_parser(name)
        command.add_argument("source", type=Path)
        command.add_argument("--limit", type=int, default=600)
    args = parser.parse_args(argv)
    outputs = build_split(args.source.resolve(), args.limit)
    print(f"{args.source}: {len(outputs) - 1} arquivos gerados")
    for target, text in outputs.items():
        print(f"{len(text.splitlines()):5} {target}")
    if args.command == "apply":
        apply_outputs(outputs, args.source.resolve())
        print("Split aplicado; corpos movidos por AST e arquivos validados.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
