"""BlfLoader — a BLF bus recording decoded with DBC files, as a measurement (#199).

Satisfies the MeasurementLoader protocol, so the rest of the app treats it
like an MDF file. Built in two steps that the open flow keeps apart:
`read_blf()` reads the frames once (slow, with progress), then
`BlfLoader.build()` applies a database list (fast; rerun if the user corrects
the list). Signals are decoded lazily in `load_signal()`, with no sample
cache: the frame store holds the recording, decoded samples belong to
whoever plots them.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from mdf_viewer.errors import MdfLoadError, NoFramesMatchedError
from mdf_viewer.model.blf_reader import BlfRecording
from mdf_viewer.model.bus_database import BusDatabase, BusMessage, BusSignal, load_dbc
from mdf_viewer.model.bus_decode import decode_signal, merged_frames, mux_selected, raw_values
from mdf_viewer.model.bus_matching import MatchedGroup, MatchPlan, match_recording
from mdf_viewer.model.measurement import MeasurementInfo
from mdf_viewer.model.mdf_loader import ChannelGroupInfo
from mdf_viewer.model.signal_data import SignalData
from mdf_viewer.model.signal_metadata import SignalMetadata
from mdf_viewer.model.signal_rate import compute_raster

logger = logging.getLogger(__name__)


class BlfLoader:
    """A BLF recording plus the DBC files decoding it."""

    def __init__(
        self,
        recording: BlfRecording,
        databases: Sequence[tuple[BusDatabase, int | None]],
        plan: MatchPlan,
    ) -> None:
        self._recording = recording
        self._databases = list(databases)
        self._plan = plan
        self._open = True
        # Signals listed per group: every signal, except a multiplexed one no
        # frame selects (REQ-BUS-072). Fixed at build time, so channel
        # indices stay stable for the loader's lifetime.
        self._listed: list[tuple[BusSignal, ...]] = [self._listed_signals(g) for g in plan.groups]
        self._tree = [
            ChannelGroupInfo(
                name=group.name,
                index=gi,
                channels=tuple(
                    SignalMetadata(
                        name=s.name,
                        unit=s.unit,
                        comment=_comment(s, group.message),
                        group_index=gi,
                        channel_index=ci,
                        group_name=group.name,
                    )
                    for ci, s in enumerate(self._listed[gi])
                ),
            )
            for gi, group in enumerate(plan.groups)
        ]
        self._by_name: dict[str, list[SignalMetadata]] = {}
        for group in self._tree:
            for meta in group.channels:
                self._by_name.setdefault(meta.name, []).append(meta)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def build(
        cls,
        recording: BlfRecording,
        databases: Sequence[tuple[str | Path, int | None]],
    ) -> BlfLoader:
        """Decode *recording* with *databases*: (DBC path, bus channel or None
        for "All channels"), in list order.

        Raises DbcLoadError naming a DBC that can't be parsed (REQ-BUS-113),
        or NoFramesMatchedError when the list decodes no frame (REQ-BUS-115).
        """
        parsed = [(load_dbc(path), channel) for path, channel in databases]
        plan = match_recording(recording, parsed)
        if plan.decoded_frames == 0:
            name = Path(recording.path).name
            if not parsed:
                raise NoFramesMatchedError(f"No database was given to decode '{name}'.")
            raise NoFramesMatchedError(
                f"The selected databases decode none of the frames in '{name}'."
            )
        return cls(recording, parsed, plan)

    # ------------------------------------------------------------------
    # MeasurementLoader protocol
    # ------------------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def path(self) -> Path | None:
        return Path(self._recording.path)

    def close(self) -> None:
        """Release the frame store. Safe to call more than once."""
        if not self._open:
            return
        self._open = False
        try:
            self._recording.close()
        except Exception:  # noqa: BLE001 — closing must never raise
            logger.exception("Closing the frame store of '%s' failed", self._recording.path)

    def channel_tree(self) -> list[ChannelGroupInfo]:
        self._require_open()
        return list(self._tree)

    def find_signal_by_name(self, name: str) -> list[SignalMetadata]:
        if not self._open:
            return []
        return list(self._by_name.get(name, ()))

    def find_similar_signal_by_name(self, name: str) -> list[SignalMetadata]:
        """Same rule as MdfLoader (REQ-FILE-032/033): names equal up to their last "\\"."""
        if not self._open or "\\" not in name:
            return []
        prefix = name.rsplit("\\", 1)[0]
        return [
            meta
            for candidate, metas in self._by_name.items()
            if candidate != name and "\\" in candidate and candidate.rsplit("\\", 1)[0] == prefix
            for meta in metas
        ]

    def load_signal(self, group_index: int, channel_index: int) -> tuple[SignalData, SignalMetadata]:
        self._require_open()
        if group_index < 0 or channel_index < 0:
            raise MdfLoadError(f"Channel [{group_index}][{channel_index}] not found")
        try:
            group = self._plan.groups[group_index]
            signal = self._listed[group_index][channel_index]
        except IndexError as exc:
            raise MdfLoadError(f"Channel [{group_index}][{channel_index}] not found") from exc

        try:
            ts, payloads, lengths = merged_frames(self._recording.decode_store, group.keys)
            timestamps, samples, invalid = decode_signal(
                ts, payloads, lengths, signal,
                j1939=group.message.is_j1939,
                multiplexer=_multiplexer_of(signal, group.message),
            )
        except Exception as exc:  # noqa: BLE001 — never crash on unexpected content
            raise MdfLoadError(f"Cannot decode signal '{signal.name}': {exc}") from exc

        data = SignalData(timestamps=np.ascontiguousarray(timestamps, dtype=np.float64),
                          samples=np.ascontiguousarray(samples, dtype=np.float64))
        finite = samples[np.isfinite(samples)]
        extra: dict[str, str] = {}
        if invalid:
            extra["Invalid samples"] = str(invalid)
        if signal.minimum is not None:
            extra["DBC minimum"] = f"{signal.minimum:.10g}"
        if signal.maximum is not None:
            extra["DBC maximum"] = f"{signal.maximum:.10g}"
        if group.message.is_j1939:
            if signal.spn:
                extra["SPN"] = str(signal.spn)
            if group.message.pgn is not None:
                extra["PGN"] = f"{group.message.pgn} (0x{group.message.pgn:05X})"
        meta = SignalMetadata(
            name=signal.name,
            unit=signal.unit,
            comment=_comment(signal, group.message),
            sample_count=data.sample_count,
            min_value=float(finite.min()) if len(finite) else None,
            max_value=float(finite.max()) if len(finite) else None,
            group_index=group_index,
            channel_index=channel_index,
            group_name=group.name,
            data_type=_data_type(signal),
            is_integer=_is_integer(signal),
            raster_s=compute_raster(data.timestamps),
            enum_map=dict(signal.value_table),
            extra=extra,
        )
        return data, meta

    def measurement_info(self) -> MeasurementInfo:
        self._require_open()
        rec = self._recording
        extra: dict[str, str] = {}
        first = rec.first_frame_s
        if first is not None:
            extra["First frame"] = f"{first:.3f} s after start"
        per_channel: dict[int, int] = {}
        for key in rec.store.keys():
            per_channel[key.channel] = per_channel.get(key.channel, 0) + rec.store.count(key)
        for channel in sorted(per_channel):
            extra[f"Frames on CAN{channel}"] = f"{per_channel[channel]:,}"
        for i, (database, channel) in enumerate(self._databases, start=1):
            where = "All channels" if channel is None else f"CAN{channel}"
            extra[f"Database {i}"] = f"{Path(database.path).name} ({where})"
        ids = self._plan.unmatched_ids
        extra["Unmatched CAN frames"] = (
            f"{self._plan.unmatched_frames:,} ({ids} distinct ID{'' if ids == 1 else 's'})"
        )
        transport = rec.transport
        if transport.completed or transport.incomplete:
            extra["J1939 transfers"] = (
                f"{transport.completed:,} reassembled, {transport.incomplete:,} incomplete"
            )
        for bus, count in sorted(rec.skipped_by_bus.items()):
            if count:
                extra[f"Skipped {bus} frames"] = f"{count:,}"
        malformed = sum(db.malformed for db, _ in self._databases)
        if malformed:
            extra["Malformed DBC entries skipped"] = str(malformed)
        if rec.damage:
            extra["Damaged file"] = rec.damage
        return MeasurementInfo(
            file_name=Path(rec.path).name,
            mdf_version=f"BLF ({rec.application})" if rec.application else "BLF",
            recorded_at=(
                rec.start_time.isoformat(sep=" ", timespec="seconds") if rec.start_time else ""
            ),
            duration_s=rec.last_frame_s,
            comment="\n".join(rec.annotations),
            extra=extra,
        )

    # ------------------------------------------------------------------
    # BLF-specific
    # ------------------------------------------------------------------

    @property
    def recording(self) -> BlfRecording:
        """The frames read from the file; reused when the database list changes."""
        return self._recording

    @property
    def databases(self) -> list[tuple[str, int | None]]:
        """The database list as applied: (DBC path, bus channel or None)."""
        return [(db.path, channel) for db, channel in self._databases]

    @property
    def damage(self) -> str | None:
        """The damaged-file notice (REQ-BUS-112), or None."""
        return self._recording.damage

    @property
    def plan(self) -> MatchPlan:
        return self._plan

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _require_open(self) -> None:
        if not self._open:
            raise MdfLoadError("The bus recording has been closed.")

    def _listed_signals(self, group: MatchedGroup) -> tuple[BusSignal, ...]:
        signals = group.message.signals
        if not any(s.mux_ranges for s in signals):
            return signals
        mux_values: dict[str, np.ndarray] = {}
        try:
            _ts, payloads, lengths = merged_frames(self._recording.decode_store, group.keys)
        except Exception:  # noqa: BLE001
            return signals
        listed = []
        for signal in signals:
            multiplexer = _multiplexer_of(signal, group.message)
            if multiplexer is None or not signal.mux_ranges:
                listed.append(signal)
                continue
            if multiplexer.name not in mux_values:
                raw, _keep = raw_values(payloads, lengths, multiplexer)
                mux_values[multiplexer.name] = raw
            if mux_selected(mux_values[multiplexer.name], signal.mux_ranges).any():
                listed.append(signal)
        return tuple(listed)


def _multiplexer_of(signal: BusSignal, message: BusMessage) -> BusSignal | None:
    if not signal.mux_ranges or signal.multiplexer is None:
        return None
    return next((s for s in message.signals if s.name == signal.multiplexer), None)


def _comment(signal: BusSignal, message: BusMessage) -> str:
    return signal.comment or message.comment


def _data_type(signal: BusSignal) -> str:
    kind = "float" if signal.is_float else ("signed" if signal.signed else "unsigned")
    return f"{kind} {signal.length}-bit, factor {signal.factor:g}, offset {signal.offset:g}"


def _is_integer(signal: BusSignal) -> bool:
    return (
        not signal.is_float
        and float(signal.factor).is_integer()
        and float(signal.offset).is_integer()
    )
