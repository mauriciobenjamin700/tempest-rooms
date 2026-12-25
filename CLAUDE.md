# CLAUDE.md — tempest-rooms

Pacote PyPI público com o **núcleo do servidor de salas multiplayer** do
`tempest-fastapi-sdk` (`tempest_fastapi_sdk.rooms`), sem framework, para um
servidor de jogo que só fala TCP (issue #1239 do SDK). Segue as regras do SDK
— leia o `CLAUDE.md`, o `tests/CLAUDE.md` e o `docs/CLAUDE.md` do repositório
`tempest-fastapi-sdk` — e o global. Aqui fica só o que difere. Base:
`tempest-common`.

## O que é diferente do SDK

- **Nenhum import de framework.** Nada de `fastapi`, `starlette`,
  `sqlalchemy`, `alembic` ou `tempest_fastapi_sdk`, nem transitivo, nem num
  `try` no topo do módulo. Guards: `tests/test_no_framework_import_guard.py`
  (todo módulo, em subprocesso) e
  `tests/rooms/test_tcp_without_framework.py` (serve uma partida inteira com
  os frameworks recusados, porque import dentro de função só aparece quando a
  função roda).
- **Os nomes públicos são os do SDK**, e o SDK reexporta **os mesmos
  objetos** (`tempest_fastapi_sdk.rooms.X is tempest_rooms.X`). Renomear aqui
  quebra o SDK: trate como quebra de API e coordene com ele. Os `code` e as
  mensagens de erro também são contrato: cliente de jogo decide pelo `code`.
- **O protocolo é contrato com clientes já instalados.** Frame TCP
  (`FRAME_HEADER`), `type` das mensagens e códigos de fechamento não mudam sem
  coordenar com quem escreveu o cliente (Android, navegador).
- **A raiz é o pacote inteiro:** `from x import Y as Y` no bloco
  `TYPE_CHECKING` + `_LAZY_ATTRIBUTES` + `__all__`. Guard:
  `tests/test_lazy_init_guard.py`.
- **`RoomError` não herda do `TempestError`.** Ele nunca vira resposta HTTP: é
  uma mensagem do protocolo. Era assim no SDK e continua.
- **O que é borda fica no SDK:** `websocket.py` (`make_game_room_router`,
  `WebSocketRoomPeer`, `make_jwt_room_identity_resolver`...) e os testes que
  sobem FastAPI, inclusive o que junta TCP e WebSocket na mesma sala.
- **Teste de exemplo de doc roda de verdade**
  (`tests/test_docs_examples_guard.py`): cada bloco `python` executa, confere
  o `print(...)  # saída` e passa `mypy --strict`. Só pulam os dois servidores
  que servem para sempre (`recipes/tcp-server`) e o bloco que precisa do SDK
  (`from-sdk`), que rodam com um jogador conectado em
  `tests/rooms/test_documented_servers.py`.

## Estado compartilhado

Mora aqui e o SDK reexporta, nunca copia: `session._CLOSING` (tarefas de
desconexão em andamento). As salas ficam no `RoomRegistry` que a aplicação
cria, não no módulo.

`registry.py` está perto do teto de 1000 linhas
(`tests/test_file_size_guard.py`): comportamento novo nasce em outro módulo.

## Conversão a partir do SDK

Ao portar uma mudança de `tempest_fastapi_sdk/rooms/` para cá: troque
`tempest_fastapi_sdk.rooms` por `tempest_rooms` e
`tempest_fastapi_sdk.utils._constant_time` por
`tempest_common.security.constant_time`. Porte o teste junto para
`tests/rooms/`. O que depende de FastAPI não vem.

## Release

Igual ao `tempest-common`, local: `make release VERSION=X.Y.Z SUBJECT="..."`
→ `git push origin main && git push origin vX.Y.Z` → `make publish
VERSION=X.Y.Z` → `make docs-deploy`. O token do PyPI (do projeto
`tempest-rooms`) é digitado no prompt oculto ou chega por uma linha do stdin e
**nunca é exportado**: o script recusa começar com `UV_PUBLISH_TOKEN` no
ambiente (também com `DRY_RUN=1`), porque o audit, o build e o `twine` rodam
código que o `uv.lock` não fixa e leriam o token pelo `/proc/<pid>/environ`.
Ele fica em memória e só o filho `uv publish` o recebe; todo outro filho nasce
sem a variável e com `/dev/null` no stdin, e o smoke da publicação instala as
dependências de um `uv export --locked` com `--require-hashes` e a wheel com
`--no-deps`. Guards: `tests/test_publish_guard.py` e
`tests/test_publish_token_guard.py` (porte do SDK, auditoria run-2). `make
publish DRY_RUN=1` ensaia sem token. `make smoke` instala o wheel numa venv
limpa e roda `scripts/smoke.py` (frameworks recusados, raiz sem submódulo, todo
módulo importa, uma sala criada por TCP). Sem `.github/workflows/` e sem
Dependabot (`tests/test_release_flow_guard.py`); o Actions do repo fica ligado
só para o `pages-build-deployment` do Pages.

Nada publicado leva este arquivo, e-mail de autor ou caminho de máquina
(`tests/test_published_metadata_guard.py`).
