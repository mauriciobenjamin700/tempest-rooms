---
description: "Use quando o cliente do jogo fala TCP cru: sobe o servidor de salas em asyncio puro, sem framework, e mostra o cliente em Python e em Android."
---

# Servidor TCP

Esta receita sobe um servidor de salas num processo `asyncio`, sem framework
web, e conecta dois jogadores nele. Leia [O protocolo](../protocol.md) para a
lista completa de mensagens.

## Por que frames, e não bytes soltos

TCP é um fluxo de bytes sem fronteira de mensagem, e o servidor não conhece o
protocolo do seu jogo. Mesmo assim ele precisa saber onde uma mensagem acaba,
para repassá-la inteira. Por isso cada mensagem viaja num frame:

```text
[u32 tamanho, big-endian][u8 tipo][payload: tamanho bytes]
```

| Tipo | Constante | Payload |
| --- | --- | --- |
| `0` | `FRAME_JSON` | mensagem de controle, JSON em UTF-8 |
| `1` | `FRAME_BINARY` | relay binário: `[u8 slot][bytes do jogo]` |

O `tamanho` conta só o payload. Um frame acima de `max_frame_bytes` (64 KiB por
padrão) fecha a conexão antes de o servidor ler o corpo.

!!! info "A mensagem que chega pode ser maior que a que saiu"
    O servidor decodifica a mensagem JSON e a codifica de novo em ASCII antes de
    repassar: um `é` vai de 2 para 6 bytes, e no pior caso o texto fica 6 vezes
    maior. Por isso o `read_frame` aceita 394 240 bytes por padrão
    (`DEFAULT_MAX_READ_BYTES`, 6 × 64 KiB + 1024), e não 64 KiB. Se você subir o
    `max_frame_bytes` do servidor, passe `6 * max_frame_bytes + 1024` ao
    `read_frame`. Frame binário não cresce.

## O servidor

```python title="server.py"
# docs-example: skip (serves until interrupted)
import asyncio

from tempest_rooms import RoomPolicy, RoomRegistry, serve_game_rooms_tcp


async def main() -> None:
    """Serve the rooms until the process is interrupted."""
    registry = RoomRegistry(RoomPolicy(max_players=4, protocol_version="6"))
    server = await serve_game_rooms_tcp(
        registry,
        host="127.0.0.1",
        port=47200,
        max_connections=500,
        max_connections_per_host=32,
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
```

Rode com `python server.py`. `Ctrl+C` encerra na hora, mesmo com gente jogando:
o `close()` do servidor para de aceitar conexões e termina as que estão
abertas.

Os dois `max_connections` impedem que um cliente sozinho ocupe o servidor. Sem
eles não há teto; [Conexões abertas](../limits.md#conexoes-abertas) mostra como
escolher os valores.

O que ele faz em cada conexão:

- liga **`TCP_NODELAY`**: um jogo em lockstep manda um frame pequeno a cada
  tick, e o algoritmo de Nagle seguraria esse frame esperando mais dados;
- manda `{"type": "ping"}` a cada `heartbeat_seconds` (15 s por
  padrão); qualquer frame do cliente conta como sinal de vida, e
  `{"type": "pong"}` não tem resposta;
- fecha quem fica em silêncio por `heartbeat_timeout_seconds` (45 s); o lugar
  dele espera o `resume`;
- recusa um tipo de frame desconhecido ou um JSON inválido com `error`
  (`bad_request`), sem fechar.

O `ping` e a janela de reconexão rodam em segundo plano. Se um deles falhar por
um motivo que não seja a queda da conexão, o erro sai em `ERROR` no logger
`tempest_common.lifecycle`, com o rótulo `tempest-rooms ping` ou
`tempest-rooms grace window`. Os casos estão em
`tests/rooms/test_background_tasks.py`.

TCP cru não tem código de fechamento, então o servidor tenta avisar antes com
`{"type": "close", "code": ..., "reason": ...}`, em dois casos: `4409` quando o
jogador voltou por outra conexão, `4429` quando ela esgotou os
[erros de código e de token](../limits.md#limites-por-dono). Nos outros a
conexão acaba sem aviso: silêncio, frame maior que o `max_frame_bytes`, cliente
que parou de ler, conexão acima do teto e servidor encerrando. Os casos estão em
`tests/rooms/test_tcp_endings.py`.

!!! tip "Celulares na rede"
    `127.0.0.1` só aceita conexões da própria máquina. Para os celulares
    alcançarem o servidor, use `host="0.0.0.0"` numa rede que você controla.

## TLS, para abrir na internet

O `server.py` fala em claro: quem está no caminho lê o código da sala, o token
e o jogo. Passe um `SSLContext` e o próprio processo fala TLS:

```python title="server_tls.py"
# docs-example: skip (needs a certificate)
import asyncio
import ssl

from tempest_rooms import RoomPolicy, RoomRegistry, serve_game_rooms_tcp


async def main() -> None:
    """Serve the rooms in TLS until the process is interrupted."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain("fullchain.pem", "privkey.pem")
    server = await serve_game_rooms_tcp(
        RoomRegistry(RoomPolicy(max_players=4, protocol_version="6")),
        host="0.0.0.0",
        port=47200,
        max_connections=500,
        max_connections_per_host=32,
        ssl=context,
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
```

`fullchain.pem` e `privkey.pem` são os arquivos do seu certificado, com os nomes
que o certbot usa. O cliente conecta pelo nome que está no certificado, e o resto
do protocolo não muda: `asyncio.open_connection("salas.example.com", 47200, ssl=True)`.

!!! tip "Renove o certificado sem derrubar as salas"
    Chame `context.load_cert_chain(...)` de novo quando os arquivos mudarem. As
    conexões novas recebem o certificado novo, e quem está jogando continua.

!!! warning "Um proxy na frente esconde os clientes"
    Com um proxy TCP terminando o TLS (nginx `stream`, HAProxy), todos os
    jogadores chegam com o endereço dele e dividem os mesmos limites. Prefira o
    `ssl=`; se o proxy é obrigatório, leia
    [Atrás de um proxy](../limits.md#atras-de-um-proxy) antes.

## Dois jogadores numa sala

O exemplo abaixo é completo: sobe o servidor numa porta livre e faz o papel dos
dois aparelhos.

```python title="players.py"
import asyncio
import json
from typing import Any

from tempest_rooms import (
    FRAME_BINARY,
    FRAME_JSON,
    RoomPolicy,
    RoomRegistry,
    encode_frame,
    read_frame,
    serve_game_rooms_tcp,
)


class Player:
    """One TCP player speaking the framed room protocol."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.reader = reader
        self.writer = writer

    async def send(self, message: dict[str, Any]) -> None:
        """Send a control message."""
        self.writer.write(encode_frame(FRAME_JSON, json.dumps(message).encode()))
        await self.writer.drain()

    async def send_bytes(self, data: bytes) -> None:
        """Send a binary relay frame."""
        self.writer.write(encode_frame(FRAME_BINARY, data))
        await self.writer.drain()

    async def until(self, kind: str) -> dict[str, Any]:
        """Read frames until a control message of ``kind`` arrives."""
        while True:
            frame_kind, payload = await read_frame(self.reader)
            if frame_kind == FRAME_JSON:
                message: dict[str, Any] = json.loads(payload)
                if message["type"] == kind:
                    return message

    async def binary(self) -> bytes:
        """Read frames until a binary one arrives."""
        while True:
            frame_kind, payload = await read_frame(self.reader)
            if frame_kind == FRAME_BINARY:
                return payload


async def main() -> None:
    """Two devices meet over TCP and swap one tick of input."""
    registry = RoomRegistry(RoomPolicy(max_players=4, protocol_version="6"))
    server = await serve_game_rooms_tcp(registry, port=0)
    port: int = server.sockets[0].getsockname()[1]

    host = Player(*await asyncio.open_connection("127.0.0.1", port))
    guest = Player(*await asyncio.open_connection("127.0.0.1", port))
    await host.send({"type": "create", "name": "Ana", "version": "6"})
    code: str = (await host.until("welcome"))["room"]["code"]
    await guest.send({"type": "join", "code": code, "name": "Bia", "version": "6"})
    print("convidado no slot", (await guest.until("welcome"))["slot"])  # convidado no slot 1

    tick, bits = (7).to_bytes(4, "big"), (16).to_bytes(2, "big")
    await guest.send_bytes(bytes([0]) + tick + bits)
    received = await host.binary()
    print("anfitrião recebeu", received.hex(" "))  # anfitrião recebeu 01 00 00 00 07 00 10

    host.writer.close()
    guest.writer.close()
    server.close()
    await server.wait_closed()


asyncio.run(main())
```

O convidado mandou o input do tick 7 para o slot `0` (o anfitrião), e o
anfitrião recebeu com o primeiro byte trocado pelo slot de quem mandou (`01`).

!!! tip "O mesmo cliente serve de teste"
    A classe `Player` é um convidado falso para testar o jogo sem um segundo
    aparelho.

## No Android

O canal embrulha cada mensagem do jogo num frame e abre cada frame recebido.
Este trecho não é executado pela suíte:

```kotlin
class RoomChannel(host: String, port: Int) {
    private val socket = Socket().apply {
        tcpNoDelay = true
        connect(InetSocketAddress(host, port), 5_000)
    }
    private val input = DataInputStream(BufferedInputStream(socket.getInputStream()))
    private val output = DataOutputStream(BufferedOutputStream(socket.getOutputStream()))

    @Synchronized
    fun sendControl(json: String) = writeFrame(0, json.toByteArray(Charsets.UTF_8))

    // Uma mensagem do jogo para um slot (0xFF = todos os outros).
    @Synchronized
    fun sendGame(toSlot: Int, message: ByteArray) =
        writeFrame(1, byteArrayOf(toSlot.toByte()) + message)

    private fun writeFrame(kind: Int, payload: ByteArray) {
        output.writeInt(payload.size)   // big-endian, como o servidor espera
        output.writeByte(kind)
        output.write(payload)
        output.flush()
    }

    // Bloqueia até o próximo frame: (tipo, payload).
    fun readFrame(): Pair<Int, ByteArray> {
        val size = input.readInt()
        val kind = input.readUnsignedByte()
        val payload = ByteArray(size).also { input.readFully(it) }
        return kind to payload
    }
}
```

Um frame de tipo `1` traz `[slot de quem mandou][mensagem do jogo]`. Um de tipo
`0` é controle: guarde `player_id`, `resume_token` e o código do `welcome`,
trate `player_disconnected` e responda o `ping` com `pong` quando o jogo estiver
parado no menu. Se a conexão acabar no meio da partida, abra outra e tente o
`resume`, menos depois de um `close` com `4409`: o jogador já está em outra
conexão.

Com o servidor em TLS, só o socket muda:

```kotlin
private val socket = (SSLSocketFactory.getDefault().createSocket() as SSLSocket).apply {
    tcpNoDelay = true
    connect(InetSocketAddress(host, port), 5_000)
    sslParameters = sslParameters.apply { endpointIdentificationAlgorithm = "HTTPS" }
    startHandshake()
}
```

!!! warning "Não tire a linha do `endpointIdentificationAlgorithm`"
    Sem ela, o `SSLSocket` confere se o certificado é válido, mas não se ele é
    do **seu** servidor: aceita o de qualquer outro nome.

## Recapitulando

- `serve_game_rooms_tcp(registry, ...)` serve as salas em `asyncio` puro.
- Cada mensagem vai num frame `[u32 tamanho][u8 tipo][payload]`.
- `TCP_NODELAY`, ping e queda por silêncio vêm prontos.
- Pela internet, passe `ssl=`: o processo fala TLS sem proxy na frente.
- `encode_frame` e `read_frame` montam um cliente em poucas linhas.
