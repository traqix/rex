"""Agent context/cache helpers."""

from __future__ import annotations

from .constants import *

import re
from typing import Any


from typing import Any
from ..workspace import WorkspaceError


def _coverage_key(path: str) -> str:
    """Mesma normalização de `AgentReadMixin._coverage_path`."""
    normalized = str(path or "").replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.casefold()


def drop_evicted(
    coverage: dict[str, list[tuple[int, int]]],
    path: str,
    start: int,
    end: int,
) -> bool:
    """Remove da cobertura a faixa que saiu do contexto (resultado compactado).

    Sem isso a cobertura continuava dizendo "esse trecho já foi entregue e
    ainda está visível" depois de a compactação trocar o resultado por um stub:
    o modelo era barrado ao pedir de volta um trecho que ele já não tinha.
    Devolve True quando a cobertura mudou.
    """
    key = _coverage_key(path)
    antigas = coverage.get(key)

    if not antigas:
        return False

    restantes: list[tuple[int, int]] = []
    mudou = False

    for old_start, old_end in antigas:
        if old_end < start or old_start > end:
            restantes.append((old_start, old_end))
            continue

        mudou = True

        if old_start < start:
            restantes.append((old_start, start - 1))

        if old_end > end:
            restantes.append((end + 1, old_end))

    if not mudou:
        return False

    if restantes:
        coverage[key] = restantes
    else:
        coverage.pop(key, None)

    return True


class AgentContextMixin:
    def _live_tool_results(self) -> int:
        """Quantos resultados de ferramenta ainda estão inteiros no contexto."""
        return sum(
            1
            for message in self.messages
            if message.get("role") == "tool"
            and not str(message.get("content") or "").startswith(STUB_PREFIX)
        )

    def _context_chars(self) -> int:
        """Tamanho do contexto do TURNO (fora o prompt de sistema e o histórico).

        Só conta o que a compactação controla: as mensagens criadas desde a
        última mensagem do usuário. Se o histórico do chat entrasse na conta,
        uma conversa longa (perto de `HARNESS_HISTORY_LIMIT`) estouraria o
        orçamento em toda iteração — e a compactação passaria a apagar
        resultado de ferramenta que o modelo acabou de receber.

        Stub NÃO conta. O stub é o aviso de que um resultado já foi embora; ele
        fica na lista de mensagens para sempre (a mensagem não é removida) e
        custa ~260 chars cada. Contando-o, o orçamento era consumido pelo
        registro do que se perdeu, não pelo conteúdo: no log real, na volta 99
        os 193 stubs já somavam 40.144 chars — o orçamento inteiro — e a janela
        colapsava para o último resultado, o que garantia a releitura seguinte.
        """
        total = 0

        for message in self.messages[self._turn_start :]:
            content = message.get("content")
            if isinstance(content, str) and not content.startswith(STUB_PREFIX):
                total += len(content)

            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                total += len(str(function.get("arguments") or ""))

        return total

    def _result_source_versions(
        self, name: str, arguments: dict[str, Any], content: str
    ) -> dict[str, tuple[str, tuple[int, ...]]] | None:
        """Return file versions that make a cached tool result valid."""
        paths: set[str] = set()
        if name == "read_file":
            if arguments.get("path"):
                paths.add(str(arguments["path"]))
        elif name == "read_files":
            paths.update(str(path) for path in arguments.get("paths", []) if path)
        elif name == "search_text":
            target = str(arguments.get("path") or ".")
            try:
                resolved = self.toolbox.workspace.resolve(target)
            except WorkspaceError:
                return None
            if not resolved.is_file():
                return None
            paths.add(self.toolbox.workspace.relative(resolved))
        elif name in {"read_symbol", "inspect_code"}:
            paths.update(
                match.group(1).replace("\\", "/")
                for match in re.finditer(r"--- ([^\r\n:]+):\d+-\d+ ---", content)
            )
        else:
            return None

        if not paths:
            return None
        versions: dict[str, tuple[str, tuple[int, ...]]] = {}
        for path in paths:
            normalized = path.replace("\\", "/")
            signature = self.toolbox.workspace.file_version(normalized)
            if signature is None:
                return None
            versions[self._coverage_path(normalized)] = (normalized, signature)
        return versions

    def _cache_result(
        self,
        key: tuple[str, str],
        content: str,
        versions: dict[str, tuple[str, tuple[int, ...]]] | None,
    ) -> None:
        if versions is None or len(content) > MAX_CACHED_TOOL_CHARS:
            self._drop_cached_result(key)
            return
        self._drop_cached_result(key)
        self._result_cache[key] = content
        self._result_cache_versions[key] = versions
        self._result_cache_chars += len(content)
        while self._result_cache and (
            len(self._result_cache) > MAX_CACHED_TOOL_RESULTS
            or self._result_cache_chars > MAX_CACHED_TOOL_CHARS
        ):
            oldest = next(iter(self._result_cache))
            self._drop_cached_result(oldest)

    def _drop_cached_result(self, key: tuple[str, str]) -> None:
        old = self._result_cache.pop(key, None)
        if old is not None:
            self._result_cache_chars -= len(old)
        self._result_cache_versions.pop(key, None)

    def _cached_result_is_current(self, key: tuple[str, str]) -> bool:
        versions = self._result_cache_versions.get(key)
        return bool(versions) and all(
            self.toolbox.workspace.file_version(path) == signature
            for path, signature in versions.values()
        )

    def _ranges_of_result(self, ident: str, content: str) -> list[tuple[str, int, int]]:
        """Faixas de linhas que UM resultado de ferramenta entregava ao modelo.

        Reusa `_record_metrics` (o mesmo parser usado para medir cobertura):
        o que ele anota num dicionário descartável são exatamente as linhas que
        aquele texto mostrava.
        """
        call = self._call_arguments.get(ident)

        if call is None:
            return []

        name, arguments = call
        scratch = {
            "tool_output_chars": 0,
            "search_requests": 0,
            "read_requests": 0,
            "read_lines_requested": 0,
            "read_lines_unique": 0,
            "read_lines_overlap": 0,
        }
        cobertura: dict[str, list[tuple[int, int]]] = {}

        try:
            self._record_metrics(
                name, arguments, content, scratch, cobertura,
                include_output_chars=False,
            )
        except Exception:
            return []

        return [
            (path, start, end)
            for path, ranges in cobertura.items()
            for start, end in ranges
        ]

    def _pinned_tool_results(self) -> set[int]:
        """Resultados que ficam inteiros mesmo fora da janela de compactação.

        Retenção por ARQUIVO, mas a escolha dos arquivos é por **cobertura
        entregue no turno**, não por recência. Era o defeito do log real: os
        `TOOL_PIN_FILES` slots eram preenchidos de trás para frente, então
        bastava o modelo abrir 3 outros arquivos (testes, uma cópia
        `.mini-harness/_snap_*.py`, um módulo vizinho) para o arquivo em estudo
        perder TODOS os pinos — a compactação trocava as janelas dele por stub,
        a cobertura caía e a releitura da mesma faixa era liberada (24 leituras
        de `astplan.py` no turno, 14 delas subfaixas de faixas já pedidas).

        Agora quem recebe pino primeiro é o arquivo com mais linhas entregues
        neste turno (empate: o mais recente); dentro dele, os resultados mais
        recentes, respeitando `TOOL_PIN_FILE_RESULTS` e `TOOL_PIN_FILE_CHARS`.
        """
        if TOOL_PIN_FILES <= 0:
            return set()

        total_pin = self._pin_budget()

        if total_pin <= 0:
            return set()

        indices = [
            index
            for index, message in enumerate(self.messages)
            if message.get("role") == "tool"
        ]
        por_arquivo: dict[str, list[int]] = {}
        conteudo_por_indice: dict[int, str] = {}
        linhas_entregues: dict[str, int] = {}

        for index in indices:
            message = self.messages[index]
            conteudo = str(message.get("content") or "")

            if conteudo.startswith(STUB_PREFIX) or len(conteudo) < TOOL_PIN_MIN_CHARS:
                continue

            ident = str(message.get("tool_call_id") or "")
            dono = self._result_owner(ident, conteudo)

            if dono is None:
                continue

            por_arquivo.setdefault(dono, []).append(index)
            conteudo_por_indice[index] = conteudo
            linhas_entregues[dono] = linhas_entregues.get(dono, 0) + sum(
                max(1, end - start + 1)
                for path, start, end in self._ranges_of_result(ident, conteudo)
                if path == dono
            )

        ordem = sorted(
            por_arquivo,
            key=lambda dono: (-linhas_entregues.get(dono, 0), -max(por_arquivo[dono])),
        )
        teto_arquivo = min(TOOL_PIN_FILE_CHARS, total_pin)
        pinados: set[int] = set()
        retido = 0

        for dono in ordem[: max(1, int(TOOL_PIN_FILES))]:
            chars = 0
            guardados = 0

            for index in reversed(por_arquivo[dono]):
                conteudo = conteudo_por_indice[index]

                if guardados >= TOOL_PIN_FILE_RESULTS:
                    break

                if chars + len(conteudo) > teto_arquivo:
                    continue

                if retido + len(conteudo) > total_pin:
                    break

                pinados.add(index)
                chars += len(conteudo)
                retido += len(conteudo)
                guardados += 1

        return pinados

    def _pin_budget(self) -> int:
        """Quanto de contexto pode ser retido por arquivo (fatia do orçamento)."""
        if self.context_budget <= 0:
            return int(TOOL_PIN_FILE_CHARS * TOOL_PIN_FILES)

        return int(self.context_budget * TOOL_PIN_TOTAL_SHARE)

    def _result_owner(self, ident: str, content: str) -> str | None:
        """Arquivo "dono" do resultado (o de maior cobertura de linhas)."""
        cobertura: dict[str, int] = {}

        for path, start, end in self._ranges_of_result(ident, content):
            cobertura[path] = cobertura.get(path, 0) + max(1, end - start + 1)

        if not cobertura:
            return None

        return max(cobertura.items(), key=lambda item: (item[1], item[0]))[0]

    def _compact(
        self,
        manter: int,
        proteger_desde: int | None = None,
        pinar: bool = True,
    ) -> None:
        """Compacta o contexto: só os últimos `manter` resultados ficam inteiros.

        A compactação acontece em BLOCOS (ver `_enforce_context`): cortar a
        cada nova iteração mudaria o prefixo do prompt em cada volta e o
        provedor não consegueria reaproveitar nada do cache.

        `proteger_desde` é o índice da primeira mensagem da volta atual: o que
        o modelo ainda NÃO viu nunca vira stub (ver `run`).
        """
        indices = [
            index
            for index, message in enumerate(self.messages)
            if message.get("role") == "tool"
        ]
        pinados = self._pinned_tool_results() if pinar else set()

        for index in indices[: max(0, len(indices) - manter)]:
            if proteger_desde is not None and index >= proteger_desde:
                continue

            message = self.messages[index]
            conteudo = message.get("content") or ""

            if conteudo.startswith(STUB_PREFIX):
                continue

            if index in pinados:
                continue

            ident = message.get("tool_call_id") or ""
            nome = self._tool_names.get(ident, "ferramenta")
            chave = self._call_keys.get(ident)

            evicted = getattr(self, "_evicted_ranges", None)
            if evicted is None:
                evicted = []
                self._evicted_ranges = evicted
            evicted.extend(self._ranges_of_result(ident, conteudo))

            if chave is not None:
                self._stubbed_keys.add(chave)
                call = self._call_arguments.get(ident)
                if call is not None:
                    self._cache_result(
                        chave, conteudo, self._call_versions.get(ident)
                    )

            message["content"] = (
                f"[resultado antigo de {nome} omitido — {len(conteudo)} "
                f"caracteres; o trabalho continua no histórico. Se precisar "
                f"desse trecho, peça só a faixa (read_file com offset/limit ou "
                f"search_text com pattern) — não repita a mesma chamada]"
            )

        self._stub_old_arguments(manter, proteger_desde)

    def _stub_old_arguments(
        self, manter: int, proteger_desde: int | None = None
    ) -> None:
        """Encolhe os argumentos volumosos das chamadas já fora da janela.

        `role: tool` só carrega o RESULTADO. O conteúdo que o modelo escreveu
        (`write_file`/`edit_file`) e as listas de `batch` vêm nos argumentos
        do assistente e ficavam no contexto até o fim do turno — reenviados
        inteiros a cada iteração, mesmo já gravados em disco.
        """
        pendentes = [
            index
            for index, message in enumerate(self.messages)
            if message.get("role") == "assistant" and message.get("tool_calls")
        ]

        for index in pendentes[: max(0, len(pendentes) - manter)]:
            if proteger_desde is not None and index >= proteger_desde:
                continue

            for call in self.messages[index].get("tool_calls") or []:
                function = call.get("function") or {}
                arguments = str(function.get("arguments") or "")

                if len(arguments) <= ARG_STUB_THRESHOLD:
                    continue

                function["arguments"] = OMITTED_ARGS.format(
                    name=function.get("name") or "ferramenta",
                    chars=len(arguments),
                )

    def _enforce_context(self, proteger_desde: int | None = None) -> None:
        """Mantém o contexto do turno sob controle (em blocos, não a cada volta).

        Duas réguas, para não gastar duas vezes o mesmo token:

        - **quantidade**: enquanto houver menos de `keep + bloco` resultados
          inteiros, nada é tocado; passando disso, tudo menos os últimos
          `tool_keep_full` vira stub de uma linha. Como o corte acontece de
          bloco em bloco, o prefixo enviado ao modelo fica estável entre os
          cortes e o cache de prompt continua batendo.
        - **orçamento**: se o total passar de `context_budget` caracteres, a
          janela encolhe (último recurso) até caber.

        `proteger_desde` blinda as mensagens da volta atual (ver `run`).
        """
        if self.tool_keep_full <= 0:
            return

        bloco = max(2, self.tool_keep_full)
        estourou_quantidade = (
            self._live_tool_results() > self.tool_keep_full + bloco
        )
        estourou_orcamento = (
            self.context_budget > 0
            and self._context_chars() > self.context_budget
        )

        if not (estourou_quantidade or estourou_orcamento):
            return

        manter = self.tool_keep_full
        self._compact(manter, proteger_desde)

        # Orçamento estourado: aperta a janela até caber — mas NUNCA abaixo de
        # 1. Zero aqui significava apagar também o resultado que o modelo
        # acabou de receber: ele ficava sem ver nada do que pediu (só o
        # marcador de "omitido") e repetia a chamada para sempre.
        while (
            self.context_budget > 0
            and self._context_chars() > self.context_budget
            and manter > 1
        ):
            manter -= 1
            self._compact(manter, proteger_desde)

        # Último recurso: nem a janela mínima coube no orçamento — solta também
        # os pins de leitura. O orçamento manda mais que a conveniência de
        # manter um arquivo inteiro no prompt.
        if self.context_budget > 0 and self._context_chars() > self.context_budget:
            self._compact(manter, proteger_desde, pinar=False)
