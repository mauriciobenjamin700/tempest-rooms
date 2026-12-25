"""Who a guest is charged as over TCP: the address, or the ``/64`` of an IPv6 one.

An IPv6 customer holds a whole ``/64`` and picks the rest of the address, so a
budget per address would be no budget at all: 125 addresses of one ``/64`` are
enough for the 1000 rooms of a server with the default limits.
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any, cast

import pytest

from tempest_rooms import RoomPolicy, RoomRegistry, serve_game_rooms_tcp
from tempest_rooms.tcp import _client_key
from tests.rooms.tcp_player import TcpPlayer


class Accepted:
    """The part of a stream writer that tells who connected."""

    def __init__(self, peername: object) -> None:
        self.peername = peername

    def get_extra_info(self, name: str) -> object:
        return self.peername if name == "peername" else None


def key_of(peername: object) -> str | None:
    """Return who a connection from ``peername`` is charged as."""
    return _client_key(cast(Any, Accepted(peername)))


@pytest.mark.parametrize(
    ("host", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::"),
        ("2001:db8:1:2::", "2001:db8:1:2::"),
        ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::"),
        ("2001:db8:1:3::1", "2001:db8:1:3::"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("fe80::1%eth0", "fe80::"),
        ("somewhere", "somewhere"),
    ],
)
def test_who_an_address_is_charged_as(host: str, key: str) -> None:
    assert key_of((host, 50_000, 0, 0)) == key


@pytest.mark.parametrize("peername", [None, "", "/run/rooms.sock", (), (7, 0)])
def test_a_transport_without_an_address_is_charged_to_nobody(peername: object) -> None:
    assert key_of(peername) is None


async def test_rooms_opened_over_ipv6_are_charged_to_the_network() -> None:
    registry = RoomRegistry(RoomPolicy(max_rooms_per_owner=1))
    try:
        server = await serve_game_rooms_tcp(registry, host="::1", port=0)
    except OSError:
        pytest.skip("this machine has no IPv6 loopback")
    async with server:
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("::1", port)
        assert writer.get_extra_info("socket").family == socket.AF_INET6
        player = TcpPlayer(reader, writer)
        room = registry.get(await player.create())
        assert room is not None
        assert room.owner == "::"
        await player.close()
