"""J1939 transport-protocol reassembly (#203)."""

from __future__ import annotations

import numpy as np
import pytest

from mdf_viewer.errors import BlfReadCancelled
from mdf_viewer.model import j1939_tp
from mdf_viewer.model.bus_database import j1939_pgn
from mdf_viewer.model.bus_frames import RawFrameKey
from mdf_viewer.model.j1939_tp import reassemble, transport_can_id
from tests.model.blf_writer import (
    bam_transfer,
    frames_to_store,
    rts_cts_transfer,
    tp_cm_data,
    tp_cm_id,
    tp_cts_data,
    tp_dt_data,
    tp_dt_id,
)

DM1 = 0xFECA
EC1 = 0xFEE3
PDU1_PGN = 0xEF00  # proprietary A: PDU1, PS is the destination
DATA20 = bytes(range(20))


def _messages(result, key=None):
    keys = result.store.keys() if key is None else [key]
    out = []
    for k in keys:
        ts, payloads, lengths = result.store.frames(k)
        for t, row, n in zip(ts, payloads, lengths):
            out.append((float(t), bytes(row[:n])))
    return out


def _tkey(channel, source, pgn, destination=0xFF, priority=7):
    return RawFrameKey(channel, transport_can_id(priority, pgn, source, destination),
                       True, False, True)


def _attributed(result, tkey):
    return sum(per.get(tkey, 0) for per in result.attributions.values())


# --- complete transfers --------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-160")
@pytest.mark.requirement("REQ-BUS-161")
def test_bam_transfer_is_reassembled_and_stamped_at_its_last_packet():
    result = reassemble(frames_to_store(bam_transfer(1.0, 1, 0x21, DM1, DATA20, gap=0.05)))
    assert (result.completed, result.incomplete) == (1, 0)
    key = _tkey(1, 0x21, DM1)
    assert result.store.keys() == [key]
    assert _messages(result) == [(pytest.approx(1.15), DATA20)]
    _ts, _payloads, lengths = result.store.frames(key)
    assert lengths.dtype == np.uint16


@pytest.mark.requirement("REQ-BUS-160")
def test_packets_are_joined_in_sequence_number_order():
    frames = bam_transfer(1.0, 1, 0x21, DM1, DATA20)
    # Swap the time order of packets 1 and 2.
    frames[1], frames[2] = (frames[2][0], *frames[1][1:]), (frames[1][0], *frames[2][1:])
    result = reassemble(frames_to_store(frames))
    assert _messages(result)[0][1] == DATA20


@pytest.mark.requirement("REQ-BUS-160")
@pytest.mark.requirement("REQ-BUS-166")
def test_rts_cts_transfer_with_several_cts_rounds_and_end_of_msg_ack():
    data = bytes(range(30))  # 5 packets, 2 per CTS -> 3 CTS rounds
    frames = rts_cts_transfer(2.0, 1, 0x03, 0x00, EC1, data, per_cts=2)
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (1, 0)
    key = _tkey(1, 0x03, EC1, destination=0x00)
    assert _messages(result, key)[0][1] == data
    # RTS + 5 TP.DT from the sender, 3 CTS + EndOfMsgAck from the receiver.
    assert _attributed(result, key) == len(frames) == 10
    receiver_cm = RawFrameKey(1, tp_cm_id(0x00, 0x03), True, False)
    assert result.attributions[receiver_cm] == {key: 4}


@pytest.mark.requirement("REQ-BUS-171")
def test_hold_cts_keeps_an_rts_cts_transfer_open_beyond_750_ms():
    frames = [
        (0.0, 1, tp_cm_id(0x03, 0x00), tp_cm_data(0x10, EC1, 14, 2, 2)),
        (0.4, 1, tp_cm_id(0x00, 0x03), tp_cts_data(EC1, 0, 1)),   # hold
        (1.4, 1, tp_cm_id(0x00, 0x03), tp_cts_data(EC1, 0, 1)),   # hold
        (2.4, 1, tp_cm_id(0x00, 0x03), tp_cts_data(EC1, 2, 1)),
        (2.5, 1, tp_dt_id(0x03, 0x00), tp_dt_data(1, DATA20[:7])),
        (2.6, 1, tp_dt_id(0x03, 0x00), tp_dt_data(2, DATA20[7:14])),
        (2.7, 1, tp_cm_id(0x00, 0x03), tp_cm_data(0x13, EC1, 14, 2)),
    ]
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (1, 0)
    assert _attributed(result, _tkey(1, 0x03, EC1, 0x00)) == 7


@pytest.mark.requirement("REQ-BUS-174")
def test_a_transfer_of_eight_bytes_or_fewer_is_reassembled():
    result = reassemble(frames_to_store(bam_transfer(0.0, 1, 0x21, DM1, bytes(6))))
    assert result.completed == 1
    assert _messages(result)[0][1] == bytes(6)


def test_a_retransmitted_packet_overwrites_the_earlier_one():
    frames = rts_cts_transfer(0.0, 1, 0x03, 0x00, EC1, DATA20, per_cts=3)
    # Retransmit packet 1 with different data right after the first copy.
    first = next(f for f in frames if f[2] == tp_dt_id(0x03, 0x00))
    frames.append((first[0] + 0.001, 1, first[2], tp_dt_data(1, b"ABCDEFG")))
    result = reassemble(frames_to_store(frames))
    assert _messages(result)[0][1] == b"ABCDEFG" + DATA20[7:]


def test_tp_cm_is_handled_before_tp_dt_at_the_same_timestamp():
    frames = bam_transfer(1.0, 1, 0x21, DM1, bytes(range(7)))
    frames[1] = (1.0, *frames[1][1:])  # the only TP.DT shares the TP.CM's time
    frames.reverse()
    result = reassemble(frames_to_store(frames))
    assert result.completed == 1


# --- keeping transfers apart, PGN synthesis ---------------------------------------


@pytest.mark.requirement("REQ-BUS-164")
def test_interleaved_transfers_from_different_senders_and_to_different_destinations():
    frames = (
        bam_transfer(0.0, 1, 0x21, DM1, DATA20, gap=0.02)
        + bam_transfer(0.01, 1, 0x03, DM1, bytes(range(100, 120)), gap=0.02)
        + rts_cts_transfer(0.005, 1, 0x03, 0x00, EC1, bytes(range(50, 64)), per_cts=1, gap=0.003)
        + rts_cts_transfer(0.007, 1, 0x03, 0x17, EC1, bytes(range(70, 84)), per_cts=1, gap=0.003)
    )
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (4, 0)
    assert _messages(result, _tkey(1, 0x21, DM1))[0][1] == DATA20
    assert _messages(result, _tkey(1, 0x03, DM1))[0][1] == bytes(range(100, 120))
    # EC1 is a PDU2 PGN, so both destinations share one transport key: the
    # destination keeps the transfers apart but plays no part in the message.
    ec1 = _messages(result, _tkey(1, 0x03, EC1))
    assert sorted(payload for _t, payload in ec1) == [bytes(range(50, 64)), bytes(range(70, 84))]


def test_the_same_transfer_on_two_channels_is_kept_apart():
    frames = bam_transfer(0.0, 1, 0x21, DM1, DATA20) + bam_transfer(0.0, 2, 0x21, DM1, DATA20)
    result = reassemble(frames_to_store(frames))
    assert sorted(k.channel for k in result.store.keys()) == [1, 2]


def test_pdu2_transport_key_carries_the_announced_pgn_and_priority():
    result = reassemble(frames_to_store(bam_transfer(0.0, 1, 0x21, DM1, DATA20, priority=6)))
    (key,) = result.store.keys()
    assert key.transport and key.extended and not key.fd
    assert j1939_pgn(key.can_id) == DM1
    assert key.can_id == 0x18FECA21


def test_pdu1_transport_key_puts_the_destination_in_ps():
    frames = rts_cts_transfer(0.0, 1, 0x03, 0x17, PDU1_PGN, DATA20)
    (key,) = reassemble(frames_to_store(frames)).store.keys()
    assert key.can_id == 0x1CEF1703
    assert j1939_pgn(key.can_id) == PDU1_PGN


# --- incomplete transfers -------------------------------------------------------------


@pytest.mark.requirement("REQ-BUS-170")
@pytest.mark.requirement("REQ-BUS-171")
def test_transfer_open_at_the_end_of_the_recording_is_incomplete():
    frames = bam_transfer(0.0, 1, 0x21, DM1, DATA20)[:-1]
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (0, 1)
    assert result.store.keys() == []
    # Its frames still count towards its transport key (REQ-BUS-165).
    assert _attributed(result, _tkey(1, 0x21, DM1)) == 3


@pytest.mark.requirement("REQ-BUS-171")
def test_bam_gap_above_750_ms_ends_the_transfer():
    frames = bam_transfer(0.0, 1, 0x21, DM1, DATA20, gap=0.8)
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (0, 1)
    # Only TP.CM and the first TP.DT belong to it; later packets are strays.
    assert _attributed(result, _tkey(1, 0x21, DM1)) == 1


@pytest.mark.requirement("REQ-BUS-171")
def test_bam_gap_just_below_750_ms_still_completes():
    result = reassemble(frames_to_store(bam_transfer(0.0, 1, 0x21, DM1, DATA20, gap=0.74)))
    assert result.completed == 1


@pytest.mark.requirement("REQ-BUS-171")
def test_rts_cts_gap_above_1250_ms_ends_the_transfer():
    frames = rts_cts_transfer(0.0, 1, 0x03, 0x00, EC1, DATA20, per_cts=3, gap=1.3)
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (0, 1)


@pytest.mark.requirement("REQ-BUS-171")
def test_rts_cts_gap_of_one_second_still_completes():
    frames = rts_cts_transfer(0.0, 1, 0x03, 0x00, EC1, DATA20, per_cts=3, gap=1.0)
    assert reassemble(frames_to_store(frames)).completed == 1


@pytest.mark.requirement("REQ-BUS-171")
def test_a_new_transfer_from_the_same_sender_to_the_same_destination_restarts():
    first = bam_transfer(0.0, 1, 0x21, DM1, DATA20)[:2]
    second = bam_transfer(0.2, 1, 0x21, DM1, bytes(range(40, 60)))
    result = reassemble(frames_to_store(first + second))
    assert (result.completed, result.incomplete) == (1, 1)
    assert _messages(result)[0][1] == bytes(range(40, 60))


@pytest.mark.requirement("REQ-BUS-171")
@pytest.mark.requirement("REQ-BUS-166")
@pytest.mark.parametrize("from_receiver", [True, False])
def test_abort_from_either_side_ends_the_transfer(from_receiver):
    frames = rts_cts_transfer(0.0, 1, 0x03, 0x00, EC1, DATA20, per_cts=1)[:4]
    sender, receiver = (0x00, 0x03) if from_receiver else (0x03, 0x00)
    frames.append((0.5, 1, tp_cm_id(sender, receiver), tp_cm_data(0xFF, EC1, 0, 0, 1)))
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (0, 1)
    assert _attributed(result, _tkey(1, 0x03, EC1, 0x00)) == 5


@pytest.mark.requirement("REQ-BUS-164")
def test_abort_ends_only_the_transfer_with_its_pgn_in_opposite_directions():
    # 0x03 -> 0x00 carries EC1 while 0x00 -> 0x03 carries PDU1_PGN at the same time.
    a = rts_cts_transfer(0.0, 1, 0x03, 0x00, EC1, DATA20, per_cts=3, gap=0.01)
    b = rts_cts_transfer(0.001, 1, 0x00, 0x03, PDU1_PGN, bytes(range(40, 60)), per_cts=3, gap=0.01)
    b = b[:3]  # RTS, CTS, one TP.DT; then 0x03 aborts it
    b.append((0.02, 1, tp_cm_id(0x03, 0x00), tp_cm_data(0xFF, PDU1_PGN, 0, 0, 1)))
    result = reassemble(frames_to_store(a + b))
    assert (result.completed, result.incomplete) == (1, 1)
    assert _messages(result, _tkey(1, 0x03, EC1, 0x00))[0][1] == DATA20


def test_cts_naming_another_pgn_is_a_stray():
    frames = rts_cts_transfer(0.0, 1, 0x03, 0x00, EC1, DATA20, per_cts=3)
    frames.append((0.001, 1, tp_cm_id(0x00, 0x03), tp_cts_data(DM1, 1, 1)))
    result = reassemble(frames_to_store(frames))
    assert result.completed == 1
    assert _attributed(result, _tkey(1, 0x03, EC1, 0x00)) == len(frames) - 1


@pytest.mark.requirement("REQ-BUS-172")
@pytest.mark.parametrize("sequence", [0, 4])
def test_sequence_number_zero_or_above_the_packet_count_makes_it_incomplete(sequence):
    frames = bam_transfer(0.0, 1, 0x21, DM1, DATA20)
    frames.insert(2, (0.06, 1, tp_dt_id(0x21, 0xFF), tp_dt_data(sequence, b"x")))
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (0, 1)
    assert _attributed(result, _tkey(1, 0x21, DM1)) == 5


@pytest.mark.requirement("REQ-BUS-172")
@pytest.mark.parametrize("size, count", [(20, 5), (0, 1), (20, 2)])
def test_size_not_matching_the_packet_count_makes_it_incomplete(size, count):
    frames = bam_transfer(0.0, 1, 0x21, DM1, DATA20, size=size, count=count)
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (0, 1)
    assert _attributed(result, _tkey(1, 0x21, DM1)) == len(frames)


# --- robustness --------------------------------------------------------------------------


def test_tp_frames_shorter_than_8_bytes_are_ignored():
    frames = [(0.0, 1, tp_cm_id(0x21, 0xFF), bytes(5)), (0.1, 1, tp_dt_id(0x21, 0xFF), bytes(3))]
    frames += bam_transfer(1.0, 1, 0x22, DM1, DATA20)
    frames.append((1.01, 1, tp_dt_id(0x22, 0xFF), bytes([1, 2, 3])))
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (1, 0)
    assert _attributed(result, _tkey(1, 0x22, DM1)) == 4


def test_a_tp_dt_without_tp_cm_is_a_stray():
    frames = bam_transfer(0.0, 1, 0x21, DM1, DATA20)[1:]
    result = reassemble(frames_to_store(frames))
    assert (result.completed, result.incomplete) == (0, 0)
    assert result.attributions == {}


def test_non_tp_frames_are_not_touched():
    frames = [(0.0, 1, 0x18FECA21, bytes(8)), (0.0, 1, 0x0CF00400, bytes(8))]
    result = reassemble(frames_to_store(frames))
    assert result.store.keys() == [] and result.attributions == {}


def test_an_error_on_one_channel_leaves_the_others_intact(monkeypatch):
    original = j1939_tp._Channel.run

    def run(self, store, keys):
        if self.channel == 1:
            raise RuntimeError("boom")
        original(self, store, keys)

    monkeypatch.setattr(j1939_tp._Channel, "run", run)
    frames = bam_transfer(0.0, 1, 0x21, DM1, DATA20) + bam_transfer(0.0, 2, 0x21, DM1, DATA20)
    result = reassemble(frames_to_store(frames))
    assert [k.channel for k in result.store.keys()] == [2]
    assert result.completed == 1


def test_cancel_raises_blf_read_cancelled():
    with pytest.raises(BlfReadCancelled):
        reassemble(frames_to_store(bam_transfer(0.0, 1, 0x21, DM1, DATA20)), lambda: True)


def test_store_without_tp_frames_gives_an_empty_result():
    result = reassemble(frames_to_store([]))
    assert (result.completed, result.incomplete) == (0, 0)
    assert result.store.keys() == []
