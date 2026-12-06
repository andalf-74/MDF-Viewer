"""Small synthetic BLF + DBC files for the bus-recording view tests (#199)."""

from __future__ import annotations

from pathlib import Path

from tests.model.blf_writer import can_message, write_blf
from tests.model.dbc_text import message, write_dbc

BODY = 0x123   # on CAN1
GEAR = 0x200   # on CAN2


def body_dbc(path: Path) -> Path:
    return write_dbc(path, message("Body", BODY, ['SG_ Door : 0|8@1+ (1,0) [0|0] "" ECU'],
                                   extended=False))


def gear_dbc(path: Path) -> Path:
    return write_dbc(path, message("Gear", GEAR, ['SG_ Pos : 0|8@1+ (1,0) [0|0] "" ECU'],
                                   extended=False))


def unrelated_dbc(path: Path) -> Path:
    return write_dbc(path, message("X", 0x555, ['SG_ V : 0|8@1+ (1,0) [0|0] "" ECU'],
                                   extended=False))


def recording(path: Path) -> Path:
    """3 Body frames on CAN1, 1 Gear frame on CAN2."""
    return write_blf(path, [
        can_message(0.1, 1, BODY, b"\x01", extended=False),
        can_message(0.2, 1, BODY, b"\x02", extended=False),
        can_message(0.3, 2, GEAR, b"\x03", extended=False),
        can_message(0.4, 1, BODY, b"\x04", extended=False),
    ])
