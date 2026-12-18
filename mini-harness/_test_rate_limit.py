"""Simula o tratamento de rate limit (429) e provider error (400) do
mini_code.py sem chamar a API.

Extrai `extract_retry_after` e `request_model` do arquivo real e roda os
dois com o cliente do OpenRouter stubado. Valida:

1. `Retry-After` presente: espera o tempo do provedor e recupera.
2. Sem `Retry-After`: usa a espera padrão configurável.
3. 429 persistente: desiste depois do número configurado de tentativas.
4. `Retry-After` acima do teto: aborta sem dormir.
5. `Retry-After` em formato ilegível: `extract_retry_after` devolve None.
6. Erro sem `response`: `extract_retry_after` devolve None.
7. Modelo pago (sem ":free"): 429 aborta na hora, sem retry.
8. Modelo pago com `Retry-After`: também não espera nem tenta.
9. Provider error (400): retentativa curta e recupera na 2ª chamada.
10. 400 persistente: desiste após 1 + PROVIDER_ERROR_RETRIES chamadas.
11. 429 e 400 alternados: contadores independentes, recupera no fim.

O retry do 429 só existe para modelos ":free" (flag `IS_FREE_MODEL`).
O 400 ("Provider returned error") é sempre transitório, então vale
retry curto tanto em modelo pago quanto em ":free".
"""

import logging
import re
from pathlib import Path

SRC = Path(__file__).with_name("mini_code.py").read_text(encoding="utf-8")

block = re.search(
    r"def extract_retry_after.*?(?=# WORKSPACE SECURITY)",
    SRC,
    re.DOTALL,
).group(0)

ns = {
    "RateLimitError": type("RateLimitError", (Exception,), {}),
    "BadRequestError": type("BadRequestError", (Exception,), {}),
    "RATE_LIMIT_RETRIES": 3,
    "RATE_LIMIT_WAIT": 0.0,   # não dormir de verdade nos testes
    "RATE_LIMIT_MAX_WAIT": 300.0,
    "PROVIDER_ERROR_RETRIES": 2,
    "PROVIDER_ERROR_WAIT": 0.0,   # idem
    "time": __import__("time"),
    "logger": logging.getLogger("sim"),
    "MODEL": "stub",
    "messages": [],
    "TOOLS": [],
}

class FakeHeaders(dict):
    pass

def make_error(retry_after=None):
    class Response:
        headers = FakeHeaders()
        if retry_after is not None:
            headers["retry-after"] = retry_after

    class Error(ns["RateLimitError"]):
        response = Response()

    return Error("429")

def make_bad_request_error():
    return ns["BadRequestError"]("400 - Provider returned error")

class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        action = self.script.pop(0)
        if isinstance(action, Exception):
            raise action
        return action

class ChatCompletions:
    def __init__(self, client):
        self._client = client

    def create(self, **kwargs):
        return self._client.create(**kwargs)

class Chat:
    def __init__(self, client):
        self.completions = ChatCompletions(client)

class FakeOpenAI:
    def __init__(self, client):
        self.chat = Chat(client)

def run(script, retry_after=None, free=True):
    """Executa request_model com um script de respostas; devolve (resultado, chamadas)."""
    built = [
        make_error(retry_after) if item == 429
        else make_bad_request_error() if item == 400
        else item
        for item in script
    ]
    fake = FakeClient(built)
    ns_local = dict(ns)
    ns_local["IS_FREE_MODEL"] = free
    ns_local["client"] = FakeOpenAI(fake)
    exec(block, ns_local)
    result = ns_local["request_model"]()
    return result, fake.calls

failures = []

# 1. Retry-After=0 do provedor: recupera na 2ª chamada
result, calls = run([429, "RESPOSTA"], retry_after="0")
if result != "RESPOSTA" or calls != 2:
    failures.append(f"caso 1: result={result!r} calls={calls} (esperado RESPOSTA, 2)")

# 2. Sem Retry-After: 3 falhas e recupera na última tentativa
result, calls = run([429, 429, 429, "RESPOSTA"], retry_after=None)
if result != "RESPOSTA" or calls != 4:
    failures.append(f"caso 2: result={result!r} calls={calls} (esperado RESPOSTA, 4)")

# 3. 429 persistente: desiste após 1 + RATE_LIMIT_RETRIES chamadas
result, calls = run([429, 429, 429, 429, 429], retry_after=None)
if result is not None or calls != 4:
    failures.append(f"caso 3: result={result!r} calls={calls} (esperado None, 4)")

# 4. Retry-After acima do teto (300s): aborta na hora, 1 chamada só
result, calls = run([429, "NAO DEVERIA"], retry_after="600")
if result is not None or calls != 1:
    failures.append(f"caso 4: result={result!r} calls={calls} (esperado None, 1)")

# 5. extract_retry_after com header inválido (HTTP-date): None
bad = make_error(retry_after="Wed, 21 Oct 2026 07:28:00 GMT")
ns_local = dict(ns)
exec(block, ns_local)
value = ns_local["extract_retry_after"](bad)
if value is not None:
    failures.append(f"caso 5: extract_retry_after devolveu {value!r} (esperado None)")

# 6. extract_retry_after sem resposta: None
value = ns_local["extract_retry_after"](ns["RateLimitError"]("sem response"))
if value is not None:
    failures.append(f"caso 6: extract_retry_after devolveu {value!r} (esperado None)")

# 7. Modelo pago (sem ":free"): 429 aborta na hora, 1 chamada só, sem retry
result, calls = run([429, "NAO DEVERIA"], retry_after="0", free=False)
if result is not None or calls != 1:
    failures.append(f"caso 7: result={result!r} calls={calls} (esperado None, 1)")

# 8. Modelo pago sem Retry-After: também não espera nem tenta de novo
result, calls = run([429, "NAO DEVERIA"], retry_after=None, free=False)
if result is not None or calls != 1:
    failures.append(f"caso 8: result={result!r} calls={calls} (esperado None, 1)")

# 9. Provider error (400): retentativa curta e recupera na 2ª chamada
result, calls = run([400, "RESPOSTA"])
if result != "RESPOSTA" or calls != 2:
    failures.append(f"caso 9: result={result!r} calls={calls} (esperado RESPOSTA, 2)")

# 10. 400 persistente: desiste após 1 + PROVIDER_ERROR_RETRIES chamadas
result, calls = run([400, 400, 400, 400, 400])
if result is not None or calls != 3:
    failures.append(f"caso 10: result={result!r} calls={calls} (esperado None, 3)")

# 11. 429 e 400 alternados: contadores independentes, recupera no fim
result, calls = run([429, 400, "RESPOSTA"])
if result != "RESPOSTA" or calls != 3:
    failures.append(f"caso 11: result={result!r} calls={calls} (esperado RESPOSTA, 3)")

if failures:
    print("FALHOU:")
    for failure in failures:
        print(f"  - {failure}")
    raise SystemExit(1)

print("RATE LIMIT TESTS OK (11 casos)")
