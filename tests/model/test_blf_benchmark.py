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

import pytest

from mdf_viewer.model.blf_reader import read_blf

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
    bytes_per_frame = store.nbytes() / frames
    print(f"\n{path.name}: {megabytes:.1f} MB, {frames:,} frames, {elapsed:.2f} s "
          f"-> {per_100mb:.1f} s per 100 MB, {bytes_per_frame:.1f} B/frame")
    assert rec.damage is None
    assert frames == 413_708  # python-can's count for the same file (#195 spike)
    assert per_100mb <= 15.0
    assert bytes_per_frame <= 32.0
