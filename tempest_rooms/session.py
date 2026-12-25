"""The room protocol, shared by every transport (raw TCP, WebSocket).

One :class:`RoomSession` per connection. It reads control messages (JSON
objects with a ``type``) and binary relay frames, drives the
:class:`~tempest_rooms.RoomRegistry`, and answers a refusal with
``{"type": "error", "code": ..., "message": ..., "request": <type>}``
instead of dropping the connection (``code`` is stable, ``message`` is for
humans, ``request`` is the refused ``type`` or ``None``).

Relayed messages (``send`` and binary frames) have the rate limit of the
player. Everything else, refused frames included, has one per connection
(``control_messages_per_second``): the excess is dropped, with one
``rate_limited`` a second.

Client → server
    ``create {name?, version?, token?}``, ``join {code, name?, version?,
    token?}``, ``resume {code, player_id, resume_token}``, ``send {data,
    to?}``, ``start``, ``end``, ``leave``, ``echo {t?}``, ``pong``; binary
    frames ``[u8 destination slot | 0xFF for everyone else][payload]``.

Server → client
    ``hello``, ``welcome {player_id, resume_token, slot, resumed, room}``,
    ``left {code}`` (reply to ``leave``), ``player_joined``,
    ``player_left``, ``player_disconnected``, ``player_reconnected``,
    ``host_changed {host_id}``, ``room_state {state}``, ``message {from,
    data}``, ``echo {t}``, ``error {code, message, request}``, ``ping``;
    binary frames ``[u8 sender slot][payload]``. Over TCP, ``close {code,
    reason}`` comes before the stream ends when the player came back on
    another connection or this one ran out of attempts (WebSocket uses the
    close code instead).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from tempest_rooms._codec import decode_message, encode_message
from tempest_rooms.errors import (
    AlreadyInRoomError,
    BadRequestError,
    NotInRoomError,
    RateLimitedError,
    RoomError,
    RoomNotFoundError,
    TooManyAttemptsError,
    UnauthorizedError,
)
from tempest_rooms.policy import TOO_MANY_ATTEMPTS_CLOSE_CODE, ControlBudget
from tempest_rooms.registry import (
    Room,
    RoomIdentity,
    RoomMember,
    RoomPeer,
    RoomRegistry,
)


def hello_message(registry: RoomRegistry, heartbeat_seconds: float) -> dict[str, Any]:
    """Build the first message a connection receives.

    Args:
        registry (RoomRegistry): The server's registry.
        heartbeat_seconds (float): How often the server pings; the client's
            own watchdog should allow a few of these.

    Returns:
        dict[str, Any]: ``{"type": "hello", ...}`` with the protocol version,
        the room size, the grace window and the heartbeat cadence.
    """
    policy = registry.policy
    return {
        "type": "hello",
        "protocol_version": policy.protocol_version,
        "max_players": policy.max_players,
        "reconnect_grace_seconds": policy.reconnect_grace_seconds,
        "heartbeat_seconds": heartbeat_seconds,
        "requires_identity": registry.requires_identity,
    }


def ping_message() -> dict[str, Any]:
    """Build the heartbeat ping of the room protocol.

    The same object on every transport: the TCP server sends it from its
    own pinger, and the WebSocket router of ``tempest-fastapi-sdk`` sends it
    from its heartbeat, so a client written for one transport reads the same
    ``ping`` on the other.

    Returns:
        dict[str, Any]: ``{"type": "ping"}``, a fresh dict per call.
    """
    return {"type": "ping"}


_CLOSING: set[asyncio.Future[None]] = set()
"""Disconnect tasks still running after their caller was cancelled."""


class _OutOfAttemptsError(TooManyAttemptsError):
    """The connection used up its attempts: refuse it one last time and close."""


class RoomSession:
    """The protocol state of one connection.

    Attributes:
        registry (RoomRegistry): The server's registry.
        peer (RoomPeer): The connection.
        room (Room | None): The room the connection is in.
        member (RoomMember | None): The connection's seat.
        failed_joins (int): Codes naming no open room plus refused tokens, so
            far. ``max_failed_joins`` of the policy is the limit.
    """

    def __init__(
        self,
        registry: RoomRegistry,
        peer: RoomPeer,
        *,
        identity: RoomIdentity | None = None,
        client_key: str | None = None,
    ) -> None:
        """Start a session.

        Args:
            registry (RoomRegistry): The server's registry.
            peer (RoomPeer): The connection.
            identity (RoomIdentity | None): An identity already resolved at
                the handshake (the WebSocket ``?token=``); ``None`` resolves
                the ``token`` field of ``create`` / ``join`` when the registry
                requires one.
            client_key (str | None): Who a guest connection is charged to
                under ``max_rooms_per_owner`` and
                ``max_failed_joins_per_owner`` (the transports pass the peer
                address). ``None`` charges a guest to nobody.
        """
        self.registry: RoomRegistry = registry
        self.peer: RoomPeer = peer
        self.room: Room | None = None
        self.member: RoomMember | None = None
        self.client_key: str | None = client_key
        self.failed_joins: int = 0
        self._identity: RoomIdentity | None = identity
        self._control: ControlBudget = ControlBudget(registry.policy, registry._clock)

    async def handle_text(self, raw: str) -> None:
        """Handle one text frame.

        Args:
            raw (str): The frame, expected to be a JSON object.
        """
        try:
            message = decode_message(raw)
        except BadRequestError as error:
            await self.handle_invalid(error.message)
        except ValueError:
            await self.handle_invalid("frame is not JSON")
        else:
            await self.handle_json(message)

    async def handle_json(self, message: object) -> None:
        """Handle one decoded control message.

        Args:
            message (object): The decoded frame.
        """
        kind = message.get("type") if isinstance(message, dict) else None
        if not isinstance(message, dict) or not isinstance(kind, str):
            await self.handle_invalid("message needs a string 'type'")
            return
        if kind == "send":
            await self._relay(self._send(message), kind)
            return
        if not await self._within_budget(kind):
            return
        handler = _HANDLERS.get(kind)
        if handler is None:
            await self.refuse(BadRequestError(f"unknown type {kind!r}"), kind)
            return
        try:
            await handler(self, message)
        except _OutOfAttemptsError as error:
            await self.refuse(error, kind)
            await self.peer.close(TOO_MANY_ATTEMPTS_CLOSE_CODE, "too many attempts")
        except RoomError as error:
            await self.refuse(error, kind)

    async def handle_invalid(self, reason: str) -> None:
        """Handle a frame the transport could not turn into a message.

        Args:
            reason (str): What is wrong with it, for the ``bad_request``.
        """
        if await self._within_budget(None):
            await self.refuse(BadRequestError(reason), None)

    async def handle_binary(self, data: bytes) -> None:
        """Handle one binary relay frame.

        Args:
            data (bytes): ``[u8 destination slot][payload]``.
        """
        await self._relay(self._send_bytes(data), "binary")

    async def close(self) -> None:
        """Report that the connection dropped (the seat waits for a resume).

        The bookkeeping runs in its own task behind :func:`asyncio.shield`,
        because transports call this from a ``finally`` that is often
        reached by cancellation (server shutdown, a test client tearing the
        handler down right after the disconnect). Awaited inline, the
        cancellation interrupted it before ``player_disconnected`` went out,
        and the seat stayed marked connected to a dead peer.
        """
        if self.room is None or self.member is None:
            return
        task = asyncio.ensure_future(
            self.registry.disconnect(self.room, self.member, self.peer)
        )
        _CLOSING.add(task)
        task.add_done_callback(_CLOSING.discard)
        await asyncio.shield(task)

    async def _relay(self, relaying: Awaitable[None], request: str) -> None:
        """Wait for a relay and answer its refusal.

        A relay that goes through is the business of the player's own limit,
        which also spaces out its ``rate_limited``. Any other refusal costs a
        control message, because most of them come before that limit looks.

        Args:
            relaying (Awaitable[None]): The relay.
            request (str): The ``type`` to name in the refusal.
        """
        try:
            await relaying
        except RateLimitedError as error:
            await self.refuse(error, request)
        except RoomError as error:
            if await self._within_budget(request):
                await self.refuse(error, request)

    async def _within_budget(self, request: str | None) -> bool:
        """Spend one control message, or drop the frame that asked for it.

        Args:
            request (str | None): The ``type`` to name in the refusal.

        Returns:
            bool: ``False`` when the connection is over its limit. The other
            connections have had their turn by then: frames already in the
            read buffer are handled without a pause, and there may be
            thousands of them.
        """
        if self._control.spend():
            return True
        if self._control.warns():
            await self.refuse(RateLimitedError("too many messages; slow down"), request)
        await asyncio.sleep(0)
        return False

    def _seated(self) -> tuple[Room, RoomMember]:
        """Return the session's room and seat.

        Returns:
            tuple[Room, RoomMember]: The room and the seat.

        Raises:
            NotInRoomError: When the connection is not in a room.
        """
        if self.room is None or self.member is None:
            raise NotInRoomError("create, join or resume a room first")
        return self.room, self.member

    def _not_seated(self) -> None:
        """Refuse a second room on the same connection.

        Raises:
            AlreadyInRoomError: When the connection is already in a room.
        """
        if self.room is not None:
            raise AlreadyInRoomError("leave the current room first")

    def _check_attempts(self, what: str) -> None:
        """Refuse a connection that used up its ``max_failed_joins``.

        Args:
            what (str): What it has too many of, for the message.

        Raises:
            _OutOfAttemptsError: When it has none left.
        """
        limit = self.registry.policy.max_failed_joins
        if limit is not None and self.failed_joins >= limit:
            raise _OutOfAttemptsError(f"too many {what} on this connection")

    async def _identity_for(self, message: dict[str, Any]) -> RoomIdentity | None:
        """Return the connection's identity, resolving the message's token.

        The token is read until one is accepted, and never again on this
        connection. A refused one counts against ``max_failed_joins``.

        Args:
            message (dict[str, Any]): A ``create`` or ``join``.

        Returns:
            RoomIdentity | None: The identity, or ``None`` for a guest.

        Raises:
            UnauthorizedError: When a token is required and not valid.
            _OutOfAttemptsError: When a token is required and the connection
                has no attempt left.
        """
        if self._identity is None and self.registry.requires_identity:
            self._check_attempts("wrong tokens")
            token = message.get("token")
            try:
                self._identity = await self.registry.identify(
                    token if isinstance(token, str) else None
                )
            except UnauthorizedError:
                self.failed_joins += 1
                raise
        return self._identity

    async def _welcome(self, room: Room, member: RoomMember, *, resumed: bool) -> None:
        """Bind the seat to the session and greet the player.

        Args:
            room (Room): The room.
            member (RoomMember): The seat.
            resumed (bool): Whether this is a resume.
        """
        self.room = room
        self.member = member
        await self.peer.send_json(
            {
                "type": "welcome",
                "player_id": member.player_id,
                "resume_token": member.resume_token,
                "slot": member.slot,
                "resumed": resumed,
                "room": room.snapshot(),
            }
        )

    async def _create(self, message: dict[str, Any]) -> None:
        """Handle ``create``.

        Args:
            message (dict[str, Any]): The message.
        """
        self._not_seated()
        identity = await self._identity_for(message)
        room, member = await self.registry.create(
            self.peer,
            name=_text(message.get("name")),
            version=_text(message.get("version")),
            identity=identity,
            owner=self.client_key,
        )
        await self._welcome(room, member, resumed=False)

    async def _join(self, message: dict[str, Any]) -> None:
        """Handle ``join``.

        A ``join`` naming no open room counts against the policy's
        ``max_failed_joins``, next to the refused tokens; once the connection
        used them up, the next ``join`` is refused with ``too_many_attempts``
        and the connection is closed with
        :data:`TOO_MANY_ATTEMPTS_CLOSE_CODE`, so codes cannot be enumerated on
        one connection.

        Args:
            message (dict[str, Any]): The message.

        Raises:
            BadRequestError: When ``code`` is missing.
            RoomNotFoundError: When no open room has the code.
            TooManyAttemptsError: When the owner is throttled by the
                registry, or the connection has no attempt left.
        """
        self._not_seated()
        self._check_attempts("join attempts")
        code = _text(message.get("code"))
        if not code:
            raise BadRequestError("join needs a 'code'")
        identity = await self._identity_for(message)
        try:
            room, member = await self.registry.join(
                code,
                self.peer,
                name=_text(message.get("name")),
                version=_text(message.get("version")),
                identity=identity,
                owner=self.client_key,
            )
        except (RoomNotFoundError, TooManyAttemptsError):
            self.failed_joins += 1
            raise
        await self._welcome(room, member, resumed=False)

    async def _resume(self, message: dict[str, Any]) -> None:
        """Handle ``resume``.

        Args:
            message (dict[str, Any]): The message.

        Raises:
            BadRequestError: When a field is missing.
        """
        self._not_seated()
        code = _text(message.get("code"))
        player_id = _text(message.get("player_id"))
        token = _text(message.get("resume_token"))
        if not code or not player_id or not token:
            raise BadRequestError("resume needs 'code', 'player_id', 'resume_token'")
        room, member = await self.registry.resume(code, player_id, token, self.peer)
        await self._welcome(room, member, resumed=True)

    async def _send(self, message: dict[str, Any]) -> None:
        """Handle ``send``.

        Args:
            message (dict[str, Any]): The message.

        Raises:
            BadRequestError: When ``data`` is missing or ``to`` not a string.
        """
        room, member = self._seated()
        if "data" not in message:
            raise BadRequestError("send needs 'data'")
        to = message.get("to")
        if to is not None and not isinstance(to, str):
            raise BadRequestError("'to' must be a player id")
        await self.registry.relay_json(room, member, message["data"], to=to)

    async def _send_bytes(self, data: bytes) -> None:
        """Handle a binary frame.

        Args:
            data (bytes): ``[u8 destination slot][payload]``.

        Raises:
            BadRequestError: When the frame is empty.
        """
        room, member = self._seated()
        if not data:
            raise BadRequestError("binary frame needs a destination slot")
        await self.registry.relay_bytes(room, member, data[0], data[1:])

    async def _start(self, message: dict[str, Any]) -> None:
        """Handle ``start`` (host only).

        Args:
            message (dict[str, Any]): The message.
        """
        room, member = self._seated()
        await self.registry.set_state(room, member, "playing")

    async def _end(self, message: dict[str, Any]) -> None:
        """Handle ``end`` (host only).

        Args:
            message (dict[str, Any]): The message.
        """
        room, member = self._seated()
        await self.registry.set_state(room, member, "lobby")

    async def _leave(self, message: dict[str, Any]) -> None:
        """Handle ``leave``: free the seat now, keep the connection.

        Args:
            message (dict[str, Any]): The message.
        """
        room, member = self._seated()
        self.room = None
        self.member = None
        await self.registry.leave(room, member)
        await self.peer.send_json({"type": "left", "code": room.code})

    async def _echo(self, message: dict[str, Any]) -> None:
        """Handle ``echo``: answer at once, for the client to measure RTT.

        Encoded once here only to refuse a ``t`` JSON cannot write, because
        each peer encodes its own ``send_json``.

        Args:
            message (dict[str, Any]): The message; ``t`` is returned as is.

        Raises:
            BadRequestError: When ``t`` cannot be written as JSON.
        """
        answer: dict[str, Any] = {"type": "echo", "t": message.get("t")}
        encode_message(answer)
        await self.peer.send_json(answer)

    async def _pong(self, message: dict[str, Any]) -> None:
        """Handle ``pong``: nothing to do, the frame itself was the news.

        Args:
            message (dict[str, Any]): The message.
        """

    async def refuse(self, error: RoomError, request: str | None) -> None:
        """Answer a refusal without closing the connection.

        Args:
            error (RoomError): The refusal.
            request (str | None): The ``type`` that was refused.
        """
        await self.peer.send_json(
            {
                "type": "error",
                "code": error.code,
                "message": error.message,
                "request": request,
            }
        )


def _text(value: Any) -> str | None:
    """Return a string field, or ``None`` when it is not a string.

    Args:
        value (Any): The field.

    Returns:
        str | None: The string, or ``None``.
    """
    return value if isinstance(value, str) else None


_HANDLERS: dict[str, Callable[[RoomSession, dict[str, Any]], Awaitable[None]]] = {
    "create": RoomSession._create,
    "join": RoomSession._join,
    "resume": RoomSession._resume,
    "start": RoomSession._start,
    "end": RoomSession._end,
    "leave": RoomSession._leave,
    "echo": RoomSession._echo,
    "pong": RoomSession._pong,
}
"""Control ``type`` to the session method that handles it, ``send`` apart."""


__all__: list[str] = ["RoomSession", "hello_message", "ping_message"]
