"""Online multiplayer rooms without a framework: a relay server for games.

The framework-free core of ``tempest_fastapi_sdk.rooms``, for a plain
``asyncio`` program. ``tempest-fastapi-sdk`` is meant to re-export these same
objects (``tempest_fastapi_sdk.rooms.RoomRegistry is
tempest_rooms.RoomRegistry``), never copies of them.

The server groups players into rooms joined by a short code, tells them who
the host is, relays their messages (JSON or opaque game bytes) stamped with
the sender it knows, and keeps a dropped player's seat for a grace window.
It never simulates the game: authority stays with the clients (a lockstep
simulation everyone runs, or a host that runs the world).

* :class:`RoomRegistry` + :class:`RoomPolicy` -- the rooms, in this process.
* :func:`serve_game_rooms_tcp` -- the room protocol over raw TCP;
  :func:`encode_frame` / :func:`read_frame` build a client for it.
* :class:`RoomSession` + :class:`RoomPeer` -- the protocol without a
  transport, to serve the same rooms over anything else.
* :class:`RoomError` and its subclasses -- the refusals, each with a stable
  ``code``.

The WebSocket endpoint (``make_game_room_router``, ``WebSocketRoomPeer`` and
the JWT identity resolver) stays in ``tempest-fastapi-sdk``: it needs
FastAPI, which this package never imports.

Names load on first access (PEP 562) through :func:`__getattr__`, so
``import tempest_rooms`` imports none of the submodules it re-exports. Type
checkers read the names from the ``TYPE_CHECKING`` block.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tempest_common.lazy import load_lazy_attribute

if TYPE_CHECKING:
    from tempest_rooms.errors import AlreadyInRoomError as AlreadyInRoomError
    from tempest_rooms.errors import BadRequestError as BadRequestError
    from tempest_rooms.errors import MessageNotAllowedError as MessageNotAllowedError
    from tempest_rooms.errors import NotHostError as NotHostError
    from tempest_rooms.errors import NotInRoomError as NotInRoomError
    from tempest_rooms.errors import PlayerNotFoundError as PlayerNotFoundError
    from tempest_rooms.errors import ProtocolVersionError as ProtocolVersionError
    from tempest_rooms.errors import RateLimitedError as RateLimitedError
    from tempest_rooms.errors import ResumeRejectedError as ResumeRejectedError
    from tempest_rooms.errors import RoomError as RoomError
    from tempest_rooms.errors import RoomFullError as RoomFullError
    from tempest_rooms.errors import RoomInMatchError as RoomInMatchError
    from tempest_rooms.errors import RoomNotFoundError as RoomNotFoundError
    from tempest_rooms.errors import ServerFullError as ServerFullError
    from tempest_rooms.errors import TooManyAttemptsError as TooManyAttemptsError
    from tempest_rooms.errors import TooManyRoomsError as TooManyRoomsError
    from tempest_rooms.errors import UnauthorizedError as UnauthorizedError
    from tempest_rooms.policy import (
        TOO_MANY_ATTEMPTS_CLOSE_CODE as TOO_MANY_ATTEMPTS_CLOSE_CODE,
    )
    from tempest_rooms.registry import BROADCAST_SLOT as BROADCAST_SLOT
    from tempest_rooms.registry import (
        DEFAULT_SEND_TIMEOUT_SECONDS as DEFAULT_SEND_TIMEOUT_SECONDS,
    )
    from tempest_rooms.registry import REPLACED_CLOSE_CODE as REPLACED_CLOSE_CODE
    from tempest_rooms.registry import ROOM_CODE_ALPHABET as ROOM_CODE_ALPHABET
    from tempest_rooms.registry import (
        SLOW_CONSUMER_CLOSE_CODE as SLOW_CONSUMER_CLOSE_CODE,
    )
    from tempest_rooms.registry import IdentityResolver as IdentityResolver
    from tempest_rooms.registry import Room as Room
    from tempest_rooms.registry import RoomIdentity as RoomIdentity
    from tempest_rooms.registry import RoomMember as RoomMember
    from tempest_rooms.registry import RoomPeer as RoomPeer
    from tempest_rooms.registry import RoomPolicy as RoomPolicy
    from tempest_rooms.registry import RoomRegistry as RoomRegistry
    from tempest_rooms.session import RoomSession as RoomSession
    from tempest_rooms.session import hello_message as hello_message
    from tempest_rooms.session import ping_message as ping_message
    from tempest_rooms.snapshots import RoomPlayerDict as RoomPlayerDict
    from tempest_rooms.snapshots import RoomSnapshotDict as RoomSnapshotDict
    from tempest_rooms.snapshots import RoomState as RoomState
    from tempest_rooms.tcp import DEFAULT_MAX_FRAME_BYTES as DEFAULT_MAX_FRAME_BYTES
    from tempest_rooms.tcp import DEFAULT_MAX_READ_BYTES as DEFAULT_MAX_READ_BYTES
    from tempest_rooms.tcp import FRAME_BINARY as FRAME_BINARY
    from tempest_rooms.tcp import FRAME_HEADER as FRAME_HEADER
    from tempest_rooms.tcp import FRAME_JSON as FRAME_JSON
    from tempest_rooms.tcp import FrameTooLargeError as FrameTooLargeError
    from tempest_rooms.tcp import TCPRoomPeer as TCPRoomPeer
    from tempest_rooms.tcp import encode_frame as encode_frame
    from tempest_rooms.tcp import read_frame as read_frame
    from tempest_rooms.tcp import serve_game_rooms_tcp as serve_game_rooms_tcp

__version__: str = "0.1.1"

_LAZY_ATTRIBUTES: dict[str, str] = {
    "AlreadyInRoomError": "tempest_rooms.errors",
    "BadRequestError": "tempest_rooms.errors",
    "BROADCAST_SLOT": "tempest_rooms.registry",
    "DEFAULT_MAX_FRAME_BYTES": "tempest_rooms.tcp",
    "DEFAULT_MAX_READ_BYTES": "tempest_rooms.tcp",
    "DEFAULT_SEND_TIMEOUT_SECONDS": "tempest_rooms.registry",
    "encode_frame": "tempest_rooms.tcp",
    "FRAME_BINARY": "tempest_rooms.tcp",
    "FRAME_HEADER": "tempest_rooms.tcp",
    "FRAME_JSON": "tempest_rooms.tcp",
    "FrameTooLargeError": "tempest_rooms.tcp",
    "hello_message": "tempest_rooms.session",
    "IdentityResolver": "tempest_rooms.registry",
    "MessageNotAllowedError": "tempest_rooms.errors",
    "NotHostError": "tempest_rooms.errors",
    "NotInRoomError": "tempest_rooms.errors",
    "ping_message": "tempest_rooms.session",
    "PlayerNotFoundError": "tempest_rooms.errors",
    "ProtocolVersionError": "tempest_rooms.errors",
    "RateLimitedError": "tempest_rooms.errors",
    "read_frame": "tempest_rooms.tcp",
    "REPLACED_CLOSE_CODE": "tempest_rooms.registry",
    "ResumeRejectedError": "tempest_rooms.errors",
    "Room": "tempest_rooms.registry",
    "ROOM_CODE_ALPHABET": "tempest_rooms.registry",
    "RoomError": "tempest_rooms.errors",
    "RoomFullError": "tempest_rooms.errors",
    "RoomIdentity": "tempest_rooms.registry",
    "RoomInMatchError": "tempest_rooms.errors",
    "RoomMember": "tempest_rooms.registry",
    "RoomNotFoundError": "tempest_rooms.errors",
    "RoomPeer": "tempest_rooms.registry",
    "RoomPlayerDict": "tempest_rooms.snapshots",
    "RoomPolicy": "tempest_rooms.registry",
    "RoomRegistry": "tempest_rooms.registry",
    "RoomSession": "tempest_rooms.session",
    "RoomSnapshotDict": "tempest_rooms.snapshots",
    "RoomState": "tempest_rooms.snapshots",
    "serve_game_rooms_tcp": "tempest_rooms.tcp",
    "ServerFullError": "tempest_rooms.errors",
    "SLOW_CONSUMER_CLOSE_CODE": "tempest_rooms.registry",
    "TCPRoomPeer": "tempest_rooms.tcp",
    "TOO_MANY_ATTEMPTS_CLOSE_CODE": "tempest_rooms.policy",
    "TooManyAttemptsError": "tempest_rooms.errors",
    "TooManyRoomsError": "tempest_rooms.errors",
    "UnauthorizedError": "tempest_rooms.errors",
}
"""Exported name -> the module that defines it."""


def __getattr__(name: str) -> object:
    """Load ``name`` from the submodule that defines it, on first access.

    Args:
        name (str): The attribute being looked up.

    Returns:
        object: The exported object, or the submodule ``name`` names.

    Raises:
        AttributeError: When ``name`` is neither exported nor a submodule.
    """
    return load_lazy_attribute(__name__, name, _LAZY_ATTRIBUTES, globals())


def __dir__() -> list[str]:
    """List the exported names, for ``dir()`` and completion.

    Returns:
        list[str]: ``__all__``, sorted.
    """
    return sorted(__all__)


__all__: list[str] = [
    "BROADCAST_SLOT",
    "DEFAULT_MAX_FRAME_BYTES",
    "DEFAULT_MAX_READ_BYTES",
    "DEFAULT_SEND_TIMEOUT_SECONDS",
    "FRAME_BINARY",
    "FRAME_HEADER",
    "FRAME_JSON",
    "REPLACED_CLOSE_CODE",
    "ROOM_CODE_ALPHABET",
    "SLOW_CONSUMER_CLOSE_CODE",
    "TOO_MANY_ATTEMPTS_CLOSE_CODE",
    "AlreadyInRoomError",
    "BadRequestError",
    "FrameTooLargeError",
    "IdentityResolver",
    "MessageNotAllowedError",
    "NotHostError",
    "NotInRoomError",
    "PlayerNotFoundError",
    "ProtocolVersionError",
    "RateLimitedError",
    "ResumeRejectedError",
    "Room",
    "RoomError",
    "RoomFullError",
    "RoomIdentity",
    "RoomInMatchError",
    "RoomMember",
    "RoomNotFoundError",
    "RoomPeer",
    "RoomPlayerDict",
    "RoomPolicy",
    "RoomRegistry",
    "RoomSession",
    "RoomSnapshotDict",
    "RoomState",
    "ServerFullError",
    "TCPRoomPeer",
    "TooManyAttemptsError",
    "TooManyRoomsError",
    "UnauthorizedError",
    "__version__",
    "encode_frame",
    "hello_message",
    "ping_message",
    "read_frame",
    "serve_game_rooms_tcp",
]
