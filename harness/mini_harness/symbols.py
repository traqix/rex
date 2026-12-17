"""Extração de símbolos do Python via AST (funções, métodos, classes, aninhadas).

É a base do "Code Context Engine": saber onde está cada definição, quais
funções ela tem dentro e o que ela chama — tudo local, sem gastar token.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any, Iterable

# Confiança de uma relação (call graph / referência). Um grafo feito por AST
# não é exato: chamada dinâmica, decorator, reflexão e método de instância não
# resolvem estaticamente. Nunca apresentar suposição como fato.
EXACT = "EXACT"
LIKELY = "LIKELY"
UNRESOLVED = "UNRESOLVED"

# `constant` = atribuição de nível de módulo (`TOOL_SPECS = [...]`). Sem isso,
# módulos que são basicamente DADOS (tabelas de schemas, listas de nomes) não
# apareciam no índice e o modelo tinha de relê-los com `read_file`, faixa por
# faixa, gastando uma volta por leitura.
SYMBOL_KINDS = ("function", "method", "class", "constant")

# Constante que vale a pena mostrar num mapa/listagem de orientação: um bloco
# de verdade (tabela, lista de configuração). `EXACT = "EXACT"` não ajuda
# ninguém a se orientar — quem precisa dela acha com `search_symbols`.
CONSTANT_MIN_LINES_FOR_MAP = 4

# Chamadas de builtin não interessam ao grafo (poluiriam "não resolvidas").
BUILTIN_CALLS = frozenset(
    {
        "abs", "all", "any", "bool", "bytes", "callable", "dict", "dir", "divmod",
        "enumerate", "filter", "float", "format", "frozenset", "getattr", "hasattr",
        "hash", "id", "int", "isinstance", "issubclass", "iter", "len", "list",
        "map", "max", "min", "next", "object", "open", "ord", "pow", "print",
        "range", "repr", "reversed", "round", "set", "setattr", "slice", "sorted",
        "str", "sum", "super", "tuple", "type", "vars", "zip",
    }
)


@dataclass(frozen=True)
class Symbol:
    """Uma definição no código: função, método ou classe."""

    name: str
    qualname: str          # "process_order.validate" (aninhada) / "Agent.run"
    kind: str              # function | method | class
    path: str              # relativo ao workspace, barras normais
    start: int             # 1-based, incluindo decorators
    end: int
    signature: str = ""    # "def criar(dados: dict) -> str"
    parent: str = ""       # qualname do pai (classe ou função externa)
    doc: str = ""          # primeira linha da docstring
    nested: tuple[str, ...] = ()     # qualnames das funções/classes aninhadas
    calls: tuple[str, ...] = ()      # nomes chamados (inclui os das aninhadas)
    decorators: tuple[str, ...] = ()

    @property
    def span(self) -> str:
        return f"{self.start}-{self.end}"

    @property
    def call_names(self) -> frozenset[str]:
        """Só o nome final de cada chamada (para 'quem usa quem')."""
        return frozenset(nome.rsplit(".", 1)[-1] for nome in self.calls)

    @property
    def lines(self) -> int:
        return max(0, self.end - self.start + 1)

    def header(self, *, with_doc: bool = True) -> str:
        """Uma linha compacta: `arquivo:linhas  kind  assinatura  — doc`."""
        texto = f"{self.path}:{self.span}  {self.kind}  {self.signature or self.name}"

        if with_doc and self.doc:
            texto += f"  — {self.doc}"

        return texto

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "qualname": self.qualname,
            "kind": self.kind,
            "path": self.path,
            "start": self.start,
            "end": self.end,
            "signature": self.signature,
            "parent": self.parent,
            "doc": self.doc,
            "nested": list(self.nested),
            "calls": list(self.calls),
            "decorators": list(self.decorators),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Symbol":
        return cls(
            name=str(data.get("name") or ""),
            qualname=str(data.get("qualname") or ""),
            kind=str(data.get("kind") or "function"),
            path=str(data.get("path") or ""),
            start=int(data.get("start") or 0),
            end=int(data.get("end") or 0),
            signature=str(data.get("signature") or ""),
            parent=str(data.get("parent") or ""),
            doc=str(data.get("doc") or ""),
            nested=tuple(data.get("nested") or ()),
            calls=tuple(data.get("calls") or ()),
            decorators=tuple(data.get("decorators") or ()),
        )


# ----------------------------------------------------------------------
# AST
# ----------------------------------------------------------------------

def _start_line(node: ast.AST) -> int:
    linhas = [getattr(node, "lineno", 0) or 0]
    linhas += [getattr(item, "lineno", 0) or 0 for item in getattr(node, "decorator_list", None) or ()]
    validos = [linha for linha in linhas if linha]

    return min(validos) if validos else 0


def _signature(node: ast.AST) -> str:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(base) for base in node.bases)
        return f"class {node.name}({bases})" if bases else f"class {node.name}"

    args = getattr(node, "args", None)
    retorno = ""
    returns = getattr(node, "returns", None)

    if returns is not None:
        retorno = f" -> {ast.unparse(returns)}"

    return f"def {node.name}({ast.unparse(args) if args else ''}){retorno}"


def _doc(node: ast.AST) -> str:
    texto = (ast.get_docstring(node) or "").strip()
    primeira = texto.splitlines()[0] if texto else ""

    return primeira[:110]


def show_in_map(symbol: Symbol) -> bool:
    """Este símbolo entra no mapa/listagem de orientação?

    Funções e classes sempre; constantes só quando são bloco de verdade
    (ver `CONSTANT_MIN_LINES_FOR_MAP`).
    """
    return (
        symbol.kind != "constant"
        or symbol.lines >= CONSTANT_MIN_LINES_FOR_MAP
    )


def _resumo_valor(valor: ast.AST | None) -> str:
    """Descrição curta do valor de uma atribuição (o conteúdo vem no read_symbol)."""
    if valor is None:
        return ""

    if isinstance(valor, ast.Dict):
        return f"{{ \u2026 {len(valor.keys)} chaves }}"

    if isinstance(valor, (ast.List, ast.Tuple, ast.Set)):
        abre, fecha = (
            ("[", "]") if isinstance(valor, ast.List)
            else ("(", ")") if isinstance(valor, ast.Tuple)
            else ("{", "}")
        )
        return f"{abre} \u2026 {len(valor.elts)} itens {fecha}"

    try:
        return ast.unparse(valor).splitlines()[0].strip()
    except Exception:
        return ""


def _constant_signature(name: str, valor: ast.AST | None) -> str:
    resumo = _resumo_valor(valor)

    if not resumo:
        return name

    return f"{name} = {resumo[:110]}"


def _calls_of(node: ast.AST) -> tuple[str, ...]:
    """Chamadas do símbolo, com o receptor quando houver.

    O formato importa para não inventar dependência:

    - `"nome"`      → chamada direta (`validate_user(...)`), resolvível;
    - `"recv.nome"` → `self.metodo(...)`, `modulo.funcao(...)`, `Classe.m(...)`;
    - `".nome"`     → método em receptor desconhecido (`algo.append(...)`):
                      NUNCA é resolvido para um `append` qualquer do projeto.
    """
    nomes: list[str] = []
    vistos: set[str] = set()

    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue

        func = child.func

        if isinstance(func, ast.Name):
            nome = func.id
        elif isinstance(func, ast.Attribute):
            receptor = func.value
            base = receptor.id if isinstance(receptor, ast.Name) else ""
            nome = f"{base}.{func.attr}" if base else f".{func.attr}"
        else:
            continue

        final = nome.rsplit(".", 1)[-1] if nome else ""

        if not final or nome in vistos or final in BUILTIN_CALLS:
            continue

        vistos.add(nome)
        nomes.append(nome)

    return tuple(nomes)


def _child_defs(node: ast.AST) -> list[ast.AST]:
    """Definições diretamente aninhadas (não desce em outra definição)."""
    achados: list[ast.AST] = []

    def percorrer(corpo: Iterable[ast.AST]) -> None:
        for item in corpo:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                achados.append(item)
            elif isinstance(item, (ast.If, ast.Try, ast.For, ast.While, ast.With)):
                for campo in ("body", "orelse", "finalbody"):
                    percorrer(getattr(item, campo, None) or ())
                for handler in getattr(item, "handlers", None) or ():
                    percorrer(getattr(handler, "body", None) or ())

    percorrer(getattr(node, "body", None) or ())

    return achados


class _Collector(ast.NodeVisitor):
    """Percorre a árvore anotando símbolos, pais e funções aninhadas."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.symbols: list[Symbol] = []
        self._stack: list[tuple[str, str]] = []  # (qualname, kind)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self._add(node, "function")

    def visit_Assign(self, node: ast.Assign) -> None:  # noqa: N802
        self._add_constant(node, node.targets, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:  # noqa: N802
        self._add_constant(node, [node.target], node.value)

    def _add_constant(
        self,
        node: ast.AST,
        targets: list[ast.expr],
        valor: ast.AST | None,
    ) -> None:
        """`NOME = valor` no nível de módulo vira símbolo `constant`.

        Só nível de módulo (atributo de classe e variável local ficam de fora):
        o que interessa é a tabela/constante que o modelo precisa ver inteira —
        `TOOL_SPECS`, `TOOL_NAMES`, listas de configuração. A faixa de linhas é
        exatamente a da atribuição, então `read_symbol("TOOL_SPECS")` devolve o
        bloco sem o modelo precisar adivinhar offset/limit.
        """
        if self._stack:  # dentro de função ou classe: não é constante de módulo
            return

        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            return

        nome = targets[0].id

        if not nome:
            return

        inicio = _start_line(node)

        self.symbols.append(
            Symbol(
                name=nome,
                qualname=nome,
                kind="constant",
                path=self.path,
                start=inicio,
                end=getattr(node, "end_lineno", None) or inicio,
                signature=_constant_signature(nome, valor),
                parent="",
                doc="",
                nested=(),
                calls=_calls_of(node) if valor is not None else (),
                decorators=(),
            )
        )

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        self._add(node, "function")

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        self._add(node, "class")

    def _add(self, node: ast.AST, kind: str) -> None:
        parent_qual, parent_kind = self._stack[-1] if self._stack else ("", "")
        nome = getattr(node, "name", "")
        qualname = f"{parent_qual}.{nome}" if parent_qual else nome

        if kind == "function" and parent_kind == "class":
            kind = "method"

        aninhados = tuple(
            f"{qualname}.{getattr(child, 'name', '')}" for child in _child_defs(node)
        )

        self.symbols.append(
            Symbol(
                name=nome,
                qualname=qualname,
                kind=kind,
                path=self.path,
                start=_start_line(node),
                end=getattr(node, "end_lineno", None) or getattr(node, "lineno", 0),
                signature=_signature(node),
                parent=parent_qual,
                doc=_doc(node),
                nested=aninhados,
                calls=_calls_of(node),
                decorators=tuple(
                    ast.unparse(item)
                    for item in (getattr(node, "decorator_list", None) or ())
                ),
            )
        )

        self._stack.append((qualname, kind))
        self.generic_visit(node)
        self._stack.pop()


# ----------------------------------------------------------------------
# Módulos e imports
# ----------------------------------------------------------------------

def module_name(path: str) -> tuple[str, bool]:
    """`pkg/mod.py` -> ("pkg.mod", False); `pkg/__init__.py` -> ("pkg", True)."""
    partes = path.replace("\\", "/").split("/")

    if not partes:
        return "", False

    ultimo = partes[-1]
    pacote = ultimo == "__init__.py"
    partes[-1] = ultimo[:-3] if ultimo.endswith(".py") else ultimo

    if pacote:
        partes = partes[:-1]

    return ".".join(parte for parte in partes if parte), pacote


def resolve_relative(
    modulo_arquivo: str, eh_pacote: bool, level: int, modulo: str | None
) -> str:
    """`from ..x import y` -> nome absoluto do módulo, usando o arquivo atual."""
    partes = modulo_arquivo.split(".") if modulo_arquivo else []

    if not eh_pacote:
        partes = partes[:-1]

    if level > 1:
        corte = level - 1
        partes = partes[:-corte] if corte <= len(partes) else []

    if modulo:
        partes = partes + modulo.split(".")

    return ".".join(parte for parte in partes if parte)


def imports_of(
    tree: ast.Module, modulo_arquivo: str, eh_pacote: bool
) -> dict[str, str]:
    """Mapa `nome local` -> `"modulo"` ou `"modulo|nome"`."""
    mapa: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mapa[alias.asname or alias.name.split(".")[0]] = alias.name

        elif isinstance(node, ast.ImportFrom):
            level = int(node.level or 0)

            # level 0 = import absoluto: o módulo é o que está escrito.
            base = (
                resolve_relative(modulo_arquivo, eh_pacote, level, node.module)
                if level > 0
                else (node.module or "")
            )

            for alias in node.names:
                if alias.name == "*":
                    continue

                mapa[alias.asname or alias.name] = f"{base}|{alias.name}"

    return mapa


def _is_main_guard(test: ast.AST) -> bool:
    """`if __name__ == "__main__":` (aceita `is`, `==` e a ordem invertida)."""
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return False

    if not isinstance(test.ops[0], (ast.Eq, ast.Is)):
        return False

    lados = [ast.unparse(test.left)] + [ast.unparse(item) for item in test.comparators]
    textos = {lado.strip("'\"") for lado in lados}

    return "__name__" in lados and "__main__" in textos


def has_main_guard(tree: ast.Module) -> bool:
    """O arquivo executa algo quando chamado direto (`python arquivo.py`)? """
    for node in tree.body:
        if isinstance(node, ast.If) and _is_main_guard(node.test):
            return True

    return False


def index_source(
    path: str, texto: str
) -> tuple[list[Symbol], dict[str, str], str, bool]:
    """Símbolos, imports e se é entry point. Erro de sintaxe nunca derruba."""
    try:
        tree = ast.parse(texto, filename=path)
    except SyntaxError as exc:
        return [], {}, f"SyntaxError: {exc.msg} (linha {exc.lineno})", False

    modulo, eh_pacote = module_name(path)
    coletor = _Collector(path)
    coletor.visit(tree)

    return (
        coletor.symbols,
        imports_of(tree, modulo, eh_pacote),
        "",
        has_main_guard(tree),
    )
