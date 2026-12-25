---
description: "Use para servir as salas do tempest-rooms sobre outro transporte (fila, WebSocket de outra biblioteca): implemente RoomPeer e entregue os frames ao RoomSession."
---

# Outro transporte

O servidor TCP é um adaptador fino. O protocolo mora no `RoomSession`, que não
sabe o que é um socket. Para servir as mesmas salas sobre outra coisa você
escreve duas pontas:

- um **`RoomPeer`**: três métodos para o servidor falar com o cliente
  (`send_json`, `send_bytes`, `close`);
- um laço de leitura que entrega cada frame ao **`RoomSession`**
  (`handle_text` ou `handle_json` para controle, `handle_binary` para bytes) e
  chama `close()` quando a conexão cai.

```python
import asyncio
from typing import Any

from tempest_rooms import RoomRegistry, RoomSession


class QueuePeer:
    """A connection that delivers to a queue instead of a socket."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[dict[str, Any] | bytes] = asyncio.Queue()

    async def send_json(self, message: dict[str, Any], /) -> None:
        await self.inbox.put(message)

    async def send_bytes(self, data: bytes, /) -> None:
        await self.inbox.put(data)

    async def close(self, code: int, reason: str, /) -> None:
        await self.inbox.put({"type": "close", "code": code, "reason": reason})

    async def control(self) -> dict[str, Any]:
        """Return the next control message."""
        message = await self.inbox.get()
        assert isinstance(message, dict)
        return message


async def main() -> None:
    registry = RoomRegistry()
    ana, bia = QueuePeer(), QueuePeer()
    host = RoomSession(registry, ana, client_key="ana")
    guest = RoomSession(registry, bia, client_key="bia")

    await host.handle_text('{"type": "create", "name": "Ana"}')
    code: str = (await ana.control())["room"]["code"]
    await guest.handle_json({"type": "join", "code": code, "name": "Bia"})
    print((await bia.control())["slot"])  # 1
    print((await ana.control())["type"])  # player_joined

    await guest.handle_binary(bytes([0]) + b"tick")
    print(await ana.inbox.get())  # b'\x01tick'

    await guest.close()
    print((await ana.control())["type"])  # player_disconnected


asyncio.run(main())
```

O convidado mandou `00` + `tick` (destino: slot `0`) e o anfitrião recebeu
`01` + `tick`: o servidor troca o primeiro byte pelo slot de quem mandou.

!!! tip "O mesmo peer serve de teste"
    Com o `QueuePeer` você testa o cliente do jogo contra o servidor de
    verdade, sem porta e sem rede.

## O que o transporte precisa fazer

- **Mandar o `hello`** ao conectar: `hello_message(registry,
  heartbeat_seconds)`.
- **Mandar o `ping`** na cadência que o `hello` anunciou: `ping_message()`. O
  `RoomSession` não derruba quem fica em silêncio: esse prazo é do transporte.
- **Entregar todo frame ao `RoomSession`**, o `pong` inclusive: ele não tem
  resposta, mas conta na [taxa de controle](limits.md) da conexão. O frame que
  não dá para decodificar vai em `handle_invalid(motivo)`.
- **Encerrar a conexão no `close(code, reason)`** do peer. Os códigos são
  `4409` (o jogador voltou por outra conexão), `4429` (esgotou as tentativas) e
  `1013` (parou de ler).
- **Limitar o tamanho do frame** antes de ler o corpo.
- **Passar `client_key`** (o endereço do cliente, por exemplo): é de quem os
  [limites por dono](limits.md#limites-por-dono) são cobrados quando não há
  conta. Sem ele, o convidado não é cobrado de ninguém.

!!! info "Um envio por mensagem"
    Se o peer também tiver `async def send_text(self, text: str, /)`, um aviso
    para a sala inteira é codificado em JSON uma vez só e entregue por ele. Sem
    o método, o `dict` chega por `send_json`.

## Recapitulando

- `RoomPeer` fala com o cliente, `RoomSession` ouve.
- `hello`, `ping`, prazo de silêncio e tamanho máximo são do transporte.
- Todos os transportes que dividem um `RoomRegistry` dividem as salas.
