"""Extension point for combined pipelines / classifiers (simulator-specific).

No combined edge-density + DIS implementation exists in the MED-T reference branches inspected (see
docs/combined-pipeline-integration.md). This module defines how one plugs in *without* changing the engine.

Contract (EXT-01, Phase 2.1):

* Inputs are protected. ``features`` is a deep copy owned by the strategy call. ``gray``, ``flow`` and
  ``residual_flow`` are read-only NumPy views (``flags.writeable == False``); writing raises ValueError.
  Strategies that need scratch space must copy.
* Output is validated by ``validate_output``. Every ``per_patch`` list must have exactly one entry per active
  patch, in ``patch_id`` order. Values must be finite floats or ``None`` (unavailable). An invalid output is
  dropped and reported in ``FeatureFrame.combined_error``; the independent features are unaffected.
* Lifetime: one instance per engine session. It is re-created only when ``combined_strategy`` changes or a new
  session starts. When flow continuity breaks (new continuity generation, history reset), the pipeline calls
  the optional ``reset(reason)`` method.
* Strategy execution time is part of ``stage_ms.total`` and is also reported as ``stage_ms.combined_strategy``.
* The frontend does NOT render ``CombinedOutput`` yet. It is available on the WebSocket and REST payloads
  only. A renderer will be added once the team's output schema is known.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

import numpy as np

from .contracts import CombinedOutput, FeatureFrame


def readonly(a: Optional[np.ndarray]) -> Optional[np.ndarray]:
    if a is None:
        return None
    v = a.view()
    v.flags.writeable = False
    return v


@dataclass(frozen=True)
class StrategyInputs:
    features: FeatureFrame  # deep copy; mutations do not reach the engine
    gray: np.ndarray  # read-only HxW uint8: the grayscale both extractors used
    flow: Optional[np.ndarray]  # read-only HxWx2 float32 raw DIS flow, or None (no history)
    residual_flow: Optional[np.ndarray]  # read-only compensated flow, or None


class CombinedStrategy(Protocol):
    name: str
    version: str
    label: str  # shown verbatim in the UI; must state approval status

    def process(self, inputs: StrategyInputs) -> CombinedOutput: ...

    # optional: def reset(self, reason: str) -> None


class StrategyOutputError(ValueError):
    pass


def validate_output(out: object, patch_count: int) -> CombinedOutput:
    if not isinstance(out, CombinedOutput):
        raise StrategyOutputError(f"strategy returned {type(out).__name__}, expected CombinedOutput")
    for key, values in out.per_patch.items():
        if len(values) != patch_count:
            raise StrategyOutputError(f"per_patch[{key!r}] has {len(values)} values; the active grid has "
                                      f"{patch_count} patches")
        for i, v in enumerate(values):
            if v is not None and not math.isfinite(v):
                raise StrategyOutputError(f"per_patch[{key!r}][{i}] is not finite ({v}); use None for unavailable")
    return out


EXPERIMENTAL_LABEL = "Experimental simulator integration — not an approved MED-T production pipeline"

_REGISTRY: dict[str, Callable[[], CombinedStrategy]] = {}


def register(name: str, factory: Callable[[], CombinedStrategy]) -> None:
    if name == "none":
        raise ValueError("'none' is reserved")
    _REGISTRY[name] = factory


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def available() -> list[str]:
    return ["none", *sorted(_REGISTRY)]


def create(name: str) -> Optional[CombinedStrategy]:
    if name == "none":
        return None
    if name not in _REGISTRY:
        raise ValueError(f"unknown combined strategy {name!r}; available: {available()}")
    return _REGISTRY[name]()
