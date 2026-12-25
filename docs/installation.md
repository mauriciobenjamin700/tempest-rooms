---
description: "Como instalar o tempest-rooms com uv ou pip, o que vem na base e como conferir que nenhum framework web veio junto."
---

# Instalação

```bash
uv add tempest-rooms
```

ou

```bash
pip install tempest-rooms
```

Python 3.12 ou mais novo.

## O que vem na base

| Pacote | Para quê |
| --- | --- |
| `tempest-common` | a comparação em tempo constante do `resume_token`, as tarefas em segundo plano e a raiz preguiçosa do pacote |

O resto é a stdlib (`asyncio`, `socket`, `struct`). Não há extra.

## Conferindo a instalação

```python
import sys

import tempest_rooms
from tempest_rooms import RoomRegistry, serve_game_rooms_tcp

print(RoomRegistry().room_count)  # 0
print(callable(serve_game_rooms_tcp))  # True
print(sorted({"fastapi", "starlette", "sqlalchemy"} & set(sys.modules)))  # []
print(isinstance(tempest_rooms.__version__, str))  # True
```

A terceira linha mostra que nenhum framework foi importado para ter o
servidor TCP.

## Recapitulando

- `uv add tempest-rooms`, sem extra.
- A única dependência direta é o `tempest-common`.
- O endpoint WebSocket do FastAPI é do `tempest-fastapi-sdk`.
