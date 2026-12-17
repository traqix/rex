"""Symbol lookup and call-resolution operations for ProjectIndex."""

from __future__ import annotations

import re

from ..symbols import EXACT, LIKELY, SYMBOL_KINDS, UNRESOLVED, Symbol
from .model import FileEntry


class IndexLookupMixin:
    def symbols(self) -> list[Symbol]:
        with self._lock:
            return [
                simbolo
                for entrada in self._files.values()
                for simbolo in entrada.symbols
            ]

    def entries(self) -> list[FileEntry]:
        with self._lock:
            return list(self._files.values())

    def module_path(self, modulo: str) -> str | None:
        """Caminho do arquivo que define o módulo (None se for externo)."""
        return self._modules.get(modulo)

    def local_imports(self, entry: FileEntry) -> list[str]:
        """Módulos DO PROJETO que este arquivo importa (ordem estável)."""
        achados: list[str] = []

        for destino in entry.imports.values():
            modulo, _, nome = destino.partition("|")

            candidatos = [modulo]

            if nome:
                candidatos.append(f"{modulo}.{nome}" if modulo else nome)

            for candidato in candidatos:
                caminho = self._modules.get(candidato)

                if caminho is None or caminho == entry.path:
                    continue

                if candidato not in achados:
                    achados.append(candidato)

        return sorted(achados)

    def broken(self) -> list[FileEntry]:
        """Arquivos que não puderam ser indexados (sintaxe ilegível etc.)."""
        return [entrada for entrada in self._files.values() if entrada.error]

    def stats(self) -> dict[str, int]:
        return {
            "arquivos": len(self._files),
            "arquivos_com_erro": len(self.broken()),
            "simbolos": sum(len(entrada.symbols) for entrada in self._files.values()),
            "funcoes": sum(
                1
                for simbolo in self.symbols()
                if simbolo.kind in ("function", "method")
            ),
            "classes": sum(1 for s in self.symbols() if s.kind == "class"),
            "constantes": sum(1 for s in self.symbols() if s.kind == "constant"),
            "directories_scanned": self.directories_scanned,
            "traversal_truncated": int(self.traversal_truncated),
        }

    def find(
        self,
        query: str,
        *,
        kind: str | None = None,
        regex: bool = False,
        limit: int = 40,
    ) -> list[Symbol]:
        """Busca por nome/qualname (texto ou regex), do mais provável ao menos.

        `query` vazio devolve os símbolos maiores do projeto (um mapa rápido).
        """
        texto = (query or "").strip()
        alvo_kind = (kind or "").strip().lower() or None

        if alvo_kind and alvo_kind not in SYMBOL_KINDS and alvo_kind != "any":
            alvo_kind = None

        candidatos: list[tuple[int, Symbol]] = []
        padrao = None

        if texto:
            try:
                padrao = re.compile(
                    texto if regex else re.escape(texto), re.IGNORECASE
                )
            except re.error as exc:
                raise ValueError(f"Regex inválida: {exc}") from None

        for simbolo in self.symbols():
            if alvo_kind and alvo_kind != "any" and simbolo.kind != alvo_kind:
                continue

            if padrao is None:
                candidatos.append((0, simbolo))
                continue

            alvo = padrao.search(simbolo.name)

            if alvo is None:
                if not padrao.search(simbolo.qualname):
                    continue

                candidatos.append((3, simbolo))
                continue

            nome = simbolo.name.lower()
            consulta = texto.lower()

            if nome == consulta:
                candidatos.append((0, simbolo))
            elif nome.startswith(consulta):
                candidatos.append((1, simbolo))
            else:
                candidatos.append((2, simbolo))

        candidatos.sort(key=lambda par: (par[0], par[1].path, par[1].start))

        return [simbolo for _, simbolo in candidatos[: max(1, limit)]]

    def get(self, query: str) -> list[Symbol]:
        with self._lock:
            return self._get_locked(query)

    def _get_locked(self, query: str) -> list[Symbol]:
        """Resolve um nome: `símbolo`, `Classe.metodo` ou `arquivo.py:símbolo`."""
        texto = (query or "").strip()

        if not texto:
            return []

        if ":" in texto:
            arquivo, _, nome = texto.partition(":")
            caminho = arquivo.replace("\\", "/").lstrip("./")
            return [
                simbolo
                for simbolo in self._by_name.get(nome.strip(), [])
                if simbolo.path == caminho or simbolo.path.endswith("/" + caminho)
            ]

        if "." in texto:
            alvo = texto.lower()

            return [
                simbolo
                for simbolo in self.symbols()
                if simbolo.qualname.lower() == alvo
                or simbolo.qualname.lower().endswith("." + alvo)
            ]

        return list(self._by_name.get(texto, []))

    def nested_of(self, symbol: Symbol) -> list[Symbol]:
        """Funções/classes declaradas DENTRO deste símbolo (pela faixa de linhas)."""
        return [
            outro
            for outro in self.symbols()
            if outro.path == symbol.path
            and outro.qualname != symbol.qualname
            and symbol.start <= outro.start
            and outro.end <= symbol.end
        ]

    def _symbols_in(self, path: str) -> list[Symbol]:
        entrada = self._files.get(path)

        return entrada.symbols if entrada is not None else []

    def _enclosing_class(self, symbol: Symbol) -> str:
        """`Classe` dona do método (\"\" se o símbolo não é método)."""
        atual = symbol.qualname

        while "." in atual:
            atual = atual.rsplit(".", 1)[0]
            dono = self._by_qualname.get(atual)

            if dono is not None and dono.kind == "class":
                return atual

        return ""

    def _import_target(self, symbol: Symbol, receptor: str, nome: str) -> Symbol | None:
        """`receptor.nome(...)` onde `receptor` é um import do arquivo."""
        entrada = self._files.get(symbol.path)

        if entrada is None:
            return None

        destino = entrada.imports.get(receptor)

        if not destino:
            return None

        modulo, _, importado = destino.partition("|")
        caminho = self._modules.get(modulo)

        if caminho is not None:
            simbolos = self._symbols_in(caminho)

            # `import mod` -> mod.funcao()
            if not importado:
                for outro in simbolos:
                    if outro.name == nome:
                        return outro

            # `from mod import funcao` (o próprio nome importado)
            elif importado == nome:
                for outro in simbolos:
                    if outro.name == nome:
                        return outro

            # `from mod import Classe` -> Classe.metodo()
            for outro in simbolos:
                if outro.qualname == f"{importado}.{nome}":
                    return outro

        if importado:
            # `from pkg import submod` -> submod.funcao()
            submódulo = self._modules.get(
                f"{modulo}.{importado}" if modulo else importado
            )

            if submódulo is not None:
                for outro in self._symbols_in(submódulo):
                    if outro.name == nome:
                        return outro

        return None

    def resolve_call(self, symbol: Symbol, chamada: str) -> tuple[Symbol | None, str]:
        """Quem é `chamada` feita dentro de `symbol`, com grau de confiança.

        As regras são deliberadamente conservadoras: um grafo de chamadas feito
        por AST não sabe o tipo do receptor, e resolver `obj.append()` para um
        `append` qualquer do projeto encheria o contexto de código irrelevante —
        que é exatamente o desperdício que este índice existe para evitar.
        """
        texto = (chamada or "").strip()

        if not texto:
            return None, UNRESOLVED

        # `.nome` = método em receptor desconhecido: não dá para saber qual.
        if texto.startswith("."):
            return None, UNRESOLVED

        if "." in texto:
            receptor, _, nome = texto.rpartition(".")

            if receptor.rsplit(".", 1)[-1] in ("self", "cls"):
                classe = self._enclosing_class(symbol)

                if classe:
                    alvo = self._by_qualname.get(f"{classe}.{nome}")

                    if alvo is not None:
                        return alvo, EXACT

                return None, UNRESOLVED

            alvo = self._import_target(symbol, receptor, nome)

            if alvo is not None:
                return alvo, EXACT

            return None, UNRESOLVED

        # 1) função/ classe aninhada do próprio símbolo
        for outro in self.nested_of(symbol):
            if outro.name == texto:
                return outro, EXACT

        # 2) outro símbolo no mesmo arquivo
        for outro in self._symbols_in(symbol.path):
            if outro.name == texto and outro.qualname != symbol.qualname:
                return outro, EXACT

        # 3) nome importado neste arquivo
        alvo = self._import_target(symbol, texto, texto)

        if alvo is not None:
            return alvo, EXACT

        # 4) nome único no projeto inteiro (palpite estrutural, não certeza)
        candidatos = self._by_name.get(texto) or []

        if len(candidatos) == 1:
            return candidatos[0], LIKELY

        return None, UNRESOLVED

    def references(self, symbol: Symbol, *, limit: int = 12) -> list[Symbol]:
        """Símbolos que chamam `symbol` (casamento por nome: relação LIKELY)."""
        achados: list[Symbol] = []

        for entrada in self._files.values():
            for outro in entrada.symbols:
                if outro.qualname == symbol.qualname and outro.path == symbol.path:
                    continue

                if symbol.name in outro.call_names:
                    achados.append(outro)

                    if len(achados) >= limit:
                        return achados

        return achados

    def source(self, symbol: Symbol) -> str:
        """Código-fonte do símbolo (as linhas dele no arquivo)."""
        caminho = self.root / symbol.path

        try:
            texto = (
                self._source_reader(caminho)
                if self._source_reader is not None
                else caminho.read_text(encoding="utf-8")
            )
            linhas = texto.splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            return f"(não foi possível ler {symbol.path}: {exc})"

        inicio = max(1, symbol.start)
        fim = min(len(linhas), symbol.end)

        return "\n".join(linhas[inicio - 1 : fim])
