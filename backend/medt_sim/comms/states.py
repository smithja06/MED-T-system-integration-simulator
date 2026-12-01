"""Logical state sources (SIMULATOR-SPECIFIC). Phase 3.

A state source produces one ``StateCommand`` per transmission tick: a list of legacy V1 nibbles in CANONICAL
row-major patch order for the selected receiver profile. These are MANUAL or DETERMINISTIC test states. They are
never classifier output and never carry a camera-frame origin. Phase 4 will add a ``feature_frame`` source that
derives states from ``FeatureFrame``s through a configurable classifier; ``source_frame`` exists for that.

Legacy V1 state = (brightness_level << 2) | depth_level, each level 0..2. The firmware maps depth -> intensity
25/60/100 % and brightness -> blink 1/2/4 Hz. State 0 is NOT off: it means 25 % intensity, blinking at 1 Hz.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Literal, Optional

from .v1 import LEGACY_VALID_STATES

ProfileId = Literal["legacy16", "experimental24"]
PROFILES: dict[str, tuple[int, int]] = {"legacy16": (4, 4), "experimental24": (6, 4)}
Pattern = Literal["manual", "fill", "sequential", "checkerboard", "single", "moving", "random"]


@dataclass(frozen=True)
class StateCommand:
    command_id: int
    states: tuple[int, ...]
    source_type: str  # "manual" | "pattern:<name>" (never "classifier")
    pattern_step: int
    source_frame: Optional[dict] = None  # Phase 4: {"session_id", "frame_id", "config_revision"}; None here


def patch_count(profile: str) -> int:
    r, c = PROFILES[profile]
    return r * c


def validate_states(states: list[int], profile: str) -> list[int]:
    n = patch_count(profile)
    if len(states) != n:
        raise ValueError(f"{profile} needs exactly {n} states, got {len(states)}")
    bad = [s for s in states if s not in LEGACY_VALID_STATES]
    if bad:
        raise ValueError(f"invalid legacy state {bad[0]}; valid: {list(LEGACY_VALID_STATES)}")
    return list(states)


def generate(pattern: str, profile: str, step: int, *, state: int = 10, patch: int = 0, seed: int = 1,
             manual: Optional[list[int]] = None) -> list[int]:
    """Pure function: the states for ``step`` of ``pattern``. Deterministic for equal arguments."""
    rows, cols = PROFILES[profile]
    n = rows * cols
    if state not in LEGACY_VALID_STATES:
        raise ValueError(f"invalid legacy state {state}")
    if pattern == "manual":
        return validate_states(list(manual or [0] * n), profile)
    if pattern == "fill":
        return [state] * n
    if pattern == "sequential":  # cycles the nine legacy states across patches, shifting each step
        return [LEGACY_VALID_STATES[(i + step) % 9] for i in range(n)]
    if pattern == "checkerboard":  # alternates phase every step
        return [state if ((i // cols + i % cols + step) % 2) else 0 for i in range(n)]
    if pattern == "single":
        if not 0 <= patch < n:
            raise ValueError(f"patch must be 0..{n - 1}")
        return [state if i == patch else 0 for i in range(n)]
    if pattern == "moving":  # one active patch walking row-major
        return [state if i == step % n else 0 for i in range(n)]
    if pattern == "random":
        rng = random.Random(seed * 1_000_003 + step)
        return [rng.choice(LEGACY_VALID_STATES) for _ in range(n)]
    raise ValueError(f"unknown pattern {pattern!r}")


class StateSource:
    """Stateful wrapper: numbers commands and advances the pattern step. One per comms session."""

    def __init__(self, profile: str, pattern: str = "sequential", **params):
        self.profile, self.pattern, self.params = profile, pattern, params
        self.step = 0
        self.next_id = 0
        generate(pattern, profile, 0, **params)  # validate eagerly

    def next(self) -> StateCommand:
        states = generate(self.pattern, self.profile, self.step, **self.params)
        cmd = StateCommand(self.next_id, tuple(states), "manual" if self.pattern == "manual" else f"pattern:{self.pattern}",
                           self.step)
        self.next_id += 1
        self.step += 1
        return cmd
