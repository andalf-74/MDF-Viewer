"""Match a recording's raw frame keys to DBC messages (#199).

Works on unique raw frame keys only (a few hundred even for long
recordings), never on individual frames, so it is cheap enough to rerun on
every change in the database dialog for its live preview (REQ-BUS-032).

Rules (bus-recordings.md):
- Applicable DBCs for a frame's channel: those assigned to that channel come
  first, then those set to "All channels", each in list order
  (REQ-BUS-041/042).
- First pass, across all applicable DBCs in that order: a J1939 message with
  the frame's PGN and source address (priority ignored), or a non-J1939
  message with the frame's exact ID and ID type (REQ-BUS-050/052).
- Second pass, only if the first found nothing: a J1939 message with the
  frame's PGN and any source address (REQ-BUS-051).
- Everything else is counted as unmatched (REQ-BUS-053).
- Reassembled J1939 transport-protocol messages (transport keys, #203) take
  only the two J1939 passes (REQ-BUS-162) and join the same groups as single
  frames (REQ-BUS-163). They never add to the frame totals: a raw TP.CM/TP.DT
  frame counts as decoded when it matches a message itself or belongs to a
  transfer whose announced PGN and sender match one, complete or not
  (REQ-BUS-165/166).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from mdf_viewer.model.bus_database import BusDatabase, BusMessage, j1939_pgn
from mdf_viewer.model.bus_frames import BlfRecording, FrameStore, RawFrameKey


@dataclass(frozen=True)
class MatchedGroup:
    """One channel group: a bus channel + DBC message + sending source address."""

    name: str
    channel: int
    database_index: int
    message: BusMessage
    #: The source address the frames were sent from (J1939 only).
    source_address: int | None
    keys: tuple[RawFrameKey, ...]
    frame_count: int


@dataclass(frozen=True)
class MatchPlan:
    groups: tuple[MatchedGroup, ...]
    total_frames: int
    unmatched_frames: int
    unmatched_ids: int

    @property
    def decoded_frames(self) -> int:
        return self.total_frames - self.unmatched_frames

    @property
    def decoded_share(self) -> float:
        return self.decoded_frames / self.total_frames if self.total_frames else 0.0


class _Index:
    """Lookup tables for one DBC."""

    def __init__(self, database: BusDatabase) -> None:
        self.exact: dict[tuple[int, bool], BusMessage] = {}
        self.j1939: dict[tuple[int, int], BusMessage] = {}
        self.j1939_any: dict[int, BusMessage] = {}
        for message in database.messages:
            if message.is_j1939 and message.pgn is not None:
                self.j1939.setdefault((message.pgn, message.source_address or 0), message)
                self.j1939_any.setdefault(message.pgn, message)
            else:
                self.exact.setdefault((message.frame_id, message.extended), message)


def match_recording(
    recording: BlfRecording, databases: Sequence[tuple[BusDatabase, int | None]]
) -> MatchPlan:
    """Match a recording's frames and reassembled messages against *databases*.

    The one entry point for the loader and the database dialog's preview,
    so both see the same groups and counts. *databases* is the dialog's
    list: (database, bus channel or None for "All channels"), in list order.
    """
    return match_store(recording.decode_store, databases, recording.transport.attributions)


def match_store(
    store: FrameStore,
    databases: Sequence[tuple[BusDatabase, int | None]],
    attributions: dict[RawFrameKey, dict[RawFrameKey, int]] | None = None,
) -> MatchPlan:
    """Match every frame key in *store* against *databases*.

    *attributions* (from `TransportResult`) says how many frames of each raw
    TP key belong to the transfers of each transport key.
    """
    attributions = attributions or {}
    indexes = [_Index(db) for db, _channel in databases]
    groups: dict[tuple[int, int, int, int | None], list[RawFrameKey]] = {}
    messages: dict[tuple[int, int, int, int | None], BusMessage] = {}
    total = unmatched = 0
    unmatched_ids: set[tuple[int, bool]] = set()
    resolved: dict[RawFrameKey, tuple[int, BusMessage] | None] = {}

    def resolve(key: RawFrameKey) -> tuple[int, BusMessage] | None:
        if key not in resolved:
            resolved[key] = _match_key(key, databases, indexes)
        return resolved[key]

    for key in store.keys():
        found = resolve(key)
        if not key.transport:
            count = store.count(key)
            total += count
            if found is None:
                decoded = sum(
                    n for tkey, n in attributions.get(key, {}).items()
                    if resolve(tkey) is not None
                )
                if count > decoded:
                    unmatched += count - decoded
                    unmatched_ids.add((key.can_id, key.extended))
                continue
        elif found is None:
            continue
        db_index, message = found
        source = (key.can_id & 0xFF) if message.is_j1939 else None
        gkey = (key.channel, db_index, message.frame_id, source)
        groups.setdefault(gkey, []).append(key)
        messages[gkey] = message

    built = [
        MatchedGroup(
            name=_group_name(channel, messages[gkey], source),
            channel=channel,
            database_index=db_index,
            message=messages[gkey],
            source_address=source,
            keys=tuple(keys),
            frame_count=sum(store.count(k) for k in keys),
        )
        for gkey, keys in groups.items()
        for channel, db_index, _frame_id, source in [gkey]
    ]
    built = _disambiguate(built, databases)
    built.sort(key=lambda g: (g.channel, g.name))
    return MatchPlan(
        groups=tuple(built),
        total_frames=total,
        unmatched_frames=unmatched,
        unmatched_ids=len(unmatched_ids),
    )


def _applicable(key: RawFrameKey, databases) -> list[int]:
    specific = [i for i, (_db, ch) in enumerate(databases) if ch == key.channel]
    general = [i for i, (_db, ch) in enumerate(databases) if ch is None]
    return specific + general


def _match_key(key: RawFrameKey, databases, indexes: list[_Index]) -> tuple[int, BusMessage] | None:
    order = _applicable(key, databases)
    pgn = j1939_pgn(key.can_id) if key.extended else None
    source = key.can_id & 0xFF
    for i in order:
        index = indexes[i]
        if pgn is not None:
            message = index.j1939.get((pgn, source))
            if message is not None:
                return i, message
        if key.transport:
            continue  # reassembled messages match J1939 messages only (REQ-BUS-162)
        message = index.exact.get((key.can_id, key.extended))
        if message is not None:
            return i, message
    if pgn is not None:
        for i in order:
            message = indexes[i].j1939_any.get(pgn)
            if message is not None:
                return i, message
    return None


def _group_name(channel: int, message: BusMessage, source: int | None) -> str:
    if source is not None:
        return f"CAN{channel} · {message.name} · SA 0x{source:02X}"
    return f"CAN{channel} · {message.name}"


def _disambiguate(groups: list[MatchedGroup], databases) -> list[MatchedGroup]:
    """Two DBCs defining the same message name could produce the same group
    name; append the DBC file's name to each colliding group so every name
    stays unique and stable (REQ-BUS-062)."""
    by_name: dict[str, list[MatchedGroup]] = {}
    for group in groups:
        by_name.setdefault(group.name, []).append(group)
    result: list[MatchedGroup] = []
    for name, members in by_name.items():
        if len(members) == 1:
            result.extend(members)
            continue
        for group in members:
            stem = Path(databases[group.database_index][0].path).stem
            result.append(_replace_name(group, f"{name} [{stem}]"))
    return result


def _replace_name(group: MatchedGroup, name: str) -> MatchedGroup:
    return MatchedGroup(
        name=name,
        channel=group.channel,
        database_index=group.database_index,
        message=group.message,
        source_address=group.source_address,
        keys=group.keys,
        frame_count=group.frame_count,
    )
