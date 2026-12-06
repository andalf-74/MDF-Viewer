"""Tests for model/bus_matching.py (#199 M2)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mdf_viewer.model.bus_database import BusDatabase, load_dbc
from mdf_viewer.model.bus_frames import InMemoryFrameStore, RawFrameKey
from mdf_viewer.model.bus_matching import match_store

from tests.model.dbc_text import message, write_dbc

SIG = ['SG_ Value : 0|8@1+ (1,0) [0|0] "" ECU']

EEC1_SA00 = 0x0CF00400        # PGN 0xF004, SA 0x00, priority 3
EEC1_SA00_P6 = 0x18F00400     # same PGN and SA, priority 6
EEC1_SA03 = 0x0CF00403        # same PGN from SA 0x03
TSC1_TO_00_FROM_17 = 0x0C000017   # PDU1 PGN 0x0000, destination 0x00, source 0x17
TSC1_TO_EE_FROM_17 = 0x0C00EE17   # same PGN, destination 0xEE


def _store(counts: dict[RawFrameKey, int]) -> InMemoryFrameStore:
    return InMemoryFrameStore({
        key: (np.arange(n, dtype=np.float64), np.zeros((n, 8), np.uint8), np.full(n, 8, np.uint8))
        for key, n in counts.items()
    })


def _ext(channel: int, can_id: int) -> RawFrameKey:
    return RawFrameKey(channel, can_id, True, False)


def _std(channel: int, can_id: int) -> RawFrameKey:
    return RawFrameKey(channel, can_id, False, False)


def _db(tmp_path: Path, name: str, messages: list[tuple[str, int, bool]], *, j1939: bool = True) -> BusDatabase:
    body = "".join(message(n, i, SIG, extended=ext) for n, i, ext in messages)
    ids = [(n, i) for n, i, ext in messages if ext and j1939]
    return load_dbc(write_dbc(tmp_path / f"{name}.dbc", body, j1939_ids=ids))


# -- matching rules -----------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-052")
@pytest.mark.requirement("REQ-BUS-053")
def test_non_j1939_matches_by_exact_id_and_counts_unmatched(tmp_path: Path):
    db = _db(tmp_path, "a", [("Body", 0x123, False)])
    store = _store({_std(1, 0x123): 5, _std(1, 0x124): 2, _ext(1, 0x123): 3})
    plan = match_store(store, [(db, None)])
    assert [g.name for g in plan.groups] == ["CAN1 · Body"]
    assert plan.groups[0].frame_count == 5
    assert (plan.total_frames, plan.unmatched_frames, plan.unmatched_ids) == (10, 5, 2)
    assert plan.decoded_share == pytest.approx(0.5)


@pytest.mark.requirement("REQ-BUS-050")
@pytest.mark.requirement("REQ-BUS-060")
def test_j1939_ignores_priority_and_merges_into_one_group(tmp_path: Path):
    db = _db(tmp_path, "a", [("EEC1", EEC1_SA00, True)])
    store = _store({_ext(1, EEC1_SA00): 4, _ext(1, EEC1_SA00_P6): 3})
    plan = match_store(store, [(db, None)])
    assert len(plan.groups) == 1
    assert plan.groups[0].frame_count == 7
    assert set(plan.groups[0].keys) == {_ext(1, EEC1_SA00), _ext(1, EEC1_SA00_P6)}


@pytest.mark.requirement("REQ-BUS-050")
def test_j1939_pdu1_destination_address_is_ignored(tmp_path: Path):
    db = _db(tmp_path, "a", [("TSC1", TSC1_TO_00_FROM_17, True)])
    plan = match_store(_store({_ext(1, TSC1_TO_EE_FROM_17): 2}), [(db, None)])
    assert [g.name for g in plan.groups] == ["CAN1 · TSC1 · SA 0x17"]


@pytest.mark.requirement("REQ-BUS-051")
@pytest.mark.requirement("REQ-BUS-061")
def test_pgn_only_fallback_names_group_by_sending_source_address(tmp_path: Path):
    db = _db(tmp_path, "a", [("EEC1", EEC1_SA00, True)])
    plan = match_store(_store({_ext(2, EEC1_SA00): 1, _ext(2, EEC1_SA03): 1}), [(db, None)])
    assert [g.name for g in plan.groups] == ["CAN2 · EEC1 · SA 0x00", "CAN2 · EEC1 · SA 0x03"]


@pytest.mark.requirement("REQ-BUS-051")
def test_pgn_and_source_in_a_later_dbc_beats_pgn_only_in_an_earlier_one(tmp_path: Path):
    first = _db(tmp_path, "first", [("EEC1_generic", EEC1_SA00, True)])
    second = _db(tmp_path, "second", [("EEC1_from_03", EEC1_SA03, True)])
    plan = match_store(_store({_ext(1, EEC1_SA03): 1}), [(first, None), (second, None)])
    assert plan.groups[0].message.name == "EEC1_from_03"
    assert plan.groups[0].database_index == 1


@pytest.mark.requirement("REQ-BUS-041")
def test_dbc_assigned_to_a_channel_decodes_only_that_channel(tmp_path: Path):
    db = _db(tmp_path, "a", [("Body", 0x123, False)])
    plan = match_store(_store({_std(1, 0x123): 1, _std(2, 0x123): 1}), [(db, 1)])
    assert [g.channel for g in plan.groups] == [1]
    assert plan.unmatched_frames == 1


@pytest.mark.requirement("REQ-BUS-042")
def test_channel_specific_dbc_beats_all_channels_dbc(tmp_path: Path):
    general = _db(tmp_path, "general", [("General", 0x123, False)])
    specific = _db(tmp_path, "specific", [("Specific", 0x123, False)])
    store = _store({_std(1, 0x123): 1, _std(2, 0x123): 1})
    plan = match_store(store, [(general, None), (specific, 2)])
    names = {g.channel: g.message.name for g in plan.groups}
    assert names == {1: "General", 2: "Specific"}


@pytest.mark.requirement("REQ-BUS-042")
@pytest.mark.requirement("REQ-BUS-040")
def test_equal_standing_earlier_dbc_wins(tmp_path: Path):
    a = _db(tmp_path, "a", [("FromA", 0x123, False)])
    b = _db(tmp_path, "b", [("FromB", 0x123, False), ("OnlyB", 0x200, False)])
    plan = match_store(_store({_std(1, 0x123): 1, _std(1, 0x200): 1}), [(a, None), (b, None)])
    assert sorted(g.message.name for g in plan.groups) == ["FromA", "OnlyB"]


@pytest.mark.requirement("REQ-BUS-054")
def test_transport_protocol_frames_match_only_if_the_dbc_defines_them(tmp_path: Path):
    tp_cm = 0x1CECFF00
    with_tp = _db(tmp_path, "with", [("TP_CM_00", tp_cm, True)])
    without = _db(tmp_path, "without", [("EEC1", EEC1_SA00, True)])
    store = _store({_ext(1, tp_cm): 3})
    assert [g.message.name for g in match_store(store, [(with_tp, None)]).groups] == ["TP_CM_00"]
    assert match_store(store, [(without, None)]).unmatched_frames == 3


# -- groups ---------------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-062")
@pytest.mark.requirement("REQ-BUS-064")
def test_group_names_are_stable_and_only_present_messages_are_listed(tmp_path: Path):
    db = _db(tmp_path, "a", [("EEC1", EEC1_SA00, True), ("Absent", 0x18FEF100, True)])
    store = _store({_ext(1, EEC1_SA00): 2})
    first = [g.name for g in match_store(store, [(db, None)]).groups]
    second = [g.name for g in match_store(store, [(db, None)]).groups]
    assert first == second == ["CAN1 · EEC1 · SA 0x00"]


def test_same_message_name_from_two_dbcs_gets_unique_names(tmp_path: Path):
    a = _db(tmp_path, "power", [("Status", 0x100, False)])
    b = _db(tmp_path, "chassis", [("Status", 0x100, False)])
    plan = match_store(_store({_std(1, 0x100): 1, _std(2, 0x100): 1}), [(a, 1), (b, 2)])
    assert [g.name for g in plan.groups] == ["CAN1 · Status", "CAN2 · Status"]
    clash = match_store(
        _store({_std(1, 0x100): 1, _std(1, 0x101): 1}),
        [(a, None), (_db(tmp_path, "other", [("Status", 0x101, False)]), None)],
    )
    assert sorted(g.name for g in clash.groups) == ["CAN1 · Status [other]", "CAN1 · Status [power]"]


def test_empty_database_list_decodes_nothing(tmp_path: Path):
    plan = match_store(_store({_std(1, 0x1): 4}), [])
    assert plan.groups == ()
    assert plan.decoded_share == 0.0


# -- J1939 transport protocol (#203) ---------------------------------------------

DM1_SA21 = 0x18FECA21  # PGN 0xFECA (DM1) from SA 0x21


def _recording(frames):
    from mdf_viewer.model.bus_frames import BlfRecording
    from mdf_viewer.model.j1939_tp import reassemble
    from tests.model.blf_writer import frames_to_store

    store = frames_to_store(frames)
    return BlfRecording(path="r.blf", start_time=None, application="", store=store,
                        file_size=0, transport=reassemble(store))


def _bam(t0=0.0, source=0x21, pgn=0xFECA, data=bytes(20)):
    from tests.model.blf_writer import bam_transfer

    return bam_transfer(t0, 1, source, pgn, data)


@pytest.mark.requirement("REQ-BUS-162")
@pytest.mark.requirement("REQ-BUS-163")
def test_reassembled_messages_join_the_single_frame_group(tmp_path: Path):
    from mdf_viewer.model.bus_matching import match_recording

    db = _db(tmp_path, "a", [("DM1", DM1_SA21, True)])
    frames = [(0.0, 1, DM1_SA21, bytes(8))] + _bam(t0=1.0)
    plan = match_recording(_recording(frames), [(db, None)])
    (group,) = plan.groups
    assert group.name == "CAN1 · DM1 · SA 0x21"
    assert [k.transport for k in group.keys].count(True) == 1
    # One single frame + one reassembled message; TP frames aren't group frames.
    assert group.frame_count == 2
    assert (plan.total_frames, plan.unmatched_frames) == (5, 0)


@pytest.mark.requirement("REQ-BUS-162")
def test_reassembled_messages_match_by_pgn_from_any_source(tmp_path: Path):
    from mdf_viewer.model.bus_matching import match_recording

    db = _db(tmp_path, "a", [("DM1", 0x18FECA00, True)])
    plan = match_recording(_recording(_bam(source=0x4A)), [(db, None)])
    assert [g.name for g in plan.groups] == ["CAN1 · DM1 · SA 0x4A"]


@pytest.mark.requirement("REQ-BUS-162")
@pytest.mark.requirement("REQ-BUS-165")
def test_reassembled_messages_never_match_a_non_j1939_message_by_exact_id(tmp_path: Path):
    from mdf_viewer.model.bus_matching import match_recording

    # A plain 29-bit message whose ID equals the synthesised transport ID.
    db = _db(tmp_path, "a", [("Plain", 0x1CFECA21, True)], j1939=False)
    plan = match_recording(_recording(_bam()), [(db, None)])
    assert plan.groups == ()
    assert (plan.total_frames, plan.unmatched_frames, plan.unmatched_ids) == (4, 4, 2)


@pytest.mark.requirement("REQ-BUS-165")
def test_tp_frames_count_as_decoded_through_their_transfer(tmp_path: Path):
    from mdf_viewer.model.bus_matching import match_recording

    db = _db(tmp_path, "a", [("DM1", DM1_SA21, True)])
    stray = (5.0, 1, 0x1CEBFF33, bytes([1]) + bytes(7))          # TP.DT without TP.CM
    unknown = _bam(t0=6.0, source=0x33, pgn=0xFEE3)              # PGN not in the DBC
    plan = match_recording(_recording(_bam() + [stray] + unknown), [(db, None)])
    assert plan.total_frames == 4 + 1 + 4
    # The DM1 transfer's 4 frames are decoded; the stray and EC1's 4 are not.
    assert plan.unmatched_frames == 5
    # TP.CM and TP.DT from SA 0x33.
    assert plan.unmatched_ids == 2


@pytest.mark.requirement("REQ-BUS-165")
def test_incomplete_transfer_of_a_known_pgn_counts_as_decoded(tmp_path: Path):
    from mdf_viewer.model.bus_matching import match_recording

    db = _db(tmp_path, "a", [("DM1", DM1_SA21, True)])
    rec = _recording(_bam()[:-1])  # cut off before its last packet
    assert rec.transport.incomplete == 1
    plan = match_recording(rec, [(db, None)])
    assert plan.groups == ()
    assert (plan.total_frames, plan.unmatched_frames) == (3, 0)


@pytest.mark.requirement("REQ-BUS-166")
def test_receiver_frames_count_with_their_transfer(tmp_path: Path):
    from mdf_viewer.model.bus_matching import match_recording
    from tests.model.blf_writer import rts_cts_transfer

    db = _db(tmp_path, "a", [("EC1", 0x18FEE303, True)])
    frames = rts_cts_transfer(0.0, 1, 0x03, 0x00, 0xFEE3, bytes(20), per_cts=1)
    plan = match_recording(_recording(frames), [(db, None)])
    assert plan.total_frames == len(frames) == 8  # RTS, 3 CTS, 3 TP.DT, EndOfMsgAck
    assert plan.unmatched_frames == 0


@pytest.mark.requirement("REQ-BUS-054")
@pytest.mark.requirement("REQ-BUS-165")
def test_tp_frames_matching_a_dbc_message_themselves_stay_decoded(tmp_path: Path):
    from mdf_viewer.model.bus_matching import match_recording

    db = _db(tmp_path, "a", [("TP_DT_33", 0x1CEBFF33, True)])
    stray = (5.0, 1, 0x1CEBFF33, bytes([1]) + bytes(7))
    plan = match_recording(_recording([stray]), [(db, None)])
    assert [g.message.name for g in plan.groups] == ["TP_DT_33"]
    assert plan.unmatched_frames == 0
