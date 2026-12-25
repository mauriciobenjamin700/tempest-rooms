---
description: "Para quem já usa tempest_fastapi_sdk.rooms: de onde cada módulo veio, o que ficou no SDK (o endpoint WebSocket) e o que mudou."
---

# Vindo do tempest-fastapi-sdk

O núcleo de `tempest_fastapi_sdk.rooms` mora aqui agora. Se o seu serviço é
FastAPI e usa o SDK, **não troque nenhum import**: o desenho é o SDK depender do
`tempest-rooms` e continuar exportando os mesmos nomes, como os mesmos objetos
(`tempest_fastapi_sdk.rooms.RoomRegistry is tempest_rooms.RoomRegistry`).

Instale o `tempest-rooms` direto quando o servidor só fala TCP e não precisa de
FastAPI.

## De onde veio cada módulo

| No SDK | Aqui |
| --- | --- |
| `from tempest_fastapi_sdk.rooms import X` | `from tempest_rooms import X` |
| `tempest_fastapi_sdk.rooms.<módulo>` | `tempest_rooms.<módulo>` |

Os módulos que vieram: `registry`, `session`, `tcp`, `policy`, `errors` e
`snapshots`.

## O que ficou no SDK

| Ficou no SDK | Por quê |
| --- | --- |
| `make_game_room_router`, `WebSocketRoomPeer`, `peer_address`, `DEFAULT_GAME_ROOM_PATH`, `UNAUTHORIZED_CLOSE_CODE` | endpoint WebSocket do FastAPI |
| `make_jwt_room_identity_resolver` | usa o `JWTUtils` do SDK |

## TCP e WebSocket na mesma sala

O registry é o ponto de encontro. Depois que o SDK depender deste pacote, um
jogador em TCP e outro no navegador dividem a sala:

```python
# docs-example: skip (needs tempest-fastapi-sdk)
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from tempest_fastapi_sdk.rooms import make_game_room_router
from tempest_fastapi_sdk.settings import WebSocketSettings

from tempest_rooms import RoomRegistry, serve_game_rooms_tcp

registry = RoomRegistry()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open the TCP port next to the WebSocket endpoint, same rooms."""
    tcp = await serve_game_rooms_tcp(registry, host="127.0.0.1", port=47200)
    yield
    tcp.close()
    await tcp.wait_closed()


app = FastAPI(lifespan=lifespan)
app.include_router(make_game_room_router(registry, settings=WebSocketSettings()))
```

O `tcp.close()` também termina as conexões de quem está jogando, então o
desligamento do serviço não espera ninguém sair.

!!! warning "Só depois da troca no SDK"
    A suíte roda este bloco com um FastAPI e um SDK de mentira
    (`tests/rooms/test_documented_servers.py`), porque nenhum dos dois é dependência
    deste pacote. Enquanto a sua versão do SDK ainda tiver a própria cópia de
    `rooms`, importe tudo de `tempest_fastapi_sdk.rooms`: um `RoomError`
    levantado por um pacote não é capturado pelo `except RoomError` do outro.

## O que mudou

- **O nome dos loggers.** `tempest_fastapi_sdk.rooms.registry` e
  `tempest_fastapi_sdk.rooms.tcp` são agora `tempest_rooms.registry` e
  `tempest_rooms.tcp`. Quem ajusta o nível por nome troca o prefixo.
- **O `heartbeat_seconds` precisa ser maior que zero.** Com `0`, o servidor
  mandava `ping` sem parar; agora `serve_game_rooms_tcp` levanta `ValueError`.
- **O `close()` do servidor TCP** termina também as conexões abertas, em vez de
  só parar de aceitar novas.

Nomes, códigos de erro e mensagens são os do SDK, e as assinaturas só ganharam
parâmetros opcionais, como o `ssl=` e o `max_connections=` do
`serve_game_rooms_tcp`.

## Recapitulando

- No SDK, os imports não mudam.
- Fora do FastAPI, troque `tempest_fastapi_sdk.rooms` por `tempest_rooms`.
- O endpoint WebSocket e o resolver de JWT ficaram no SDK.
- Os loggers trocaram de prefixo.
