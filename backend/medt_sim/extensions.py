"""Extension point for combined pipelines / classifiers (simulator-specific).

No combined edge-density + DIS implementation exists in the MED-T reference
branches inspected (see docs/combined-pipeline-integration.md). This module
defines how one plugs in *without* changing the engine:

* A strategy receives the finished, synchronised ``FeatureFrame`` (both
  independent extractor outputs for the same frame id) plus read-only access
  to the shared grayscale frame and raw flow field.
* It returns a ``CombinedOutput`` that is attached to the frame and shown in
  the UI. It must not mutate the feature frame.
* Strategies are registered by name and selected with
  ``SimulatorConfig.combined_strategy``. Only ``"none"`` is built in: the
  simulator deliberately ships no combined classifier in Phase 2.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Protocol

import numpy as np

from .contracts import CombinedOutput, FeatureFrame


@dataclass(frozen=True)
class StrategyInputs:
    features: FeatureFrame
    gray: np.ndarray  # processed grayscale frame (read-only by convention)
    flow: Optional[np.ndarray]  # raw DIS flow HxWx2, or None when no history
    residual_flow: Optional[np.ndarray]  # compensated flow, or None


class CombinedStrategy(Protocol):
    name: str
    version: str
    label: str  # shown verbatim in the UI; must state approval status

    def process(self, inputs: StrategyInputs) -> CombinedOutput: ...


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
