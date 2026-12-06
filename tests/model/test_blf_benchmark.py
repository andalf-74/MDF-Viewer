"""Opt-in benchmark against the real example recording (#199 M1 gate).

The example (`data/blf_example/*.blf`) is gitignored, so this only runs on a
machine that has it, and only when MDFV_BLF_BENCH=1 is set:

    MDFV_BLF_BENCH=1 pytest tests/model/test_blf_benchmark.py -s

REQ-NFR-060/061 are verified by measurement on the development machine (see
`non-functional.md`), not on CI; this test is that measurement.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np
import pytest

from mdf_viewer.model.blf_reader import read_blf
from mdf_viewer.model.bus_frames import FrameStoreBuilder
from mdf_viewer.model.j1939_tp import reassemble

_EXAMPLES = sorted((Path(__file__).parents[2] / "data" / "blf_example").glob("*.blf"))

pytestmark = pytest.mark.skipif(
    os.environ.get("MDFV_BLF_BENCH") != "1" or not _EXAMPLES,
    reason="opt-in benchmark: set MDFV_BLF_BENCH=1 and provide data/blf_example/*.blf",
)


@pytest.mark.requirement("REQ-NFR-060")
@pytest.mark.requirement("REQ-NFR-061")
def test_read_speed_and_memory_on_real_recording():
    path = _EXAMPLES[0]
    t0 = time.perf_counter()
    rec = read_blf(path)
    elapsed = time.perf_counter() - t0
    store = rec.store
    frames = store.total_frames()
    megabytes = path.stat().st_size / 1e6
    per_100mb = elapsed / megabytes * 100
    # Reassembled J1939 messages are held as well (#203).
    bytes_per_frame = (store.nbytes() + rec.transport.store.nbytes()) / frames
    print(f"\n{path.name}: {megabytes:.1f} MB, {frames:,} frames, {elapsed:.2f} s "
          f"-> {per_100mb:.1f} s per 100 MB, {bytes_per_frame:.1f} B/frame")
    assert rec.damage is None
    assert frames == 413_708  # python-can's count for the same file (#195 spike)
    assert per_100mb <= 15.0
    assert bytes_per_frame <= 32.0
    # J1939 transport protocol (#203): every transfer in the example is BAM.
    assert (rec.transport.completed, rec.transport.incomplete) == (1205, 2)


@pytest.mark.requirement("REQ-NFR-060")
def test_reassembly_speed_at_five_percent_tp_traffic():
    """A 100 MB recording holds ~7.3 M frames (the example's density); at
    5 % TP traffic that is ~365,000 TP frames. Reassembling them must fit in
    the headroom the reader leaves under REQ-NFR-060's 15 s per 100 MB."""
    transfers_per_channel = 45_625  # x 2 channels x 4 frames = 365,000
    builder = FrameStoreBuilder()
    for channel in (1, 2):
        n = transfers_per_channel
        sources = np.arange(n) % 32
        t0 = np.arange(n) * 0.002
        rows = 4 * n
        ts = np.empty(rows)
        ids = np.empty(rows, dtype=np.uint64)
        payloads = np.zeros((rows, 8), dtype=np.uint8)
        # TP.CM BAM announcing 20 bytes in 3 packets of PGN 0xFECA.
        ts[0::4] = t0
        ids[0::4] = (7 << 26) | (0xEC << 16) | (0xFF << 8) | sources
        payloads[0::4] = [0x20, 20, 0, 3, 0xFF, 0xCA, 0xFE, 0x00]
        for seq in (1, 2, 3):
            ts[seq::4] = t0 + seq * 0.0005
            ids[seq::4] = (7 << 26) | (0xEB << 16) | (0xFF << 8) | sources
            payloads[seq::4, 0] = seq
        builder.add_chunk(ts, np.full(rows, channel, dtype=np.uint64), ids,
                          np.ones(rows, dtype=bool), np.zeros(rows, dtype=bool),
                          payloads, np.full(rows, 8, dtype=np.uint8))
    store = builder.build()
    t0 = time.perf_counter()
    result = reassemble(store)
    elapsed = time.perf_counter() - t0
    print(f"\nreassembly: {store.total_frames():,} TP frames, {elapsed:.2f} s")
    assert result.completed == 2 * transfers_per_channel
    assert elapsed <= 3.0
