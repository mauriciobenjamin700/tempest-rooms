"""JSON as the room protocol takes it, in and out.

Stricter than :mod:`json` with its defaults, which reads and writes ``NaN``
and ``Infinity``. They are not JSON: a relayed one makes ``JSON.parse`` fail in
every other player of the room.
"""

from __future__ import annotations

import json
from typing import Any, Final, NoReturn

from tempest_rooms.errors import BadRequestError


def _refuse_constant(name: str) -> NoReturn:
    """Refuse a number JSON has no way to write.

    Args:
        name (str): ``NaN``, ``Infinity`` or ``-Infinity``.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f"{name} is not JSON")


_DECODER: Final[json.JSONDecoder] = json.JSONDecoder(parse_constant=_refuse_constant)
"""Reads a frame; one instance, because building it costs more than using it."""


def decode_message(text: str) -> object:
    """Decode one control message.

    A number too large for a float (``1e999``) is JSON, and comes out as an
    infinity: :func:`encode_message` refuses it if it is ever written back.

    Args:
        text (str): The frame.

    Returns:
        object: The decoded value, not necessarily an object.

    Raises:
        ValueError: When the text is not JSON.
        BadRequestError: When it nests deeper than the interpreter decodes.
    """
    try:
        return _DECODER.decode(text)
    except RecursionError:
        raise BadRequestError("frame is nested too deeply") from None


def encode_message(message: dict[str, Any]) -> str:
    """Encode a control message as compact JSON.

    Args:
        message (dict[str, Any]): The message.

    Returns:
        str: Compact JSON text, in ASCII.

    Raises:
        BadRequestError: When the message holds a number JSON cannot write
            (``NaN`` or an infinity) or nests deeper than the interpreter
            encodes. Only what a player sent can: the server builds the rest.
    """
    try:
        return json.dumps(message, separators=(",", ":"), allow_nan=False)
    except RecursionError:
        raise BadRequestError("message is nested too deeply") from None
    except ValueError:
        raise BadRequestError("message has a number out of range") from None


__all__: list[str] = ["decode_message", "encode_message"]
