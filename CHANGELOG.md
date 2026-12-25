# Changelog

Todas as mudanças relevantes deste pacote. O formato segue o
[Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e o versionamento,
o [SemVer](https://semver.org/lang/pt-BR/).

## [Unreleased]

## [0.1.1] — 2026-12-25

### Corrigido

- A tarefa que libera o lugar de quem caiu, no fim do
  `reconnect_grace_seconds`, fica referenciada até terminar. Com
  `send_timeout=None` e um jogador que nunca acabava de receber o `player_left`,
  o coletor de lixo a destruía no meio
  (`tests/rooms/test_background_tasks.py`).
- Uma falha inesperada nela ou no `ping` do servidor TCP sai em `ERROR` no logger
  `tempest_common.lifecycle`, com o rótulo `tempest-rooms grace window` ou
  `tempest-rooms ping`. Antes, a primeira aparecia como "Task exception was never
  retrieved", e a do `ping` não aparecia. Conexão que caiu não gera linha
  nenhuma (`tests/rooms/test_background_tasks.py`).

### Alterado

- Piso `tempest-common>=0.7.1`, a primeira versão no PyPI com o
  `spawn_background`.

## [0.1.0] — 2026-12-24

Primeira versão. O núcleo do servidor de salas veio do
`tempest_fastapi_sdk.rooms` do `tempest-fastapi-sdk` (commit `aea712a7`, issue
[tempest-fastapi-sdk#1239](https://github.com/mauriciobenjamin700/tempest-fastapi-sdk/issues/1239)),
com os mesmos nomes, códigos de erro e mensagens. As assinaturas só ganharam
parâmetros opcionais e, no `read_frame`, um padrão maior.

### Adicionado

- Pacote `tempest_rooms`, com todo nome público exportado da raiz de forma
  preguiçosa: `import tempest_rooms` não carrega nenhum submódulo
  (`tests/test_lazy_init_guard.py`).
- Módulos: `registry`, `session`, `tcp`, `policy`, `errors` e `snapshots`.
- `serve_game_rooms_tcp` roda sem framework web: uma partida inteira (criar,
  entrar, relay binário, queda e `resume`) passa num interpretador que recusa
  `fastapi`, `starlette`, `uvicorn`, `websockets`, `sqlalchemy` e o próprio SDK
  (`tests/rooms/test_tcp_without_framework.py`).
- Servidor TCP:
  - `ssl` recebe um `SSLContext` e serve TLS sem proxy na frente
    (`tests/rooms/test_tcp_tls.py`);
  - `max_connections` e `max_connections_per_host` (`None` por padrão, sem teto)
    limitam as conexões abertas. A que passa do teto fecha antes do `hello`
    (`tests/rooms/test_tcp_connection_limits.py`);
  - o `close()` do objeto devolvido termina também as conexões vivas, então
    `Ctrl+C` no `server.py` da receita e o SIGTERM num uvicorn com o servidor no
    lifespan encerram o processo com gente jogando. O objeto é um
    `asyncio.Server`, também sob `uvloop` (`tests/rooms/test_tcp_shutdown.py`);
  - quem para de ler é desconectado depois de 5 s com a conexão cheia, ou do
    `send_timeout` do `RoomRegistry`, se for maior
    (`tests/rooms/test_tcp_stalled_client.py`);
  - o dono de um convidado em IPv6 é a rede `/64` dele
    (`tests/rooms/test_tcp_owner.py`).
- Limites por conexão, em qualquer transporte:
  - `RoomPolicy.control_messages_per_second` e `control_burst` (120 e 240) valem
    para tudo que não é relay: `echo`, `pong`, `create`, `start` e qualquer frame
    recusado. O excesso é descartado, com um `rate_limited` por segundo
    (`tests/rooms/test_control_rate.py`);
  - `max_failed_joins` conta também o token que o `identity_resolver` recusou
    (`tests/rooms/test_tcp_accounts.py`).
- `NaN`, `Infinity`, número que estoura para infinito (`1e999`) e JSON aninhado
  além do que o interpretador decodifica respondem `bad_request` a quem mandou, e
  os outros jogadores não recebem nada. O `relay_json` chamado direto levanta
  `BadRequestError` (`tests/rooms/test_strict_json.py`).
- O nome do jogador é cortado em `max_name_length * 8` caracteres antes da
  normalização NFC, então o custo de um nome não depende do tamanho do frame
  (`tests/rooms/test_registry.py`).
- `read_frame` aceita por padrão 394 240 bytes (`DEFAULT_MAX_READ_BYTES`): o maior
  frame que outro jogador faz um servidor com os limites padrão mandar. O
  servidor recodifica a mensagem em ASCII ao repassar, e ela chega até 6 vezes
  maior do que entrou (`tests/rooms/test_tcp.py`).
- `RoomSession` aceita `pong`, sem resposta, e `handle_invalid(reason)` recebe do
  transporte o frame que não virou mensagem.
- Base: `tempest-common>=0.6.0`, sem extra.

### Diferente do SDK

- Os loggers se chamam `tempest_rooms.registry` e `tempest_rooms.tcp`.
- `serve_game_rooms_tcp` recusa `heartbeat_seconds` igual a 0 com `ValueError`
  (`tests/rooms/test_tcp.py`).
- `make_game_room_router`, `WebSocketRoomPeer`, `peer_address`,
  `make_jwt_room_identity_resolver`, `DEFAULT_GAME_ROOM_PATH` e
  `UNAUTHORIZED_CLOSE_CODE` continuam no SDK: dependem do FastAPI ou do
  `JWTUtils` dele.
