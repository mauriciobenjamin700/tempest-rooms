---
description: "O que é o tempest-rooms: servidor de salas multiplayer sem framework, com código de sala, anfitrião, reconexão e relay JSON ou binário sobre TCP."
---

# tempest-rooms

**Salas de jogo multiplayer sem framework web.**

Um jogo online precisa de um ponto de encontro: os jogadores entram numa
**sala** por um código curto, sabem quem é o anfitrião e trocam mensagens com
pouca latência. O `tempest-rooms` é esse servidor. Ele **não simula o jogo**:
junta os jogadores, repassa as mensagens e cuida do que todo jogo online
escreveria igual.

- O remetente de cada mensagem é o que o servidor conhece, nunca um campo que
  o cliente manda.
- A sala tem limite de jogadores, recusa entrada durante a partida e confere
  a versão do protocolo.
- Quando o anfitrião sai, outro assume e todos são avisados.
- Quem cai mantém o lugar por uma janela e volta com `resume`, no mesmo slot.
- Há limite de taxa por jogador e por conexão, de salas por dono, de códigos
  errados e, no servidor TCP, de conexões.

O pacote usa a stdlib e o `tempest-common`. Não importa FastAPI, Starlette nem
SQLAlchemy: um processo `asyncio` puro serve as salas.

```python
import asyncio
import json

from tempest_rooms import (
    FRAME_JSON,
    RoomPolicy,
    RoomRegistry,
    encode_frame,
    read_frame,
    serve_game_rooms_tcp,
)


async def main() -> None:
    registry = RoomRegistry(RoomPolicy(max_players=4))
    server = await serve_game_rooms_tcp(registry, port=0)
    port: int = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    _, hello = await read_frame(reader)
    print(json.loads(hello)["type"])  # hello

    request = json.dumps({"type": "create", "name": "Ana"}).encode()
    writer.write(encode_frame(FRAME_JSON, request))
    await writer.drain()
    _, payload = await read_frame(reader)
    welcome = json.loads(payload)
    print(welcome["type"], welcome["slot"], len(welcome["room"]["code"]))  # welcome 0 4
    print(registry.room_count)  # 1

    writer.close()
    server.close()
    await server.wait_closed()


asyncio.run(main())
```

O exemplo abre o servidor numa porta livre, conecta um cliente e cria uma
sala: quem cria fica no slot `0`, com um código de 4 caracteres.

!!! info "Você vem do `tempest-fastapi-sdk`?"
    Não troque nenhum import: o desenho é o SDK depender do `tempest-rooms` e
    continuar exportando os mesmos nomes de `tempest_fastapi_sdk.rooms`. O
    endpoint WebSocket continua lá. Veja
    [Vindo do tempest-fastapi-sdk](from-sdk.md).

## O que tem aqui

Todo nome público sai da raiz, `tempest_rooms`:

| Tema | Nomes principais |
| --- | --- |
| [Servidor TCP](recipes/tcp-server.md) | `serve_game_rooms_tcp`, `encode_frame`, `read_frame`, `FRAME_JSON`, `FRAME_BINARY` |
| [O protocolo](protocol.md) | `RoomSession`, `hello_message`, `ping_message`, `BROADCAST_SLOT` |
| [Regras, limites e contas](limits.md) | `RoomPolicy`, `RoomRegistry`, `RoomIdentity`, `IdentityResolver` |
| [Outro transporte](transport.md) | `RoomPeer`, `RoomSession` |

## Por onde começar

1. [Instalação](installation.md).
2. A receita do [servidor TCP](recipes/tcp-server.md), do servidor ao cliente.
3. [O protocolo](protocol.md), para escrever o cliente do seu jogo.
4. [Regras, limites e contas](limits.md), antes de abrir para a internet.

## Recapitulando

- `RoomRegistry` guarda as salas; `RoomPolicy` diz as regras.
- `serve_game_rooms_tcp` serve o protocolo em TCP, sem framework.
- A autoridade do jogo continua nos clientes.
