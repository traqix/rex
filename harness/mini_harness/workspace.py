"""Operações de arquivo restritas ao workspace do projeto."""

from __future__ import annotations

import fnmatch
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Sequence

# Pastas ignoradas na listagem (ruído de ferramentas).
IGNORED_NAMES = frozenset(
    {".git", "__pycache__", "node_modules", ".venv", "venv", ".mini-harness"}
)

# Tetos das ferramentas de leitura/busca (o resto vira aviso, não contexto).
MAX_LIST_ENTRIES = 400
MAX_SEARCH_RESULTS = 60
MAX_LINE_CHARS = 220
MAX_READ_FILES = 12

# Teto de caracteres de UMA resposta de ferramenta de leitura/busca. O agente
# corta em `HARNESS_MAX_TOOL_CHARS` — mas aí o corte é cego: o modelo recebe o
# começo e não vê nem o aviso nem o resto, e gasta outra volta para pedir de
# novo. Parar aqui, com aviso explícito, devolve uma resposta útil (completa no
# que veio) na primeira tentativa.
#
# 16.000 = cabe um arquivo Python de ~400 linhas num resultado só. Com 8.000 um
# módulo desse tamanho nunca cabia: o modelo lia em janelas e, a cada leitura,
# a compactação expulsava a anterior (num turno real: 133 leituras do mesmo
# arquivo, 97% de linhas repetidas).
MAX_RESULT_CHARS = 16_000
MAX_CACHED_TEXT_CHARS = 16 * 1024 * 1024
MAX_CACHED_TEXT_FILES = 64


class WorkspaceError(RuntimeError):
    """Falha prevista em uma operação de arquivo.

    A mensagem é escrita para ser devolvida ao modelo como resultado da
    ferramenta, por isso é curta e objetiva.
    """


class Workspace:
    """Raiz do projeto e operações de arquivo confinadas a ela."""

    def __init__(
        self,
        root: str | Path,
        *,
        max_read_bytes: int = 500_000,
        max_write_bytes: int = 500_000,
        max_result_chars: int = MAX_RESULT_CHARS,
    ) -> None:
        self.root = Path(root).resolve()
        self.max_read_bytes = int(max_read_bytes)
        self.max_write_bytes = int(max_write_bytes)
        # Teto de chars de uma resposta de leitura/busca (ver MAX_RESULT_CHARS).
        self.max_result_chars = int(max_result_chars)
        self._text_cache: OrderedDict[Path, tuple[tuple[int, int, int], str]] = OrderedDict()
        self._text_cache_chars = 0
        self._text_cache_lock = threading.RLock()
        self._file_generations: dict[Path, int] = {}
        self._change_listeners: list[Callable[[Path], None]] = []

    def add_change_listener(self, callback: Callable[[Path], None]) -> None:
        """Register an in-process observer for successful file writes."""
        if callback not in self._change_listeners:
            self._change_listeners.append(callback)

    def _read_text(self, file: Path) -> str:
        """Read one UTF-8 snapshot, reusing it across range reads and searches."""
        file = file.resolve()
        stat = file.stat()
        signature = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        with self._text_cache_lock:
            cached = self._text_cache.get(file)
            if cached is not None and cached[0] == signature:
                self._text_cache.move_to_end(file)
                return cached[1]
            if cached is not None:
                self._text_cache_chars -= len(cached[1])
                del self._text_cache[file]

            content = file.read_text(encoding="utf-8")
            after = file.stat()
            if (after.st_mtime_ns, after.st_ctime_ns, after.st_size) != signature:
                return content
            if len(content) <= MAX_CACHED_TEXT_CHARS:
                self._text_cache[file] = (signature, content)
                self._text_cache_chars += len(content)
                while self._text_cache and (
                    self._text_cache_chars > MAX_CACHED_TEXT_CHARS
                    or len(self._text_cache) > MAX_CACHED_TEXT_FILES
                ):
                    _, (_, evicted) = self._text_cache.popitem(last=False)
                    self._text_cache_chars -= len(evicted)
            return content

    def _invalidate_text(self, file: Path) -> None:
        with self._text_cache_lock:
            key = file.resolve()
            self._file_generations[key] = self._file_generations.get(key, 0) + 1
            cached = self._text_cache.pop(key, None)
            if cached is not None:
                self._text_cache_chars -= len(cached[1])
        for callback in tuple(self._change_listeners):
            try:
                callback(file.resolve())
            except Exception:
                # Cache/index observers must never turn a successful write
                # into a failed tool operation.
                continue

    # ------------------------------------------------------------------
    # Caminhos
    # ------------------------------------------------------------------

    def resolve(self, relative: str | Path = ".") -> Path:
        """Resolve `relative` dentro da raiz, bloqueando escapes."""
        try:
            target = (self.root / relative).resolve()
        except OSError as exc:  # caminho inválido para o sistema
            raise WorkspaceError(f"Caminho inválido: {relative} ({exc})") from None

        try:
            target.relative_to(self.root)
        except ValueError:
            raise WorkspaceError(
                f"Acesso fora do workspace bloqueado: {relative}"
            ) from None

        return target

    def relative(self, path: Path) -> str:
        """Caminho relativo à raiz, sempre com barras normais."""
        return path.relative_to(self.root).as_posix()

    def file_version(self, path: str | Path) -> tuple[int, int, int, int] | None:
        """Return the metadata signature used to invalidate read coverage."""
        try:
            stat = self.resolve(path).stat()
        except (OSError, WorkspaceError):
            return None
        with self._text_cache_lock:
            generation = self._file_generations.get(self.resolve(path), 0)
        return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, generation

    def read_text_snapshot(self, path: str | Path) -> str:
        """Read a workspace text file through the shared versioned cache."""
        return self._read_text(self.resolve(path))

    # ------------------------------------------------------------------
    # Ferramentas
    # ------------------------------------------------------------------

    def list_files(
        self,
        path: str = ".",
        recursive: bool = False,
        pattern: str | None = None,
    ) -> str:
        """Lista um diretório; `recursive`/`pattern` evitam N chamadas de shell.

        Sem `recursive`, o formato é o de sempre (`DIR x` / `FILE y`). Com
        `recursive=True`, devolve `FILE <caminho relativo>` (filtrável por
        `pattern`, no estilo do glob: `*.py`, `test_*`).
        """
        folder = self.resolve(path)

        if not folder.is_dir():
            raise WorkspaceError(f"Diretório não encontrado: {path}")

        if not recursive:
            entries: list[str] = []
            for item in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
                if item.name in IGNORED_NAMES:
                    continue
                if pattern and not fnmatch.fnmatch(item.name.lower(), pattern.lower()):
                    continue
                kind = "DIR " if item.is_dir() else "FILE"
                entries.append(f"{kind} {item.name}")

            return "\n".join(entries) or "Diretório vazio."

        achados: list[str] = []

        for item in sorted(folder.rglob("*")):
            if not item.is_file():
                continue

            if IGNORED_NAMES & set(item.parts):
                continue

            if pattern and not fnmatch.fnmatch(item.name.lower(), pattern.lower()):
                continue

            achados.append(f"FILE {self.relative(item)}")

            if len(achados) >= MAX_LIST_ENTRIES:
                achados.append(
                    f"… (mostrando {MAX_LIST_ENTRIES} arquivos; use pattern "
                    "ou uma subpasta para refinar)"
                )
                break

        return "\n".join(achados) or "Nenhum arquivo encontrado."

    def read_file(
        self,
        path: str,
        offset: int | None = None,
        limit: int | None = None,
        max_chars: int | None = None,
    ) -> str:
        """Lê o arquivo inteiro ou uma faixa de linhas (1-based).

        O corte é decidido por TAMANHO (chars), não por número de linhas:
        - arquivo curto (sem `offset`/`limit`) volta cru, sem numeração;
        - arquivo que não cabe no orçamento volta numerado e cortado no ponto
          exato em que o orçamento acaba, dizendo o `offset` que continua — o
          modelo nunca recebe um corte cego.
        `limit` é apenas um teto de linhas; o orçamento manda.
        `max_chars` reduz o orçamento desta chamada (usado por `read_files`
        para dividir o mesmo teto entre vários arquivos).
        """
        file = self.resolve(path)

        if not file.is_file():
            raise WorkspaceError(f"Arquivo não encontrado: {path}")

        if file.stat().st_size > self.max_read_bytes:
            raise WorkspaceError(
                f"Arquivo excede o limite de leitura de {self.max_read_bytes} bytes."
            )

        try:
            text = self._read_text(file)
        except UnicodeDecodeError:
            raise WorkspaceError(
                "Arquivo não é texto UTF-8 ou contém dados binários."
            ) from None

        if offset is not None and int(offset) < 1:
            raise WorkspaceError(f"offset precisa ser >= 1 (recebido: {offset}).")
        if limit is not None and int(limit) < 1:
            raise WorkspaceError(f"limit precisa ser >= 1 (recebido: {limit}).")

        orcamento = (
            self.max_result_chars if max_chars is None else max(1, int(max_chars))
        )

        # Arquivo curto e sem faixa pedida: devolve cru (compatível com antes).
        if offset is None and limit is None and len(text) <= orcamento:
            return text

        lines = text.splitlines()
        total = len(lines)

        if total == 0:
            raise WorkspaceError(f"Arquivo vazio: {path} (0 linhas).")

        inicio = max(1, int(offset or 1))

        if inicio > total:
            raise WorkspaceError(
                f"offset {inicio} passa do fim do arquivo ({total} linhas)."
            )

        fim_pedido = (
            total if limit is None else min(total, inicio + int(limit) - 1)
        )

        # Monta linha a linha e para quando o orçamento de chars acaba;
        # sempre devolve ao menos uma linha.
        corpo_linhas: list[str] = []
        usado = 0
        final = inicio - 1

        for numero in range(inicio, fim_pedido + 1):
            linha = lines[numero - 1]
            extra = len(linha) - MAX_LINE_CHARS
            texto_linha = linha[:MAX_LINE_CHARS]
            if extra > 0:
                texto_linha += f" … (+{extra} chars nesta linha)"
            item = f"{numero}: {texto_linha}"
            custo = len(item) + 1
            if corpo_linhas and usado + custo > orcamento:
                break
            corpo_linhas.append(item)
            usado += custo
            final = numero

        cabecalho = f"[{self.relative(file)}: linhas {inicio}-{final} de {total}]"
        corpo = "\n".join(corpo_linhas)

        if final < total:
            cauda = (
                f"\n… continua; use offset={final + 1} para seguir "
                f"({total - final} linhas restantes)."
            )
        else:
            cauda = "\n(fim do arquivo)"

        return f"{cabecalho}\n{corpo}{cauda}"

    def search_text(
        self,
        pattern: str,
        path: str = ".",
        max_results: int = MAX_SEARCH_RESULTS,
        ignore_case: bool = True,
        context: int = 0,
    ) -> str:
        """Busca um texto/regex dentro de um arquivo ou de uma pasta.

        Substituto direto de `Select-String`/`findstr`: uma chamada em vez de
        uma por arquivo. Devolve `caminho:linha: texto`; com `context=N`
        inclui N linhas antes e depois de cada ocorrência (o que economiza as
        leituras de acompanhamento).
        """
        if not pattern:
            raise WorkspaceError("pattern não pode ser vazio.")

        try:
            regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as exc:
            raise WorkspaceError(f"Regex inválida: {exc}") from None

        alvo = self.resolve(path)
        limite = max(1, int(max_results or MAX_SEARCH_RESULTS))
        volta = max(0, int(context or 0))

        if alvo.is_file():
            arquivos = [alvo]
        elif alvo.is_dir():
            arquivos = [
                item
                for item in sorted(alvo.rglob("*"))
                if item.is_file() and not (IGNORED_NAMES & set(item.parts))
            ]
        else:
            raise WorkspaceError(f"Caminho não encontrado: {path}")

        achados: list[str] = []
        usados = 0

        for arquivo in arquivos:
            try:
                if arquivo.stat().st_size > self.max_read_bytes:
                    continue
                conteudo = self._read_text(arquivo)
            except (OSError, UnicodeDecodeError):
                continue  # binário/ilegível: segue

            linhas = conteudo.splitlines()
            relativo = self.relative(arquivo)

            for indice, linha in enumerate(linhas):
                if not regex.search(linha):
                    continue

                if volta:
                    inicio = max(0, indice - volta)
                    fim = min(len(linhas), indice + volta + 1)
                    bloco = [
                        f"{relativo}:{numero + 1}: "
                        f"{'→ ' if numero == indice else '  '}"
                        f"{linhas[numero].strip()[:MAX_LINE_CHARS]}"
                        for numero in range(inicio, fim)
                    ]
                    achados.append("\n".join(bloco))
                else:
                    achados.append(
                        f"{relativo}:{indice + 1}: {linha.strip()[:MAX_LINE_CHARS]}"
                    )

                usados += len(achados[-1]) + 1

                if len(achados) >= limite:
                    achados.append(
                        f"… (mostrando {limite} ocorrências; refine o pattern "
                        "ou passe uma subpasta)"
                    )
                    return "\n".join(achados)

                if usados >= self.max_result_chars:
                    achados.append(
                        f"… (parei em {len(achados)} ocorrências: a resposta "
                        f"passaria de {self.max_result_chars} caracteres; refine "
                        "o pattern, use context menor ou uma subpasta)"
                    )
                    return "\n".join(achados)

        return "\n".join(achados) or f"Nenhuma ocorrência de {pattern!r} em {path}."

    def read_files(
        self,
        paths: Sequence[str],
        limit: int | None = 120,
        max_chars: int | None = None,
    ) -> str:
        """Lê vários arquivos numa chamada só (agrupa o que seriam N idas).

        Cada arquivo vem com cabeçalho `=== caminho ===`; `limit` é o teto de
        linhas por arquivo (None = inteiro). Arquivo que falha não derruba os
        outros: o erro dele aparece no lugar do conteúdo.

        `max_chars` (padrão: `max_result_chars`) é o orçamento TOTAL da
        resposta, DIVIDIDO entre os arquivos ainda não lidos: cada um recebe
        uma fatia justa e é truncado (com o `offset` para continuar) em vez de
        o primeiro consumir tudo e os outros sumirem. Assim, ler 3 arquivos de
        300 linhas devolve 3 começos úteis — não 1 arquivo inteiro e 2
        descartados. Como rede de segurança, se nem com a fatia o bloco couber
        no que resta, os arquivos seguintes não são lidos e a resposta diz
        quantos ficaram de fora.
        """
        alvos = [str(item) for item in (paths or []) if str(item).strip()]

        if not alvos:
            raise WorkspaceError("paths não pode ser vazio.")

        orcamento = self.max_result_chars if max_chars is None else int(max_chars)
        blocos: list[str] = []
        usados = 0
        lidos = 0

        # Reserva por arquivo para `=== caminho ===`, cabeçalho de faixa e
        # rodapé de continuação: sem isso a fatia justa estouraria por pouco.
        alvos_lidos = alvos[:MAX_READ_FILES]

        for caminho in alvos_lidos:
            restantes_agora = max(1, len(alvos_lidos) - lidos)
            disponivel = max(1, orcamento - usados)
            overhead = 120 + len(caminho)
            fatia = max(1, disponivel // restantes_agora - overhead)

            try:
                conteudo = self.read_file(caminho, limit=limit, max_chars=fatia)
            except WorkspaceError as exc:
                conteudo = f"(não lido: {exc})"

            bloco = f"=== {caminho} ===\n{conteudo}"

            if blocos and orcamento > 0 and usados + len(bloco) > orcamento:
                restantes = alvos[lidos:]
                blocos.append(
                    f"… ({len(restantes)} arquivo(s) não lidos: a resposta "
                    f"passaria de {orcamento} caracteres — chame read_files de "
                    "novo com menos caminhos ou limit menor)"
                )
                break

            blocos.append(bloco)
            usados += len(bloco) + 2
            lidos += 1

        if len(alvos) > MAX_READ_FILES:
            blocos.append(
                f"… ({len(alvos) - MAX_READ_FILES} caminhos ignorados; "
                f"máximo {MAX_READ_FILES} por chamada)"
            )

        return "\n\n".join(blocos)

    def write_file(self, path: str, content: str) -> str:
        file = self.resolve(path)

        if file.exists() and not file.is_file():
            raise WorkspaceError("O destino existe e não é um arquivo.")

        if len(content.encode("utf-8")) > self.max_write_bytes:
            raise WorkspaceError(
                f"Arquivo excede o limite de escrita de {self.max_write_bytes} bytes."
            )

        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
        self._invalidate_text(file)

        return f"Arquivo salvo: {self.relative(file)}"

    def edit_file(self, path: str, old_text: str, new_text: str) -> str:
        file = self.resolve(path)

        if not file.is_file():
            raise WorkspaceError(f"Arquivo não encontrado: {path}")

        if not old_text:
            raise WorkspaceError("old_text não pode ser vazio.")

        if file.stat().st_size > self.max_read_bytes:
            raise WorkspaceError("Arquivo excede o limite de edição.")

        content = self._read_text(file)
        occurrences = content.count(old_text)

        if occurrences == 0:
            raise WorkspaceError(
                "Texto original não encontrado. Nenhuma alteração feita."
            )

        if occurrences > 1:
            raise WorkspaceError(
                f"Texto encontrado {occurrences} vezes. "
                "Use um trecho mais específico."
            )

        updated = content.replace(old_text, new_text, 1)

        if len(updated.encode("utf-8")) > self.max_write_bytes:
            raise WorkspaceError(
                f"Resultado excede o limite de escrita de {self.max_write_bytes} bytes."
            )

        file.write_text(updated, encoding="utf-8")
        self._invalidate_text(file)

        return f"Arquivo editado: {self.relative(file)}"

    def exists(self, path: str | Path) -> bool:
        """Indica se o caminho existe dentro do workspace."""
        return self.resolve(path).exists()
