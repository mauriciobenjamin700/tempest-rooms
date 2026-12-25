---
description: "O protocolo de salas do tempest-rooms: mensagens de controle em JSON, frames binários com slot, códigos de erro estáveis, reconexão e anfitrião."
---

# O protocolo

O protocolo é o mesmo em todo transporte. Mensagem de **controle** é um objeto
JSON, sempre com `type`. Frame **binário** são bytes do jogo, que o servidor
repassa sem ler, com um byte de slot na frente.

## Cliente → servidor

| `type` | Campos | O que faz |
| --- | --- | --- |
| `create` | `name?`, `version?`, `token?` | Abre uma sala, com você como anfitrião no slot 0 |
| `join` | `code`, `name?`, `version?`, `token?` | Entra numa sala (código em qualquer caixa) |
| `resume` | `code`, `player_id`, `resume_token` | Volta para o seu lugar depois de uma queda |
| `send` | `data`, `to?` | Repassa `data` para todos os outros, ou só para o jogador `to` |
| `start` / `end` | — | Anfitrião põe a sala em `playing` / volta para `lobby` |
| `leave` | — | Sai da sala na hora, liberando o slot |
| `echo` | `t?` | O servidor devolve `t`: meça o RTT com ele |
| `pong` | — | Resposta ao `ping`: não tem resposta |
| *(binário)* | `[u8 slot destino][bytes]` | `0xFF` (`BROADCAST_SLOT`) = todos os outros |

## Servidor → cliente

| `type` | Quando |
| --- | --- |
| `hello` | Ao conectar: versão, tamanho da sala, janela de reconexão, cadência do ping |
| `welcome` | Depois de `create`/`join`/`resume`: `player_id`, `resume_token`, `slot`, `resumed`, `room` |
| `left` | Resposta ao seu `leave`: `code` da sala que você deixou |
| `player_joined` / `player_left` | Alguém entrou / saiu (ou a janela de reconexão acabou) |
| `player_disconnected` / `player_reconnected` | Alguém caiu / voltou |
| `host_changed` | O anfitrião saiu e outro assumiu (o conectado de menor slot): `host_id` |
| `room_state` | A sala foi para `playing` ou `lobby`: `state` |
| `message` | Uma mensagem repassada: `from` + `data` |
| `echo` | Resposta ao seu `echo`, com o mesmo `t` |
| `error` | Recusa: `code` estável, `message` legível e `request` (o `type` recusado) |
| `ping` | Sinal de vida do servidor: responda `{"type": "pong"}` se estiver parado |
| `close` | Só em TCP, antes de encerrar quem voltou por outra conexão (`4409`) ou esgotou as tentativas (`4429`): `code` e `reason`. Fora esses dois casos, a conexão acaba sem aviso |
| *(binário)* | `[u8 slot de quem mandou][bytes]` |

## Recusa não derruba a conexão

```python
import asyncio
from typing import Any

from tempest_rooms import RoomRegistry, RoomSession


class LastMessage:
    """A connection that keeps the last control message."""

    def __init__(self) -> None:
        self.message: dict[str, Any] = {}

    async def send_json(self, message: dict[str, Any], /) -> None:
        self.message = message

    async def send_bytes(self, data: bytes, /) -> None:
        return None

    async def close(self, code: int, reason: str, /) -> None:
        return None


async def main() -> None:
    peer = LastMessage()
    session = RoomSession(RoomRegistry(), peer)
    await session.handle_json({"type": "send", "data": {"x": 1}})
    print(peer.message["code"], peer.message["request"])  # not_in_room send
    await session.handle_json({"type": "create"})
    print(peer.message["type"])  # welcome


asyncio.run(main())
```

O cliente decide pelo `code`, nunca pelo texto de `message`: `room_not_found`,
`room_full`, `room_in_match`, `server_full`, `too_many_rooms`,
`too_many_attempts`, `version_mismatch`, `not_host`, `not_in_room`,
`already_in_room`, `player_not_found`, `resume_rejected`, `rate_limited`,
`message_not_allowed`, `unauthorized`, `bad_request`. Cada um é uma subclasse
de `RoomError`.

A exceção é `too_many_attempts` na conexão que esgotou os erros de código e de
token: ela fecha com `4429` (veja
[Limites por dono](limits.md#limites-por-dono)).

O `rate_limited` chega no máximo uma vez por segundo de cada uma das
[duas taxas](limits.md). As outras mensagens acima da taxa são descartadas sem
resposta, então não espere uma para cada `echo` de uma rajada.

!!! info "O JSON é o da norma"
    `NaN` e `Infinity` não são JSON, e um número que não cabe num float de 64
    bits (`1e999`) viraria um infinito ao ser repassado. Os três são recusados
    com `bad_request` para quem mandou, e os outros jogadores não recebem nada.
    O mesmo vale para um JSON aninhado além do que o interpretador decodifica:
    cerca de 10 mil níveis no CPython 3.12 e 3.13. Os casos estão em
    `tests/rooms/test_strict_json.py`.

## Reconexão

O `welcome` traz `player_id` e `resume_token`. Guarde os dois, e o código da
sala, até a partida acabar. Se a conexão cair, abra outra e mande:

```json
{"type": "resume", "code": "3PJN", "player_id": "a288dacbb8b60115", "resume_token": "…"}
```

Dentro de `reconnect_grace_seconds` você volta no **mesmo slot**, com
`"resumed": true`, e os outros recebem `player_reconnected`. Depois disso o
lugar é liberado (`player_left`) e o `resume` responde `resume_rejected`. Se a
conexão antiga ainda estiver aberta, ela é fechada com `4409`
(`REPLACED_CLOSE_CODE`).

## Recapitulando

- Controle é JSON com `type`; bytes do jogo levam um slot na frente.
- O remetente (`from` ou o slot) é sempre o servidor que preenche.
- Trate o `code` do erro; a conexão segue aberta.
- Guarde `player_id` e `resume_token` para voltar depois de uma queda.
