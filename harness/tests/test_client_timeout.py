"""Espera longa do cliente: prazo, mensagem correta e recuperação da resposta.

Bug real: um turno de 16 minutos (o serviço tinha `HARNESS_TURN_TIMEOUT` de
24 h) estourou o `--timeout` de 900 s do cliente e o chat mostrou
"ERRO: Serviço inacessível: timed out" — mentira dupla: o serviço estava de
pé e o turno continuou rodando lá. Agora:

- timeout de socket tem mensagem própria (`timed_out=True`, não retentável);
- `--timeout 0` (padrão) = sem prazo, com Ctrl+C cancelando no serviço;
- com prazo, se estourar, o cliente busca a resposta no histórico da sessão.
"""

from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from mini_harness.client_api import ServiceClient, ServiceError, request_json


def test_timeout_de_leitura_nao_e_reportado_como_servico_inacessivel(monkeypatch):
    def falso_urlopen(*args, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", falso_urlopen)

    with pytest.raises(ServiceError) as info:
        request_json("http://127.0.0.1:8765/health", timeout=30)

    erro = info.value
    assert erro.timed_out is True
    assert erro.retryable is False
    assert "tempo esgotado" in str(erro)
    assert "30s" in str(erro)
    assert "Serviço inacessível" not in str(erro)


def test_urlerror_envolvendo_timeout_tambem_e_timeout(monkeypatch):
    def falso_urlopen(*args, **kwargs):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(urllib.request, "urlopen", falso_urlopen)

    with pytest.raises(ServiceError) as info:
        request_json("http://127.0.0.1:8765/health", timeout=10)

    assert info.value.timed_out is True


def test_conexao_recusada_continua_sendo_servico_inacessivel(monkeypatch):
    def falso_urlopen(*args, **kwargs):
        raise urllib.error.URLError(ConnectionRefusedError(10061, "recusada"))

    monkeypatch.setattr(urllib.request, "urlopen", falso_urlopen)

    with pytest.raises(ServiceError) as info:
        request_json("http://127.0.0.1:8765/health", timeout=10)

    erro = info.value
    assert erro.timed_out is False
    assert erro.retryable is True
    assert "Serviço inacessível" in str(erro)


def test_sem_prazo_nao_levanta_timeout_do_socket(monkeypatch):
    usados: list[object] = []

    class Resposta:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"status": "ok"}'

    def falso_urlopen(request, timeout=None):
        usados.append(timeout)
        return Resposta()

    monkeypatch.setattr(urllib.request, "urlopen", falso_urlopen)

    assert request_json("http://127.0.0.1:8765/health", timeout=0) == {"status": "ok"}
    # timeout <= 0 vira "sem prazo" no urlopen
    assert usados == [None]


def test_padrao_do_cliente_e_sem_prazo():
    assert ServiceClient().request_timeout == 0.0


def _cliente(transporte):
    return ServiceClient(transport=transporte, out=lambda *_: None)


def test_turno_longo_termina_depois_do_prazo_e_a_resposta_e_recuperada():
    historico = {"itens": [{"role": "user", "content": "anterior"}]}
    chamadas: list[str] = []

    def transporte(url, payload=None, *, method=None, timeout=180.0):
        chamadas.append(url)

        if url.endswith("/messages"):
            # o serviço concluiu o turno, mas o cliente estourou o prazo antes
            historico["itens"].append({"role": "user", "content": "pergunta"})
            historico["itens"].append({"role": "assistant", "content": "resposta"})
            raise ServiceError("tempo esgotado esperando o serviço", timed_out=True)

        return {"session_id": "s1", "history": list(historico["itens"]), "alvo": url}

    cliente = _cliente(transporte)
    resultado = cliente.send("s1", "pergunta", timeout=5)

    assert resultado["reply"] == "resposta"
    assert resultado["stopped_reason"] == "recuperado_do_historico"
    assert any(url.endswith("/sessions/s1") for url in chamadas)


def test_timeout_sem_resposta_no_historico_ainda_levanta_o_erro():
    itens = [{"role": "user", "content": "anterior"}]

    def transporte(url, payload=None, *, method=None, timeout=180.0):
        if url.endswith("/messages"):
            raise ServiceError("tempo esgotado esperando o serviço", timed_out=True)

        return {"session_id": "s1", "history": list(itens)}

    cliente = _cliente(transporte)

    with pytest.raises(ServiceError) as info:
        cliente.send("s1", "pergunta", timeout=5)

    assert info.value.timed_out is True
