"""Corte de histórico em blocos (prefixo estável para o cache de prompt).

Cortar uma mensagem por turno (janela deslizante 1-em-1) muda o começo do
prompt a cada mensagem, e o provedor não consegue reaproveitar nada do cache:
o prefixo que ele viu no turno anterior já não existe.

Aqui o corte acontece em BLOCOS: o histórico pode passar do limite em até um
bloco, e só então as mensagens antigas saem — todas de uma vez, em múltiplos
inteiros do bloco. Entre dois cortes o prefixo enviado ao modelo é idêntico,
que é o que faz o cache bater.
"""

from __future__ import annotations

from typing import Any, Sequence, TypeVar

T = TypeVar("T")

# Mensagens removidas de uma vez quando o histórico passa do limite.
HISTORY_BLOCK = 10


def slide_in_blocks(
    items: Sequence[T],
    limit: int,
    *,
    block: int = HISTORY_BLOCK,
) -> list[T]:
    """Mantém `items` perto de `limit` cortando em blocos inteiros.

    - `limit <= 0` ou histórico já dentro do limite: devolve tudo.
    - Passou do limite: corta o maior múltiplo do bloco que caiba no excesso,
      então o resultado fica entre `limit` e `limit + bloco - 1` itens.
    - Blocos pequenos demais para o limite pedido são reduzidos a `limit`
      (ex.: `limit=1` continua devolvendo só o último item).
    """
    data = list(items)

    if limit <= 0 or len(data) <= limit:
        return data

    passo = max(1, min(int(block), int(limit)))
    excesso = len(data) - limit

    if excesso >= passo:
        corte = (excesso // passo) * passo
        data = data[corte:]

    return data


def drop_leading_non_user(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Descarta o começo até a primeira mensagem de usuário.

    O payload do job precisa começar em `user`; começar em `assistant` deixa o
    modelo sem a pergunta que a resposta estava respondendo.
    """
    data = list(items)

    while data and data[0].get("role") != "user":
        data = data[1:]

    return data
