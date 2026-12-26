"""Waits and timeouts drawn at random, so the app's own checks don't keep a fixed rhythm."""
from __future__ import annotations

import random

_rng = random.SystemRandom()


def about(seconds: float, spread: float = 0.3) -> float:
    """A fresh value within `spread` (30%) either side of `seconds`."""
    return seconds * _rng.uniform(1 - spread, 1 + spread)
