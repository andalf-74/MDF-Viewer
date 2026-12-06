"""Helpers for writing small DBC files in tests (#199)."""

from __future__ import annotations

from pathlib import Path

HEADER = '''VERSION ""

NS_ :

BS_:

BU_: ECU

'''

VFRAME_DEF = 'BA_DEF_ BO_ "VFrameFormat" ENUM "StandardCAN","ExtendedCAN","reserved","J1939PG";\n'


def dbc_id(can_id: int, extended: bool = True) -> int:
    """DBC stores extended IDs with bit 31 set."""
    return can_id | 0x80000000 if extended else can_id


def message(name: str, can_id: int, signals: list[str], *, extended: bool = True, size: int = 8) -> str:
    lines = [f"BO_ {dbc_id(can_id, extended)} {name}: {size} ECU"]
    lines += [f" {s}" for s in signals]
    return "\n".join(lines) + "\n\n"


def j1939(name: str, can_id: int) -> str:
    return f'BA_ "VFrameFormat" BO_ {dbc_id(can_id)} 3;\n'


def write_dbc(path: Path, body: str, *, j1939_ids: list[tuple[str, int]] = (), trailer: str = "") -> Path:
    text = HEADER + body
    if j1939_ids:
        text += VFRAME_DEF
        text += "".join(j1939(n, i) for n, i in j1939_ids)
    text += trailer
    path.write_text(text, encoding="latin-1")
    return path
