---
description: "Use para configurar o servidor de salas: RoomPolicy, limites por dono, de códigos errados e de conexões, conta com identity_resolver, jogador que parou de ler e processo único."
---

# Regras, limites e contas

O `RoomRegistry` guarda as salas; o `RoomPolicy` diz as regras que todas
seguem.

| Campo | Padrão | O que faz |
| --- | --- | --- |
| `max_players` | `4` | Lugares por sala, de 2 a 254 |
| `protocol_version` | `None` | Versão que todo cliente anuncia; outra é recusada com `version_mismatch` |
| `reconnect_grace_seconds` | `10.0` | Quanto o lugar de quem caiu espera; `0` libera na hora |
| `messages_per_second` / `burst` | `120.0` / `240` | Taxa de relay por jogador, `send` e binário juntos |
| `control_messages_per_second` / `control_burst` | `120.0` / `240` | Taxa por conexão de todo o resto: `echo`, `pong`, `create`, `start` e qualquer frame recusado |
| `max_rooms` | `1000` | Salas abertas no servidor |
| `code_length` | `4` | Caracteres do código, de 4 a 12 |
| `lock_when_playing` | `True` | Recusa `join` com a sala em `playing` (o `resume` passa) |
| `allowed_message_types` | `None` | Lista dos `data.type` que o `send` aceita |
| `max_name_length` | `24` | Caracteres guardados do nome |

Acima de uma das duas taxas, a mensagem é descartada e a conexão continua. Quem
mandou recebe `rate_limited` no máximo uma vez por segundo de cada taxa, e nada
pelas que ficaram no meio. O padrão do controle é o dobro do que gasta um
cliente que mede a latência com um `echo` a cada quadro de um jogo a 60 fps, e a
rajada aceita de uma vez 3 s desse cliente presos na rede. Os casos estão em
`tests/rooms/test_control_rate.py`.

## Limites por dono

Sem limite, um cliente sozinho abriria as `max_rooms` salas, ou chutaria
códigos até cair na sala de alguém. Os dois são cobrados de um **dono**: a
conta, quando há `identity_resolver`; senão, o `client_key` que o transporte
passa. O servidor TCP passa o endereço do cliente e, em IPv6, a rede `/64`
dele: quem tem uma rede dessas escolhe o resto do endereço, e apareceria como
um dono novo a cada conexão.

| Campo | Padrão | O que faz |
| --- | --- | --- |
| `max_rooms_per_owner` | `8` | Salas abertas por dono; além disso, `create` responde `too_many_rooms` |
| `max_failed_joins` | `5` | Erros por conexão, de código e de [token](#conta-em-vez-de-convidado); a tentativa seguinte responde `too_many_attempts` e a conexão fecha com `4429` |
| `max_failed_joins_per_owner` | `20` | Códigos errados por dono em `failed_join_window_seconds` (`60`), somando as conexões dele |

```python
import asyncio
from typing import Any

from tempest_rooms import RoomPolicy, RoomRegistry, RoomSession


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
    registry = RoomRegistry(RoomPolicy(max_rooms_per_owner=1))
    first, second = LastMessage(), LastMessage()
    await RoomSession(registry, first, client_key="203.0.113.7").handle_json(
        {"type": "create"}
    )
    print(first.message["type"])  # welcome
    await RoomSession(registry, second, client_key="203.0.113.7").handle_json(
        {"type": "create"}
    )
    print(second.message["code"])  # too_many_rooms


asyncio.run(main())
```

A sala conta para quem a criou até ela fechar, mesmo que ele já tenha saído e
os outros jogadores continuem lá.

`None` desliga cada limite. Os casos estão em
`tests/rooms/test_abuse_limits.py`.

## Conexões abertas

Os limites por dono contam salas e códigos errados. Uma conexão que só responde
`pong` não gasta nenhum dos dois: sem teto, um cliente sozinho abre conexões
até acabarem os descritores de arquivo do processo, e ninguém mais entra. O teto
é argumento do `serve_game_rooms_tcp`:

| Argumento | Padrão | O que faz |
| --- | --- | --- |
| `max_connections` | `None` | Conexões ao mesmo tempo no servidor |
| `max_connections_per_host` | `None` | Conexões ao mesmo tempo por endereço, ou por rede `/64` em IPv6 |

```python
import asyncio
import json

from tempest_rooms import RoomRegistry, read_frame, serve_game_rooms_tcp


async def main() -> None:
    """Connect twice from one address to a server that takes one."""
    server = await serve_game_rooms_tcp(
        RoomRegistry(), port=0, max_connections=500, max_connections_per_host=1
    )
    port: int = server.sockets[0].getsockname()[1]
    first, first_writer = await asyncio.open_connection("127.0.0.1", port)
    _, hello = await read_frame(first)
    print(json.loads(hello)["type"])  # hello
    second, second_writer = await asyncio.open_connection("127.0.0.1", port)
    print(await second.read())  # b''
    first_writer.close()
    second_writer.close()
    server.close()
    await server.wait_closed()


asyncio.run(main())
```

A conexão acima do teto fecha na hora, sem `hello`. O motivo sai no log
`tempest_rooms.tcp`, em `INFO`, sem o endereço do cliente.

Para escolher os valores:

- **`max_connections`**: fique algumas centenas abaixo do limite de descritores
  do processo (`ulimit -n`), porque a conexão recusada ocupa um por um instante.
  O systemd dá 1024 a um serviço que não muda o `LimitNOFILE`; com ele, `500`
  aguenta uma rajada de centenas de conexões recusadas.
- **`max_connections_per_host`**: `32` são as 8 salas de 4 jogadores que os
  padrões deixam um dono abrir. Deixe folga: quem perdeu a rede volta por uma
  conexão nova, e a antiga ocupa o lugar até o servidor notar o silêncio
  (`heartbeat_timeout_seconds`, 45 s). Operadora de celular põe muitos clientes
  atrás de um IPv4 só; se eles são o seu público, suba o valor.

Os casos estão em `tests/rooms/test_tcp_connection_limits.py`.

!!! warning "Com `ssl=`, o teto só vale depois do handshake"
    Uma conexão entra na conta quando termina o handshake TLS. Até lá ela ocupa
    um descritor, por no máximo 10 s, e nenhum dos dois tetos a vê: quem abre
    conexões e fica mudo ainda esgota o processo. Limite também as conexões
    novas por endereço no firewall da máquina.

## Atrás de um proxy

O jeito de abrir o servidor TCP na internet é o `ssl=`
([receita](recipes/tcp-server.md#tls-para-abrir-na-internet)), sem proxy: o
servidor vê o endereço de cada cliente, e os limites separam um do outro.

Com um proxy TCP na frente, todos os convidados chegam com o endereço dele e
viram **um dono só**. Com os padrões:

- o servidor inteiro abre 8 salas, e a nona recebe `too_many_rooms`;
- 20 códigos errados de um cliente fecham o `join` de todos, até de quem tem o
  código certo, por até 60 s, e ele pode repetir;
- o `max_connections_per_host` conta todo mundo junto.

Se o proxy é obrigatório:

1. **Exija conta**, com `identity_resolver`. O dono passa a ser a conta, e os
   limites por dono voltam a separar os jogadores.
2. **Passe `max_connections_per_host=None`** e limite as conexões por endereço
   no proxy, que é quem enxerga o cliente.

!!! warning "Só tirar os limites não resolve"
    Com `None` em `max_rooms_per_owner` e `max_failed_joins_per_owner` e sem
    exigir conta, um cliente sozinho abre as 1000 salas do `max_rooms`, e o
    próximo jogador recebe `server_full`.

O servidor não lê o cabeçalho PROXY (`send-proxy` no HAProxy, `proxy_protocol`
no nginx): com ele ligado, toda conexão fecha no primeiro frame.

## Conta em vez de convidado

Sem configuração, todo jogador é convidado: o servidor sorteia o `player_id` e
usa o nome que o cliente mandou. Para exigir conta, passe um
`identity_resolver`: uma função async que troca o token por um `RoomIdentity`,
ou `None` quando ele não vale.

```python
import asyncio

from tempest_rooms import RoomIdentity, RoomRegistry, UnauthorizedError

ACCOUNTS: dict[str, RoomIdentity] = {
    "secret-of-ana": RoomIdentity(player_id="42", name="Ana"),
}


async def resolve(token: str) -> RoomIdentity | None:
    """Return the account a token belongs to, or ``None``."""
    return ACCOUNTS.get(token)


async def main() -> None:
    registry = RoomRegistry(identity_resolver=resolve)
    print(registry.requires_identity)  # True
    identity = await registry.identify("secret-of-ana")
    print(identity)  # RoomIdentity(player_id='42', name='Ana')
    try:
        await registry.identify("guess")
    except UnauthorizedError as error:
        print(error.code)  # unauthorized


asyncio.run(main())
```

O mesmo jogador que entra de novo na sala assume o lugar dele, e a conexão
antiga fecha com `4409`.

No TCP, o token vai no campo `token` do `create` ou do `join`; faltando ou
inválido, a resposta é `error` com `unauthorized`. O servidor lê o token até
aceitar um. Daí em diante a conexão é daquela conta, e nenhum outro é lido:

- **A conexão abre sem token, e fica aberta.** Quem nunca manda um não entra em
  sala nenhuma, mas ocupa uma conexão: o teto disso é o
  [`max_connections`](#conexoes-abertas).
- **O vencimento do token não encerra a conexão.** Quem entrou com um token de
  um minuto joga além dele, abre outra sala sem mandar token e volta com
  `resume` depois de uma queda.
- **Token recusado conta no `max_failed_joins`**, junto com os códigos errados.
  Uma conexão nova recomeça a conta. Se o seu resolver consulta um banco, limite
  também as conexões novas por endereço no firewall.

Os casos estão em `tests/rooms/test_tcp_accounts.py`.

!!! danger "Token de quê?"
    Se a sua autenticação assina com o mesmo segredo o access token, o refresh
    token e o de segundo fator pendente, confira o tipo do token no resolver.
    Decodificar e devolver o `sub` deixa entrar quem ainda não passou do
    segundo fator. No FastAPI, o `make_jwt_room_identity_resolver` do
    `tempest-fastapi-sdk` já faz essa conferência.

## Jogador que parou de ler

Um celular que congelou sem fechar a conexão para de ler, o buffer enche e a
escrita seguinte ficaria parada. O `RoomRegistry` escreve para todos ao mesmo
tempo e limita cada escrita a `send_timeout` (padrão `5.0` segundos). Quem
estoura **sai da sala na hora**, sem janela de reconexão: os outros recebem
`player_left` e, se era o anfitrião, `host_changed`. A conexão dele é fechada
com `1013` (`SLOW_CONSUMER_CLOSE_CODE`), que o cliente TCP não recebe: o aviso
ficaria atrás dos dados que ele não leu, e ele só vê a conexão acabar. Os casos
estão em `tests/rooms/test_send_timeout.py` e
`tests/rooms/test_tcp_endings.py`. `RoomRegistry(send_timeout=None)` espera o
tempo que a escrita levar.

O servidor TCP limita também o que ele mesmo responde (`welcome`, `echo`,
`ping`): quem deixa a conexão cheia por 5 segundos é desconectado, mesmo que
continue mandando, e o lugar dele espera o `resume`, como em qualquer queda. Se
o `send_timeout` for maior que isso, vale o `send_timeout`; se for `None`, vale
o `heartbeat_timeout_seconds`. Os casos estão em
`tests/rooms/test_tcp_stalled_client.py`.

## Um processo só

!!! warning "As salas vivem na memória de um processo"
    Todos os jogadores de uma sala precisam chegar à **mesma réplica**: rode
    uma réplica, ou separe por código da sala. Reiniciar o processo encerra as
    salas abertas.

## Recapitulando

- `RoomPolicy` tem os limites da sala, do servidor e do dono.
- `max_connections` e `max_connections_per_host` são o teto do servidor TCP; sem
  eles, um cliente ocupa todas as conexões.
- Com `identity_resolver`, a sala exige conta; sem ele, todos são convidados.
- Pela internet, use o `ssl=` do servidor TCP; atrás de um proxy, exija conta.
- Quem para de ler sai da sala sem segurar os outros.
