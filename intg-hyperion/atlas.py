"""
Dirac Live and loudness control through the APR-16's Atlas service (Connect protocol, port 80).

These calls are not part of the documented REST API. The payloads are raw
protobuf bytes captured from the device's own web UI, so this module only holds
the byte strings and the tiny parsers for the replies. The HTTP transport is in
client.py.
"""

from __future__ import annotations

import re

# RPC method names on commands.v1.AtlasService
GET_ACTIVE_SLOT = "GetDiracActiveSlot"
GET_FILTER_SLOTS = "GetDiracFilterSlots"
GET_FILTERING = "GetDiracFiltering"
SET_FILTER_SLOT = "SetDiracFilterSlot"
SET_FILTERING = "SetDiracFiltering"
SET_LOUDNESS = "SetDSP2Loudness"

FILTERING_ON = bytes.fromhex("080110011801")
FILTERING_OFF = bytes.fromhex("10011801")
LOUDNESS_ON = bytes.fromhex("0801")
LOUDNESS_OFF = b""  # protobuf leaves out a zero value, so "off" is an empty request

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def browser_headers(origin: str) -> dict[str, str]:
    """Extra headers the device expects on the slot-name request (mimics its web UI)."""
    return {
        "Accept": "*/*",
        "Origin": origin,
        "Referer": f"{origin}/",
        "User-Agent": "UnfoldedCircle-HyperionIntegration/1.0",
    }


def slot_payload(slot_index: int) -> bytes:
    """
    The SetDiracFilterSlot request that selects a slot: the slot index (field 1, left out for slot 0) and
    "sync the input" (field 2) set to true.
    """
    index = _encode_varint(slot_index) if slot_index else b""
    return (b"\x08" + index if index else b"") + b"\x10\x01"


def parse_active_slot(body: bytes) -> int:
    """Read the active slot from a GetDiracActiveSlot reply. An empty reply means slot 0."""
    if body[:1] == b"\x08":
        try:
            return _read_varint(body, 1)[0]
        except IndexError:
            pass
    return 0


def parse_filtering(body: bytes) -> bool:
    """
    Read whether Dirac filtering is on from a GetDiracFiltering reply.

    The reply is field 1 as a boolean (``08 01`` for on, followed by constant fields). Protobuf leaves
    out zero values, so an empty reply means off.
    """
    return len(body) >= 2 and body[0] == 0x08 and body[1] != 0


def parse_slot_names(body: bytes) -> dict[int, str]:
    """
    Pull the slots out of a GetDiracFilterSlots reply: slot index to the name the user gave it.

    Each slot is a message with its index (field 1, left out for slot 0) and its name (field 2), however long
    the name is. The slots may sit inside an outer message, so every message in the reply is looked at.
    """
    names: dict[int, str] = {}
    _collect_slots(body, names, depth=0)
    return dict(sorted(names.items()))


# --------------------------------------------------------------------------- protobuf reading


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        low = value & 0x7F
        value >>= 7
        if value:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    """Read a varint. Raises IndexError if the data ends inside it."""
    result = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, pos


def _read_fields(data: bytes) -> list[tuple[int, int | bytes]] | None:
    """Every (field number, value) of a message: numbers for varints, bytes for the rest. None if it isn't one."""
    fields: list[tuple[int, int | bytes]] = []
    pos = 0
    try:
        while pos < len(data):
            key, pos = _read_varint(data, pos)
            number, wire = key >> 3, key & 7
            if number == 0:
                return None
            if wire == 0:
                value, pos = _read_varint(data, pos)
                fields.append((number, value))
            elif wire == 2:
                length, pos = _read_varint(data, pos)
                if pos + length > len(data):
                    return None
                fields.append((number, data[pos : pos + length]))
                pos += length
            elif wire == 1:
                pos += 8
            elif wire == 5:
                pos += 4
            else:
                return None
    except IndexError:
        return None
    return fields if pos == len(data) else None


def _as_text(value: int | bytes) -> str | None:
    """The text in a field, or None if it isn't readable text."""
    if not isinstance(value, bytes):
        return None
    try:
        text = value.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text or _CONTROL_CHARS.search(text):
        return None
    return text.strip() or None


def _collect_slots(data: bytes, names: dict[int, str], depth: int) -> None:
    fields = _read_fields(data)
    if fields is None or depth > 4:
        return

    name = next((text for number, value in fields if number == 2 and (text := _as_text(value))), None)
    if name is not None:
        index = next((value for number, value in fields if number == 1 and isinstance(value, int)), 0)
        names.setdefault(index, name)
        return

    for _, value in fields:
        if isinstance(value, bytes):
            _collect_slots(value, names, depth + 1)
