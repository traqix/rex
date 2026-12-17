"""Project Map: visão estrutural compacta do projeto, montada do índice local.

Serve para a PRIMEIRA volta de uma tarefa: em vez de o modelo listar pastas e
abrir arquivos para descobrir "o que existe aqui e quem depende de quem", ele
recebe um mapa pequeno (pastas, arquivos, símbolos de topo, imports entre
módulos, entradas e testes) montado por algoritmo — sem nenhum token de LLM.

O orçamento é dividido por seção (módulos, imports, rodapé) para o mapa não
virar "só a listagem da primeira pasta" quando o projeto é grande.
"""

from __future__ import annotations

from collections import defaultdict

from .codeindex import FileEntry, ProjectIndex
from .symbols import show_in_map

# Teto padrão do mapa (é uma visão geral, não um despejo de código).
DEFAULT_MAP_CHARS = 6_000

# Fatia do orçamento para cada seção (o resto fica para o rodapé).
FATIA_MODULOS = 0.60
FATIA_IMPORTS = 0.25

# Quantos símbolos de topo aparecem por arquivo (o resto vira "(+N)").
MAX_SYMBOLS_PER_FILE = 8

# Quantos módulos aparecem por linha do grafo e quantas linhas no total.
MAX_IMPORT_TARGETS = 8
MAX_IMPORT_LINES = 40

# Reserva do rodapé (entradas/testes/próximo passo) — ele sempre aparece.
RESERVA_RODAPE = 620


def _prefixo_dominante(modulos: list[str]) -> str:
    """Primeiro componente de pacote mais comum (`harness.`), se cobrir metade.

    Sem isso o grafo de imports gasta metade dos caracteres repetindo o mesmo
    começo de nome em cada linha.
    """
    validos = [modulo for modulo in modulos if modulo and "." in modulo]

    if not validos:
        return ""

    contagem: dict[str, int] = {}

    for modulo in validos:
        raiz = modulo.split(".")[0]
        contagem[raiz] = contagem.get(raiz, 0) + 1

    raiz, vezes = max(contagem.items(), key=lambda par: par[1])

    return f"{raiz}." if vezes * 2 >= len(validos) else ""


def _curto(modulo: str, prefixo: str) -> str:
    return modulo[len(prefixo) :] if prefixo and modulo.startswith(prefixo) else modulo


def _is_test(path: str) -> bool:
    nome = path.rsplit("/", 1)[-1]

    return (
        nome.startswith("test_")
        or nome.endswith("_test.py")
        or nome == "conftest.py"
        or "/tests/" in f"/{path}"
    )


def _dirname(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else "."


def _top_level(entry: FileEntry) -> list[str]:
    """Nomes de topo: funções/classes primeiro, depois as constantes do módulo.

    Métodos e aninhadas ficam para `read_symbol`. As constantes vêm no fim para
    não empurrar as funções para fora do teto por arquivo — mas aparecem, porque
    um módulo de dados (`TOOL_SPECS`, `TOOL_NAMES`) só é localizável por elas.
    """
    de_topo = [
        simbolo
        for simbolo in entry.symbols
        if not simbolo.parent and show_in_map(simbolo)
    ]
    ordenados = sorted(
        de_topo, key=lambda item: (item.kind == "constant", item.start)
    )

    return [simbolo.name for simbolo in ordenados]


def _escopo(entries: list[FileEntry], prefixo: str | None) -> list[FileEntry]:
    if not prefixo or prefixo.strip() in (".", "./", ""):
        return list(entries)

    alvo = prefixo.replace("\\", "/").strip("/")
    alvo = alvo[2:] if alvo.startswith("./") else alvo

    return [
        entrada
        for entrada in entries
        if entrada.path == alvo or entrada.path.startswith(alvo + "/")
    ]


class _Escrita:
    """Anexa blocos respeitando um orçamento de caracteres."""

    def __init__(self, orcamento: int) -> None:
        self.orcamento = orcamento
        self.usados = 0
        self.partes: list[str] = []

    @property
    def restante(self) -> int:
        return self.orcamento - self.usados

    def cabe(self, bloco: str, limite: int | None = None) -> bool:
        teto = self.orcamento if limite is None else limite

        return self.usados + len(bloco) + 1 <= teto

    def add(self, bloco: str, limite: int | None = None) -> bool:
        if not self.cabe(bloco, limite):
            return False

        self.partes.append(bloco)
        self.usados += len(bloco) + 1

        return True

    def add_linhas(self, linhas: list[str], limite: int) -> list[str]:
        """Anexa as linhas que couberem (como um bloco); devolve o que sobrou."""
        aceitas: list[str] = []
        total = 0

        for indice, linha in enumerate(linhas):
            if self.usados + total + len(linha) + 1 > limite:
                if aceitas:
                    self.partes.append("\n".join(aceitas))
                    self.usados += total

                return linhas[indice:]

            aceitas.append(linha)
            total += len(linha) + 1

        if aceitas:
            self.partes.append("\n".join(aceitas))
            self.usados += total

        return []


def _secao_modulos(
    escritor: _Escrita, entradas: list[FileEntry], limite: int
) -> bool:
    """Lista pastas/arquivos com os símbolos de topo. True se cortou algo."""
    pastas: dict[str, list[FileEntry]] = defaultdict(list)

    for entrada in entradas:
        pastas[_dirname(entrada.path)].append(entrada)

    linhas = ["MÓDULOS"]
    cortou = False

    for pasta in sorted(pastas):
        arquivos = sorted(pastas[pasta], key=lambda item: item.path)
        simbolos = sum(len(item.symbols) for item in arquivos)

        linhas.append(
            f"{pasta}/  ({len(arquivos)} arquivo(s), {simbolos} símbolo(s))"
        )

        for entrada in arquivos:
            nome = entrada.path.rsplit("/", 1)[-1]

            if entrada.error:
                linhas.append(f"  {nome}: (erro: {entrada.error})")
                continue

            nomes = _top_level(entrada)
            mostrados = nomes[:MAX_SYMBOLS_PER_FILE]
            resto = len(nomes) - len(mostrados)
            texto = ", ".join(mostrados) or "(sem defs)"
            linhas.append(f"  {nome}: {texto}" + (f" (+{resto})" if resto else ""))

    sobrou = escritor.add_linhas(linhas, limite)

    if sobrou:
        cortou = True
        escritor.add(
            f"… (mapa cortado: {len(sobrou)} linha(s) fora do orçamento — "
            "use path='subpasta' para focar)",
            limite + 200,
        )

    return cortou


def _secao_imports(
    index: ProjectIndex, escritor: _Escrita, entradas: list[FileEntry], limite: int
) -> None:
    arestas: list[str] = []
    modulos = [entrada.module for entrada in entradas]
    prefixo = _prefixo_dominante(modulos)

    for entrada in sorted(entradas, key=lambda item: item.path):
        if not entrada.module:
            continue

        destinos = index.local_imports(entrada)

        if destinos:
            resto = len(destinos) - MAX_IMPORT_TARGETS
            texto = ", ".join(
                _curto(modulo, prefixo) for modulo in destinos[:MAX_IMPORT_TARGETS]
            )
            arestas.append(
                f"{_curto(entrada.module, prefixo)} -> {texto}"
                + (f" (+{resto})" if resto > 0 else "")
            )

    if not arestas:
        return

    cabeca = "IMPORTS LOCAIS (quem importa quem)"
    if prefixo:
        cabeca += f" — nomes relativos a `{prefixo}`"

    linhas = [cabeca] + arestas[:MAX_IMPORT_LINES]

    if len(arestas) > MAX_IMPORT_LINES:
        linhas.append(f"… (+{len(arestas) - MAX_IMPORT_LINES} módulo(s))")

    antes = len(escritor.partes)
    sobrou = escritor.add_linhas(linhas, limite)

    if sobrou:
        if len(escritor.partes) == antes:
            # nada da seção coube: melhor dizer isso do que deixar um título solto
            escritor.partes.append("IMPORTS LOCAIS: cortados pelo orçamento")
        else:
            escritor.add("… (grafo de imports cortado pelo orçamento)", limite + 200)


def _rodape(
    entradas_teste: list[FileEntry],
    entradas: list[FileEntry],
    escritor: _Escrita,
) -> None:
    linhas: list[str] = []

    executaveis = sorted(
        entrada.path for entrada in entradas if entrada.is_entry and not _is_test(entrada.path)
    )

    if executaveis:
        resto = len(executaveis) - 8
        linhas.append(
            'ENTRADAS (`python <arquivo>`): '
            + ", ".join(executaveis[:8])
            + (f" (+{resto})" if resto > 0 else "")
        )
    else:
        linhas.append('ENTRADAS: nenhuma com `if __name__ == "__main__"`.')

    if entradas_teste:
        pastas = sorted({_dirname(item.path) for item in entradas_teste})
        resto = len(entradas_teste) - 6
        linhas.append(
            f"TESTES: {len(entradas_teste)} em {', '.join(pastas[:3])} — "
            + ", ".join(
                item.path.rsplit("/", 1)[-1]
                for item in sorted(entradas_teste, key=lambda e: e.path)[:6]
            )
            + (f" (+{resto})" if resto > 0 else "")
        )

    linhas.append(
        "PRÓXIMO PASSO: search_symbols(pattern) p/ achar; "
        "read_symbol(name) p/ ler a função com as dependências."
    )

    for linha in linhas:
        if not escritor.add(linha):
            escritor.partes.append("(rodapé omitido: orçamento esgotado)")
            break


def project_map_text(
    index: ProjectIndex,
    *,
    path: str | None = None,
    max_chars: int = DEFAULT_MAP_CHARS,
) -> str:
    """Mapa do projeto (ou de uma subpasta dele), com orçamento de caracteres."""
    orcamento = max(800, int(max_chars))
    entradas = _escopo(index.entries(), path)

    if not entradas:
        return (
            f"Nenhum arquivo .py indexado em {path!r}. "
            f"Total indexado: {len(index.entries())} arquivos."
        )

    total_simbolos = sum(len(entrada.symbols) for entrada in entradas)
    quebrados = [entrada for entrada in entradas if entrada.error]

    escritor = _Escrita(orcamento)

    titulo = f"PROJETO: {len(entradas)} arquivo(s) .py, {total_simbolos} símbolo(s)"

    if path:
        titulo += f" (escopo: {path})"

    if quebrados:
        titulo += f", {len(quebrados)} com erro de sintaxe"

    escritor.add(titulo)

    de_teste = [entrada for entrada in entradas if _is_test(entrada.path)]
    de_codigo = [entrada for entrada in entradas if not _is_test(entrada.path)]

    # Testes não entram na listagem de símbolos (só no rodapé): um projeto com
    # 400 testes encheria o mapa de nomes de teste sem dizer nada de útil.
    limite_modulos = int(orcamento * FATIA_MODULOS)
    _secao_modulos(escritor, de_codigo or entradas, limite_modulos)

    limite_imports = max(
        limite_modulos + 200, orcamento - RESERVA_RODAPE
    )
    _secao_imports(index, escritor, de_codigo or entradas, limite_imports)

    _rodape(de_teste, entradas, escritor)

    return "\n\n".join(escritor.partes)
