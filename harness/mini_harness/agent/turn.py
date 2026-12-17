"""LLM/tool orchestration for one agent turn."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from .constants import *
from ..readmap import from_coverage
from .inspection import attach_inspection_plan, materialize_studied_files
from .marathon import is_action, marathon_result
from .read_policy import build_read_interceptor
from .support import (
    RunResult, _is_trivial_result, _with_note, clip_tool_output,
    empty_reply_result, initial_metrics,
)

class AgentTurnMixin:
    def run(self, user_message: str, *, prepare_context: bool = True) -> RunResult:
        """Um turno + o resíduo do que foi lido (`read_map`, ver `readmap`).

        O serviço guarda no histórico só `user`/`assistant`: os `role: tool`
        somem entre turnos. `read_map` é o que sobrevive — arquivo → faixas de
        linhas — para o próximo turno saber o que já foi entregue.
        """
        resultado = self._run_turn(user_message, prepare_context=prepare_context)
        resultado.read_map = from_coverage(
            getattr(self, "_last_read_coverage", None) or {}
        )
        return resultado

    def _run_turn(self, user_message: str, *, prepare_context: bool = True) -> RunResult:
        text = (user_message or "").strip()

        if not text:
            raise ValueError("Mensagem do usuário vazia.")

        # Restore the base prompt before each turn so retrieval from an older
        # task cannot leak into the next task's context.
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = self.system_prompt

        metrics: dict[str, int] = initial_metrics()
        # HISTÓRICO do turno (métricas + versões); o que está VISÍVEL é
        # recalculado a cada leitura por `_visible_read_state`.
        read_coverage: dict[str, list[tuple[int, int]]] = {}
        self._last_read_coverage = read_coverage
        read_totals: dict[str, int] = {}
        read_versions: dict[str, tuple[int, ...]] = {}
        context_coverage: dict[str, list[tuple[int, int]]] = {}
        context_totals: dict[str, int] = {}
        pack: Any = None
        if prepare_context and self.context_builder is not None:
            try:
                pack = self.context_builder(text)
                context = str(getattr(pack, "text", pack) or "").strip()
                metrics["index_files_parsed"] = int(
                    getattr(pack, "index_files_parsed", 0) or 0
                )
                metrics["index_directories_scanned"] = int(
                    getattr(pack, "index_directories_scanned", 0) or 0
                )
                metrics["index_traversal_truncated"] = int(
                    bool(getattr(pack, "index_traversal_truncated", False))
                )
                metrics["search_files_scanned"] = int(
                    getattr(pack, "search_files_scanned", 0) or 0
                )
                metrics["search_bytes_scanned"] = int(
                    getattr(pack, "search_bytes_scanned", 0) or 0
                )
                metrics["search_time_ms"] = int(getattr(pack, "search_time_ms", 0) or 0)
                metrics["search_truncated"] = int(
                    bool(getattr(pack, "search_truncated", False))
                )
                for path, start, end in getattr(pack, "read_ranges", ()) or ():
                    self._merge_coverage(context_coverage, path, int(start), int(end))
                    signature = self.toolbox.workspace.file_version(path)
                    if signature is not None:
                        read_versions[self._coverage_path(path)] = signature
                for path, total in getattr(pack, "read_totals", ()) or ():
                    context_totals[self._coverage_path(path)] = int(total)
                if context:
                    self.messages[0]["content"] += "\n\n" + context
                    metrics["context_chars"] = len(context)
                    metrics["context_files"] = len(getattr(pack, "files", ()) or ())
                    metrics["context_symbols"] = len(getattr(pack, "symbols", ()) or ())
                    metrics["context_search_hits"] = int(
                        getattr(pack, "search_hits", 0) or 0
                    )
            except Exception as exc:
                # A local index failure must not prevent the LLM from helping.
                self.messages[0]["content"] += (
                    f"\n\nContexto local indispon\u00edvel nesta tarefa: {exc}"
                )

        # Garantia arquitetural: o harness lê o `.py` que o pedido nomeia e
        # consulta o índice (AST) sem esperar que o modelo descubra
        # `read_symbol`; o que ele entrega já entra na cobertura.
        if prepare_context:
            attach_inspection_plan(
                self,
                text,
                pack,
                context_coverage,
                read_versions,
                metrics,
                context_totals,
            )

        self.messages.append({"role": "user", "content": text})
        # O turno começa aqui: antes disso é histórico (não entra no orçamento).
        self._turn_start = len(self.messages) - 1

        executed: list[str] = []
        last_text = ""
        usage: dict[str, int] = {}
        turn = 0
        # Trava de loop: mesma ferramenta com os mesmos argumentos não roda
        # duas vezes dentro da mesma mensagem.
        seen_calls: set[tuple[str, str]] = set()
        read_call_versions: dict[
            tuple[str, str], dict[str, tuple[str, tuple[int, ...]]]
        ] = {}
        # O que está visível no prompt agora (recalculado a cada leitura por
        # `_visible_read_state`, ver `read_policy`): é contra ISTO que a trava
        # de releitura compara, e não contra o histórico do turno.
        read_state_holder: dict[str, Any] = {"current": None}
        intercept_read_file = build_read_interceptor(
            self, metrics, read_coverage, read_totals, read_versions,
            context_coverage, context_totals, read_call_versions, seen_calls,
            read_state_holder,
        )
        # Resultados já devolvidos nesta mensagem (digest -> nome da ferramenta):
        # o mesmo texto de novo = nenhuma informação nova.
        seen_results: dict[str, str] = {}
        # Voltas seguidas sem informação nova (freio de estagnação).
        stagnant = 0
        # Voltas seguidas só LENDO/BUSCANDO, sem ação (freio da maratona).
        maratona = 0
        # Faixas que a compactação tirou do contexto (só para o relatório): o
        # histórico NÃO é rolado para trás, senão as métricas contariam como
        # "novas" linhas já lidas (over-count) e o loop ficaria invisível.
        self._evicted_ranges = []

        def add_usage(message: dict[str, Any]) -> None:
            counters = message.get("usage")

            if not isinstance(counters, dict):
                return

            for key, value in counters.items():
                if isinstance(value, int):
                    usage[key] = usage.get(key, 0) + value
            if "total_tokens" not in counters:
                prompt = counters.get("prompt_tokens", 0)
                completion = counters.get("completion_tokens", 0)
                if isinstance(prompt, int) and isinstance(completion, int):
                    usage["total_tokens"] = usage.get("total_tokens", 0) + prompt + completion

        while True:
            if self.max_turn_tokens and usage.get("total_tokens", 0) >= self.max_turn_tokens:
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text, TOKEN_BUDGET_MESSAGE.format(limit=self.max_turn_tokens)
                    ),
                    stopped_reason=STOP_TOKEN_BUDGET,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )
            if self.max_model_calls is not None and turn >= self.max_model_calls:
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text, CALL_BUDGET_MESSAGE.format(limit=self.max_model_calls)
                    ),
                    stopped_reason=STOP_CALL_BUDGET,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )
            if self.max_turns is not None and turn >= self.max_turns:
                return RunResult(
                    turns=turn,
                    final_message=last_text,
                    stopped_reason=STOP_MAX_TURNS,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )
            # Sem max_turns explícito, o teto encerra mesmo quando o modelo
            # VARIA argumentos a cada volta (a estagnação não dispara).
            if (
                self.max_turns is None
                and self.turn_ceiling
                and turn >= self.turn_ceiling
            ):
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text,
                        TURN_CEILING_MESSAGE.format(limit=self.turn_ceiling),
                    ),
                    stopped_reason=STOP_TURN_CEILING,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            # Prazo do turno: melhor fechar com resposta do que ser morto pelo
            # timeout do serviço (o worker é descartado e a resposta se perde).
            if self.deadline is not None and time.monotonic() >= self.deadline:
                return RunResult(
                    turns=turn,
                    final_message=_with_note(last_text, DEADLINE_STOP_MESSAGE),
                    stopped_reason=STOP_DEADLINE,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            turn += 1
            metrics["llm_calls"] += 1

            if self.on_iteration:
                try:
                    self.on_iteration(turn)
                except Exception:  # progresso nunca derruba o loop
                    pass

            try:
                message = self.llm.complete(
                    self.messages, self.toolbox.specs(), self.max_tokens
                )
            except Exception as exc:
                if self.on_error:
                    self.on_error(exc)
                return RunResult(
                    turns=turn,
                    final_message=f"Falha ao consultar o modelo: {exc}",
                    stopped_reason=STOP_LLM_ERROR,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            add_usage(message)

            calls = message.get("tool_calls") or []
            metrics["tool_calls"] += len(calls)
            if (
                self.max_turn_tokens
                and usage.get("total_tokens", 0) >= self.max_turn_tokens
                and calls
            ):
                content = message.get("content") or ""
                if content:
                    last_text = content
                    if self.on_assistant:
                        self.on_assistant(content)
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text, TOKEN_BUDGET_MESSAGE.format(limit=self.max_turn_tokens)
                    ),
                    stopped_reason=STOP_TOKEN_BUDGET,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            self.messages.append(self._clean_assistant(message))

            content = message.get("content") or ""
            if content:
                last_text = content
                if self.on_assistant:
                    self.on_assistant(content)

            if not calls:
                # Sem texto nenhum: parada explicada (corte de tokens ou
                # resposta vazia) — ver `support.empty_reply_result`.
                vazia = empty_reply_result(
                    content=content,
                    last_text=last_text,
                    message=message,
                    turns=turn,
                    executed=executed,
                    usage=usage,
                    metrics=metrics,
                    max_tokens=self.max_tokens,
                )

                if vazia is not None:
                    return vazia

                return RunResult(
                    turns=turn,
                    final_message=last_text,
                    stopped_reason=STOP_COMPLETED,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            # Uma volta sem NENHUMA informação nova é uma volta perdida
            # (só avisos de repetição/duplicado); `stagnant` conta quantas
            # delas aconteceram em seguida.
            sem_novidade = True
            # A volta mexeu no mundo (escrita/edição/comando)? Ver `marathon`.
            acao_da_volta = False

            # Onde começa o que esta volta produziu: compactar daqui para
            # frente apagaria resultados que o modelo ainda não viu. O `-1`
            # inclui a mensagem do assistente (os argumentos dela).
            primeira_da_volta = len(self.messages) - 1

            for call in calls:
                call_id, name, raw_arguments = self._read_call(call)
                arguments, parse_error = self._parse_arguments(raw_arguments)
                result_is_novel = False
                metrics_result: str | None = None
                batch_all_reads_blocked = False

                if parse_error:
                    # O erro de JSON é informação nova: o modelo precisa dele
                    # para corrigir a chamada seguinte.
                    result = f"Argumentos inválidos (JSON): {parse_error}"
                    result_is_novel = True
                else:
                    chave = (name, json.dumps(arguments, sort_keys=True, default=str))
                    # A mesma leitura pode ser pedida novamente enquanto o
                    # resultado antigo ainda est\u00e1 vis\u00edvel. Verifique a
                    # vers\u00e3o antes da trava por argumentos: uma edi\u00e7\u00e3o
                    # precisa liberar essa chave mesmo sem compacta\u00e7\u00e3o.
                    previous_sources = read_call_versions.get(chave)
                    if previous_sources and any(
                        self.toolbox.workspace.file_version(path) != signature
                        for path, signature in previous_sources.values()
                    ):
                        seen_calls.discard(chave)
                        self._stubbed_keys.discard(chave)
                        self._drop_cached_result(chave)
                        read_call_versions.pop(chave, None)
                    # Se o resultado saiu do contexto, uma repetição pode
                    # restaurar um snapshot ainda válido ou executar a leitura
                    # de novo caso o arquivo tenha mudado.
                    revivendo = chave in self._stubbed_keys

                    # Arquivo já INTEIRO no prompt de sistema (ARQUIVO EM ESTUDO
                    # / ARQUIVO(S) CITADO(S)): reviver do cache só duplicaria o
                    # mesmo texto — cai na trava normal de repetição.
                    if revivendo and self._materialized_read(name, arguments):
                        revivendo = False

                    if (
                        revivendo
                        and chave in self._result_cache
                        and not self._cached_result_is_current(chave)
                    ):
                        # O arquivo mudou desde que este resultado foi
                        # compactado. Libera a chamada para ler a versão atual.
                        self._drop_cached_result(chave)
                        self._stubbed_keys.discard(chave)
                        seen_calls.discard(chave)
                        revivendo = False

                    if chave in seen_calls and not revivendo:
                        # Loop de releitura: o resultado ainda está acima no
                        # histórico, então repetir não muda nada.
                        result = self._loop_notice(
                            "repetido", name, arguments, REPEAT_TOOL_MESSAGE
                        )
                        metrics["tool_repeats_blocked"] += 1
                    elif (
                        revivendo
                        and chave in self._result_cache
                        and self._revived.get(chave, 0) >= 1
                    ):
                        # Revivência repetida: o texto já voltou do cache uma
                        # vez e o modelo pediu de novo o mesmo trecho — é laço.
                        # O log real teve 22 revivências em 66 execuções, cada
                        # uma devolvendo o mesmo texto ao prompt e custando uma
                        # volta inteira ao LLM.
                        result = self._loop_notice(
                            "releitura", name, arguments, STALE_TOOL_MESSAGE
                        )
                        metrics["tool_repeats_blocked"] += 1
                    elif revivendo and chave in self._result_cache:
                        # Restaura o snapshot que saiu do prompt. A versão do
                        # arquivo foi validada acima; a leitura de disco não roda.
                        self._stubbed_keys.discard(chave)
                        seen_calls.add(chave)
                        self._call_keys[call_id] = chave
                        self._call_arguments[call_id] = (name, dict(arguments))
                        self._call_versions[call_id] = dict(
                            self._result_cache_versions[chave]
                        )
                        result = self._result_cache[chave]
                        self._result_cache.move_to_end(chave)
                        self._revived[chave] = self._revived.get(chave, 0) + 1
                        metrics["tool_cache_hits"] += 1

                        # Nada foi executado: quem olha o chat precisa ver que
                        # o texto voltou da memória, e não de uma nova leitura.
                        if self.on_tool_skip is not None:
                            try:
                                self.on_tool_skip(name, arguments, "cache")
                            except Exception:  # progresso nunca derruba o loop
                                pass
                    else:
                        self._stubbed_keys.discard(chave)
                        seen_calls.add(chave)
                        self._call_keys[call_id] = chave
                        self._call_arguments[call_id] = (name, dict(arguments))
                        if self.on_tool_call:
                            try:
                                self.on_tool_call(name, arguments)
                            except Exception:  # progresso nunca derruba o loop
                                pass

                        if name in {"read_file", "read_files", "batch", "web_fetch"}:
                            visible_coverage, visible_totals = self._visible_read_state(
                                context_coverage, context_totals
                            )
                        else:
                            visible_coverage, visible_totals = {}, {}
                        read_state_holder["current"] = {
                            "calls": 0,
                            "blocked": 0,
                            "coverage": visible_coverage,
                            "totals": visible_totals,
                        }
                        try:
                            with self.toolbox.intercept_reads(intercept_read_file):
                                result = self.toolbox.execute(name, arguments)
                        finally:
                            policy_result = read_state_holder["current"]
                            read_state_holder["current"] = None

                        metrics_result = str(result)
                        acao_da_volta = acao_da_volta or is_action(name, arguments)
                        batch_calls = arguments.get("calls") if name == "batch" else None
                        if isinstance(batch_calls, list):
                            metrics["tool_executions"] += sum(
                                isinstance(item, dict)
                                and item.get("tool") not in {"batch", "read_file", "read_files"}
                                for item in batch_calls
                            )
                            if (
                                batch_calls
                                and all(
                                    isinstance(item, dict)
                                    and item.get("tool") in {"read_file", "read_files"}
                                    for item in batch_calls
                                )
                                and policy_result
                                and policy_result["calls"] == policy_result["blocked"]
                            ):
                                batch_all_reads_blocked = True
                        elif name not in {"read_file", "read_files"}:
                            metrics["tool_executions"] += 1

                        texto = str(result)
                        source_versions = self._result_source_versions(
                            name, arguments, texto
                        )
                        if source_versions is not None:
                            read_call_versions[chave] = source_versions
                            self._call_versions[call_id] = source_versions
                        else:
                            read_call_versions.pop(chave, None)
                            self._call_versions.pop(call_id, None)
                        digest = hashlib.sha1(
                            texto.encode("utf-8", errors="replace")
                        ).hexdigest()

                        is_file_read = name in {
                            "read_file", "read_files", "read_symbol", "inspect_code", "search_text"
                        }
                        if not revivendo and not is_file_read and (
                            not _is_trivial_result(texto)
                            and digest in seen_results
                        ):
                            # Comando diferente, resultado idêntico: nada de
                            # novo (ex.: mesmo arquivo relido, mesmo comando
                            # bloqueado de novo).
                            result = self._loop_notice(
                                "duplicado", name, arguments, DUPLICATE_RESULT_MESSAGE
                            )
                            metrics["tool_repeats_blocked"] += 1
                        else:
                            seen_results[digest] = name
                            result_is_novel = (
                                not texto.startswith("LEITURA BLOQUEADA:")
                                and not batch_all_reads_blocked
                            )

                executed.append(name)
                new_lines = self._record_metrics(
                    name,
                    arguments,
                    metrics_result if metrics_result is not None else str(result),
                    metrics,
                    read_coverage,
                    totals=read_totals,
                    versions=read_versions,
                    version_for=self.toolbox.workspace.file_version,
                    skip_intercepted_reads=name in {"read_file", "read_files", "batch"},
                )
                if result_is_novel:
                    if name in {"read_file", "read_files", "read_symbol", "search_text"}:
                        no_matches = str(result).lower().startswith("nenhuma ocorr")
                        if (new_lines is None and not no_matches) or (new_lines or 0) > 0:
                            sem_novidade = False
                    elif name == "send_message":
                        # Mensagens coordenam trabalho, mas uma sequência de
                        # mensagens sem leitura/alteração/ação não é progresso
                        # suficiente para manter um loop do agente aberto.
                        pass
                    elif name == "read_messages":
                        if not str(result).startswith("Nenhuma mensagem nova"):
                            sem_novidade = False
                    else:
                        sem_novidade = False

                if self.on_tool_result:
                    self.on_tool_result(name, result)

                self._tool_names[call_id] = name

                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": clip_tool_output(str(result), self.max_tool_chars),
                    }
                )

            if not sem_novidade:
                metrics["progress_events"] += 1

            # Contexto sob controle: só os últimos `tool_keep_full` resultados
            # ficam inteiros dentro do turno — e UMA vez por volta, depois de
            # todos os resultados dela (compactar no meio da volta, com 2+
            # chamadas na mesma resposta, apagava irmãs ainda não lidas).
            #
            # Antes de compactar: se o turno já está estudando um arquivo em
            # faixas, o harness lê o arquivo INTEIRO e injeta no prompt de
            # sistema (que a compactação não apaga). Sem isso, a janela expulsa,
            # a cobertura cai e o modelo pede a mesma faixa para sempre.
            materialize_studied_files(
                self,
                read_coverage,
                read_totals,
                context_coverage,
                read_versions,
                metrics,
                context_totals,
            )
            self._enforce_context(proteger_desde=primeira_da_volta)
            # O histórico do turno (`read_coverage`) NÃO é rolado para trás:
            # quem decide o que está visível é `_visible_read_state`, lido das
            # mensagens vivas a cada leitura. Aqui só se descarta o registro
            # das faixas expulsas (já cumpriu seu papel de relatório).
            self._evicted_ranges = []

            stagnant = stagnant + 1 if sem_novidade else 0
            maratona = 0 if acao_da_volta else maratona + 1

            if self.stagnation_limit and stagnant >= self.stagnation_limit:
                # Freio: o turno fecha com uma resposta explicando a parada em
                # vez de rodar em círculo até ser cancelado (era o sintoma de
                # "Turno cancelado." depois de dezenas de releituras).
                return RunResult(
                    turns=turn,
                    final_message=_with_note(last_text, STAGNATION_STOP_MESSAGE),
                    stopped_reason=STOP_STAGNATED,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            parada = marathon_result(
                streak=maratona,
                last_text=last_text,
                turns=turn,
                executed=executed,
                usage=usage,
                metrics=metrics,
                limit=self.read_marathon_limit,
            )

            if parada is not None:
                return parada
