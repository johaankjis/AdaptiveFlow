"""Order-defined IEEE-754 floating-point summation for cross-version reproducibility.

Starting in Python 3.12, the built-in :func:`sum` accumulates floating-point
values with compensated (Neumaier) summation rather than plain left-to-right
addition, so its result can differ in the last bit from Python <= 3.11.

For serialized measurement artifacts (capture documents, trial summaries,
and fixtures whose JSON bytes or SHA-256 digests are compared across
interpreters), this module provides an explicit left-to-right binary64 sum
matching Python <= 3.11 so historical and newly generated outputs stay
byte-identical on every Python version.
"""

from __future__ import annotations

from typing import Iterable

__all__ = ["sequential_float_sum"]


def sequential_float_sum(values: Iterable[float]) -> float:
    """Return the plain left-to-right IEEE-754 binary64 sum of ``values``.

    Unlike built-in :func:`sum` (which changed to Neumaier compensated
    summation for floats in Python 3.12) and :func:`math.fsum` (Shewchuk's
    exact-rounded summation), this helper always performs left-to-right
    binary64 addition starting from ``0.0``, matching Python <= 3.11 on
    every interpreter version.
    """
    total = 0.0
    for value in values:
        total += float(value)
    return total
