"""JSON-safety check shared by Settings (#159) and plugin workspace state (#190)."""

from __future__ import annotations

import math
from typing import Any


def is_json_safe(value: Any) -> bool:
    """True if *value* is a JSON primitive, or a list/dict built entirely of
    the same, with plain `str` dict keys throughout (REQ-PLUGIN-411).

    Deliberately stricter than "would `json.dumps()` succeed" — Python's
    encoder silently stringifies non-`str` dict keys and accepts
    NaN/Infinity floats rather than raising, either of which would let a
    value "pass" here and then silently change shape (or become invalid
    JSON) the next time it round-trips through `_save()`/`_load()`.
    """
    if value is None or isinstance(value, (str, bool, int)):
        return True
    if isinstance(value, float):
        return not (math.isnan(value) or math.isinf(value))
    if isinstance(value, list):
        return all(is_json_safe(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) for k in value) and all(
            is_json_safe(v) for v in value.values()
        )
    return False
