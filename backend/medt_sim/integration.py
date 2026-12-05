"""Phase 4B integrated vision-to-tactile session (SIMULATOR-SPECIFIC orchestration; no algorithm is duplicated).

Pipeline (one integrated session)::

    vision Engine session (source -> preprocessing -> Canny edge density + DIS flow -> FeatureFrame)
      -> classification (tactile.classify, pinned classifier + live normalization)       [coordinator thread]
      -> canonical export (experimental_wire_states / legacy_wire_states; whole batch or nothing)
      -> comms session state source (one packet per NEW actionable result, latest-valid)   [comms worker thread]
      -> V1 encode -> virtual UART (delay/drop/corrupt/truncate/FIFO) -> receiver
      -> receiver-APPLIED events (comms runtime log, receiver virtual time)
      -> ErmArray.apply_wire_states under the pinned mapping (experimental profile)        [coordinator thread]
         or the native firmware's own LED output (legacy profile; no motor model)

Ownership. The coordinator owns ONE integrated session, which coordinates exactly one vision session and one comms
session through the accepted Engine / CommsEngine lifecycles (no weaker lifecycle is introduced). While an integrated
session exists (including a failed start or an incomplete stop that still owns resources) the API refuses standalone
control of those engines (``owns_resources``). Stop reports success only when the vision session, the comms session
(physical release AND accounting, ADR-0011/ADR-0013, Phase 3.10) and the coordinator thread are all retired;
otherwise the integrated session stays current and Stop can be retried.

Receiver authority. Motors are never driven from classifier intent. Only commands the receiver APPLIED (accepted and
applied, single-packet frame provenance, receiver basis) are applied, at their receiver virtual application time
(ceil to integer us), in receiver order, under the mapping pinned for the session. Mixed-provenance and host-inferred
evidence never drive motors. A dropped/rejected/incomplete packet is "no new command" (never an implied off); the
motors keep evolving along the receiver timeline (comms virtual time), so expiry and pulses stay observable.

Clocks (never mixed without labelling): source time (FeatureFrame.source_time_s, its time_basis), capture/processing
wall clock (engine monotonic ns), classification wall clock, comms VIRTUAL time (packet enqueue, UART delivery,
receiver application; starts at 0 per comms session and advances one send period per tick, paced in wall time by the
comms worker), motor time == comms virtual time.

Freshness policy (bounded): only the newest classification result is kept as the transmit candidate. Each comms tick
sends it once if it is NEW and ACTIONABLE; a superseded actionable result that never reached a tick is counted, a
tick with no new actionable result sends nothing (no stale result is re-sent as fresh, nothing is fabricated).
"""
from __future__ import annotations

import copy
import json
import logging
import math
import threading
import time
import uuid
from collections import deque
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .comms.runtime import CommsAccountingOutstanding, CommsEngine, CommsStopTimeout
from .comms.states import StateCommand
from .comms.uart import UartConfig
from .engine import Engine, StopTimeout
from .tactile import presets as P
from .tactile.classify import classify_feature_frame
from .tactile.contracts import (ClassifierConfig, ExperimentalMapping, LegacyMapping, MappingEntry,
                                NormalizationConfig, PatternSpec)
from .tactile.erm import ErmArray, ErmParams
from .hardware.profiles import Pca9685Settings

log = logging.getLogger(__name__)

PROFILES = {"experimental24": {"grid": "6x4", "rows": 6, "cols": 4},
            "legacy16": {"grid": "4x4", "rows": 4, "cols": 4}}
EXAMPLE_LABEL = "EXPERIMENTAL EXAMPLE - not a team-approved configuration"

# ------------------------------------------------------------------------------------------------ example presets
# Integration-only EXAMPLE mappings for the three-level strategies (the accepted Phase 4A presets cover the table
# and weighted strategies). Placeholders, like every Phase 4A preset: not team-approved semantics.
_STEADY = {"steady": PatternSpec(kind="continuous")}
_THREE_LEVEL_DUTY = (0.3, 0.65, 1.0)


def _three_level(name: str, cats: tuple[str, str, str]) -> ExperimentalMapping:
    return ExperimentalMapping(name=name, intensity_duty=_THREE_LEVEL_DUTY, off_is_intensity_level=False,
                               patterns=_STEADY,
                               entries={c: MappingEntry(wire_state=i, intensity_level=i, pattern="steady")
                                        for i, c in enumerate(cats)})


EXAMPLE_EDGE_THREE_LEVEL = _three_level("example_edge_three_level", ("texture_low", "texture_mid", "texture_high"))
EXAMPLE_MOTION_THREE_LEVEL = _three_level("example_motion_three_level", ("motion_low", "motion_mid", "motion_high"))
EXAMPLE_LEGACY_EDGE = LegacyMapping(name="example_legacy_edge_depth",
                                    entries={"texture_low": 0, "texture_mid": 1, "texture_high": 2})
EXAMPLE_LEGACY_MOTION = LegacyMapping(name="example_legacy_motion_depth",
                                      entries={"motion_low": 0, "motion_mid": 1, "motion_high": 2})
EXAMPLE_LEGACY_FIVE = LegacyMapping(name="example_legacy_five_level",
                                    entries={"s0": 0, "s1": 1, "s2": 2, "s3": 6, "s4": 10})

CLASSIFIERS: dict[str, ClassifierConfig] = {
    "combined_table": P.EXAMPLE_COMBINED_TABLE, "combined_weighted": P.EXAMPLE_COMBINED_WEIGHTED,
    "edge_only": P.EXAMPLE_EDGE_ONLY, "motion_only": P.EXAMPLE_MOTION_ONLY}
EXPERIMENTAL_MAPPINGS: dict[str, ExperimentalMapping] = {m.name: m for m in (
    P.EXAMPLE_NINE_STATE_MAPPING, P.EXAMPLE_FIVE_LEVEL_OFF_INCLUDED, EXAMPLE_EDGE_THREE_LEVEL,
    EXAMPLE_MOTION_THREE_LEVEL)}
LEGACY_MAPPINGS: dict[str, LegacyMapping] = {m.name: m for m in (
    P.EXAMPLE_LEGACY_TABLE, EXAMPLE_LEGACY_FIVE, EXAMPLE_LEGACY_EDGE, EXAMPLE_LEGACY_MOTION)}
# strategy -> (default experimental mapping, default legacy mapping): category sets that match
DEFAULT_MAPPINGS = {
    "combined_table": ("example_nine_state_off_separate", "example_legacy_table"),
    "combined_weighted": ("example_five_level_off_included", "example_legacy_five_level"),
    "edge_only": ("example_edge_three_level", "example_legacy_edge_depth"),
    "motion_only": ("example_motion_three_level", "example_legacy_motion_depth"),
}


def _categories(clf: ClassifierConfig) -> set[str]:
    if clf.strategy == "combined_table":
        return {c for row in clf.table for c in row}
    return set(clf.level_categories)


class IntegrationConfig(BaseModel):
    """Integrated-session configuration. ``normalization`` is LIVE-EDITABLE (each result embeds the snapshot it was
    classified with); everything else is pinned for a session and changes only through Restart."""
    model_config = ConfigDict(extra="forbid")
    revision: int = 0
    profile: Literal["experimental24", "legacy16"] = "experimental24"
    strategy: Literal["combined_table", "combined_weighted", "edge_only", "motion_only"] = "combined_table"
    experimental_mapping: Optional[str] = Field(None, description="None = the strategy's default example mapping")
    legacy_mapping: Optional[str] = Field(None, description="None = the strategy's default example legacy mapping")
    normalization: NormalizationConfig = P.EXAMPLE_NORMALIZATION
    unavailable_policy: Literal["no_command", "mapping"] = Field(
        "no_command", description="no_command: a batch with any unavailable patch is not actionable (default). "
        "mapping: use the mapping's explicit 'unavailable' entry (e.g. an explicit off) if it defines one")
    motor: ErmParams = Field(ErmParams(command_timeout_us=250_000),
                             description="Illustrative motor parameters (EXAMPLE; not measured)")
    send_hz: float = Field(20.0, ge=0.5, le=60.0, description="Comms send rate (reference sender: 20 Hz = 50 ms)")
    uart: UartConfig = UartConfig()
    # Phase 6A output hardware (experimental24 only). direct_erm = the accepted Phase 4B behaviour (default).
    output: Literal["direct_erm", "dual_pca9685"] = Field(
        "direct_erm", description="dual_pca9685: receiver-applied commands drive the motors THROUGH the modeled "
                                  "2x PCA9685 / I2C layer (requested vs effective duty)")
    pca9685: Pca9685Settings = Pca9685Settings()

    @model_validator(mode="after")
    def _check(self):
        if self.output == "dual_pca9685" and self.profile != "experimental24":
            raise ValueError("output 'dual_pca9685' needs profile experimental24 (24 channels); legacy16 uses the "
                             "native LED firmware output")
        exp, leg = DEFAULT_MAPPINGS[self.strategy]
        name = self.experimental_mapping or exp
        if name not in EXPERIMENTAL_MAPPINGS:
            raise ValueError(f"unknown experimental mapping {name!r}; available {sorted(EXPERIMENTAL_MAPPINGS)}")
        lname = self.legacy_mapping or leg
        if lname not in LEGACY_MAPPINGS:
            raise ValueError(f"unknown legacy mapping {lname!r}; available {sorted(LEGACY_MAPPINGS)}")
        return self

    def classifier(self) -> ClassifierConfig:
        return CLASSIFIERS[self.strategy]

    def exp_mapping(self) -> ExperimentalMapping:
        return EXPERIMENTAL_MAPPINGS[self.experimental_mapping or DEFAULT_MAPPINGS[self.strategy][0]]

    def leg_mapping(self) -> LegacyMapping:
        return LEGACY_MAPPINGS[self.legacy_mapping or DEFAULT_MAPPINGS[self.strategy][1]]


LIVE_FIELDS = {"normalization"}  # editable while a session runs; every other field needs Restart


class IntegrationBusy(RuntimeError):
    """A standalone session is active, or the integrated session still owns resources."""


class IntegratedSessionActive(IntegrationBusy):
    """A standalone state-changing operation was refused because an integrated session owns the engines."""


class ExperimentActive(IntegrationBusy):
    """Phase 5A: the integrated session is owned by a running controlled experiment."""


class IntegrationStopIncomplete(RuntimeError):
    """Stop could not retire every owned resource; the integrated session stays current (retry Stop)."""


def export_wire_states(result, profile: str, unavailable_policy: str) -> tuple[Optional[list], Optional[str]]:
    """THE integrated export rule (shared by the coordinator and the Phase 5B embedded workload): a classification
    result -> (wire states, None) if actionable, else (None, reason). experimental24 with ``no_command``: any
    unavailable patch makes the batch not actionable (no partial batch, no implied off)."""
    try:
        if profile == "experimental24":
            unavailable = [p for p in result.patches if not p.valid]
            if unavailable and unavailable_policy == "no_command":
                raise ValueError(
                    f"{len(unavailable)} of {len(result.patches)} patch(es) unavailable (" + "; ".join(
                        f"patch {p.patch_id}: {', '.join(p.unavailable_reasons)}" for p in unavailable[:4])
                    + ("; …" if len(unavailable) > 4 else "") + "); integrated policy: unavailable patches "
                    "produce no command (no partial batch, no implied off)")
            return result.experimental_wire_states(), None
        return result.legacy_wire_states(), None
    except ValueError as e:
        return None, str(e)


def mapping_wire_states(m: ExperimentalMapping) -> set[int]:
    states = {e.wire_state for e in m.entries.values()}
    states |= {e.wire_state for e in (m.unavailable, m.unmapped) if e is not None}
    return states


def merge_integration_config(base: IntegrationConfig, patch: dict) -> IntegrationConfig:
    """THE integrated-configuration merge (PATCH /api/integrated/config, experiments and their validation): top-level
    fields replace; a dict field is merged ONE level deep (``{**base[k], **patch[k]}``); revision + 1; validated."""
    d = base.model_dump()
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(d.get(k), dict):
            d[k] = {**d[k], **v}
        else:
            d[k] = v
    d["revision"] = base.revision + 1
    return IntegrationConfig.model_validate(d)


# ------------------------------------------------------------------------------------------------ comms source
class ClassifierStateSource:
    """The comms session's state source in integrated mode. ``next()`` (called by the comms tick) returns a
    StateCommand for the newest classification result if it is NEW and ACTIONABLE, otherwise None (no packet).
    Deep copies (the comms enqueue transaction) share the coordinator and copy only the local counters."""

    def __init__(self, coordinator: "IntegrationCoordinator", isession: "IntegratedSession"):
        self._coord, self._isession = coordinator, isession
        self.next_id = 0
        self.last_reason: Optional[str] = None

    def __deepcopy__(self, memo):
        return copy.copy(self)

    def next(self) -> Optional[StateCommand]:
        cand, why = self._coord._take_candidate(self._isession)
        self.last_reason = why
        if cand is None:
            return None
        cmd = StateCommand(self.next_id, tuple(cand["states"]), "classifier", cand["result_seq"],
                           source_frame=copy.deepcopy(cand["provenance"]))
        self.next_id += 1
        return cmd


# ------------------------------------------------------------------------------------------------ session
class IntegratedSession:
    def __init__(self, cfg: IntegrationConfig):
        self.id = uuid.uuid4().hex
        self.cfg = cfg  # pinned (normalization is replaced by live edits; see ``norm``)
        self.state = "starting"  # starting | running | error | stopping | retiring | start_failed | stopped
        self.error: Optional[str] = None
        self.lock = threading.Lock()
        self.stop_evt = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.profile = cfg.profile
        self.clf = cfg.classifier()
        self.norm = cfg.normalization
        self.mapping = cfg.exp_mapping() if cfg.profile == "experimental24" else None
        self.legacy = cfg.leg_mapping() if cfg.profile == "legacy16" else None
        self.mapping_id = self.mapping.config_id() if self.mapping else None
        self.legacy_id = self.legacy.config_id() if self.legacy else None
        self.clf_id = self.clf.config_id()
        rows, cols = PROFILES[cfg.profile]["rows"], PROFILES[cfg.profile]["cols"]
        self.rows, self.cols = rows, cols
        self.motors = ErmArray(rows * cols, cfg.motor) if cfg.profile == "experimental24" else None
        self.pca = None  # Phase 6A: the modeled dual-PCA9685 output stage (output == dual_pca9685)
        if self.motors is not None and cfg.output == "dual_pca9685":
            from .hardware.output import PcaOutputStage
            self.pca = PcaOutputStage(cfg.pca9685, cfg.motor)
        self.vision_session_id: Optional[str] = None
        self.vision_sessions: list[str] = []
        self.comms: Any = None  # the CommsSession this integrated session started
        self.comms_session_id: Optional[str] = None
        self.started_wall = time.time()
        # classification (coordinator thread writes; comms source and snapshots read; all under self.lock)
        self.result_seq = 0
        self.latest: Optional[dict] = None  # newest classification decision (the transmit candidate)
        self.last_actionable: Optional[dict] = None
        self.decisions: deque[dict] = deque(maxlen=40)
        self.last_frame_key: Optional[tuple] = None
        self.sent_seq = -1  # result_seq of the newest result handed to comms
        self.counts = {"frames_classified": 0, "actionable": 0, "not_actionable": 0, "classification_failed": 0,
                       "superseded_unsent": 0, "frames_skipped": 0, "sent": 0, "no_new_command_ticks": 0,
                       "motor_applications": 0, "applications_skipped": 0, "rx_events_lost": 0}
        self.classify_ms: deque[float] = deque(maxlen=200)
        self.classify_wall: deque[float] = deque(maxlen=200)
        # receiver-authorized output
        self.rx_cursor = 0
        self.applications: deque[dict] = deque(maxlen=40)
        self.skipped: deque[dict] = deque(maxlen=20)
        self.motor_trace: deque[tuple] = deque(maxlen=600)  # (t_us, [normalized speed per channel])
        self.motor_t_us = 0


def _frame_provenance(isession: IntegratedSession, f, result, seq: int) -> dict:
    return {"integrated_session_id": isession.id, "result_seq": seq, "vision_session_id": f.session_id,
            "frame_id": f.frame_id, "config_revision": f.config_revision,
            "continuity_generation": f.continuity_generation, "source_kind": f.source_kind,
            "source_frame_index": f.source_frame_index, "source_time_s": f.source_time_s,
            "time_basis": f.time_basis, "grid_mode": f.grid_mode, "classifier_id": result.classifier_id,
            "classifier_strategy": result.classifier_strategy, "normalization_id": result.normalization_id,
            "mapping_id": result.mapping_id, "mapping_name": result.mapping_name,
            "legacy_mapping_id": result.legacy_mapping_id, "legacy_mapping_name": result.legacy_mapping_name}


def _patch_view(p) -> dict:
    e = p.experimental
    return {"patch_id": p.patch_id, "row": p.row, "col": p.col, "edge_density": p.edge_density, "motion": p.motion,
            "motion_source": p.motion_source, "edge_norm": p.edge_norm, "motion_norm": p.motion_norm,
            "category": p.category, "valid": p.valid, "reasons": list(p.unavailable_reasons),
            "wire_state": e.wire_state if e is not None else None,
            "command": None if e is None else {"off": e.off, "intensity_level": e.intensity_level, "duty": e.duty,
                                               "pattern": e.pattern,
                                               "pattern_kind": e.pattern_spec.kind if e.pattern_spec else None},
            "legacy_state": p.legacy_state}


# ------------------------------------------------------------------------------------------------ coordinator
class IntegrationCoordinator:
    PERIOD_S = 0.01  # coordinator poll period (wall clock); classification itself follows vision frames
    PUBLISH_S = 0.1

    def __init__(self, engine: Engine, comms: CommsEngine, join_timeout_s: float = 5.0):
        self.engine, self.comms = engine, comms
        self.join_timeout_s = join_timeout_s
        self._lifecycle = threading.Lock()
        # Phase 4B.1: the OPERATION GATE. Every state-changing operation on the shared vision/comms engines that goes
        # through the API takes it: integrated lifecycle/configuration AND standalone operations (``standalone``,
        # ``route_vision_config``). The ownership decision and the mutation therefore happen inside one critical
        # section: a standalone operation completes entirely before integrated ownership is acquired, or it is
        # refused/routed afterwards. Lock order: gate -> _lifecycle -> engine/comms locks. Never taken by the
        # coordinator thread, the publisher, snapshots or WebSockets (observation is never blocked by it).
        self._gate = threading.RLock()
        self._requested = IntegrationConfig()
        self._session: Optional[IntegratedSession] = None
        self._last: Optional[IntegratedSession] = None
        self._last_error: Optional[str] = None
        self.epoch_wall = time.time()
        self._pub_lock = threading.Lock()
        self._seq = 0
        self._message: tuple[int, str] = (0, "")
        self._pub_stop = threading.Event()
        self._test_hooks: dict = {}
        # Phase 5A: observation sink (performance instrumentation). Called from the coordinator thread OUTSIDE every
        # lock; a failing sink never affects the pipeline. None = no instrumentation events.
        self.event_sink = None
        # Phase 5A: while a controlled experiment owns the integrated session, only that experiment may operate it.
        self._experiment_owner: Optional[str] = None
        self._publisher = threading.Thread(target=self._publish_loop, name="integration-publisher", daemon=True)
        self._publisher.start()

    # ------------------------------------------------------------------ helpers
    def _hook(self, name, *args):
        h = self._test_hooks.get(name)
        if h:
            h(*args)

    def _emit(self, ev: dict) -> None:
        sink = self.event_sink
        if sink is not None:
            try:
                sink(ev)
            except Exception:
                log.exception("integration event sink failed")

    @property
    def experiment_owner(self) -> Optional[str]:
        return self._experiment_owner

    def _check_owner(self, owner: Optional[str]) -> None:
        """Phase 5A/5A.1: while a controlled experiment holds the workstation (admission, preparation, execution,
        cleanup and configuration restoration), only that experiment may change engine state or configuration."""
        if self._experiment_owner is not None and owner != self._experiment_owner:
            raise ExperimentActive(f"a Performance Laboratory experiment ({self._experiment_owner}) owns the vision "
                                   "and comms engines until it has stopped and restored the configuration; cancel "
                                   "it in the Performance Laboratory instead")

    def acquire_experiment(self, owner: str, precheck=None) -> None:
        """Phase 5A.1: explicit experiment ownership, held from admission until the runner releases it after the
        last run's cleanup and configuration restoration. Decided under the operation gate, so it cannot interleave
        with a standalone or integrated operation. ``precheck`` (runner policy) runs inside the same section."""
        with self._gated("experiment_acquire"):
            if self._experiment_owner is not None and self._experiment_owner != owner:
                raise ExperimentActive(f"experiment ownership is held by {self._experiment_owner}")
            if precheck is not None:
                precheck()
            if self._session is not None:
                raise IntegrationBusy(f"integrated session is {self._session.state}; Stop it first")
            self._experiment_owner = owner

    def release_experiment(self, owner: str) -> None:
        with self._gated("experiment_release"):
            if self._experiment_owner == owner:
                self._experiment_owner = None

    def configure_and_start(self, vision_patch: dict, config_patch: dict, owner: str) -> "IntegratedSession":
        """Phase 5A: configure the vision engine and the integrated session and start it as ONE gated operation on
        behalf of an experiment that holds ownership (``acquire_experiment``)."""
        with self._gated("experiment_start"):
            if self._experiment_owner is None or owner != self._experiment_owner:
                raise ExperimentActive("configure_and_start requires the experiment to hold ownership")
            if self._session is not None:
                raise IntegrationBusy(f"integrated session is {self._session.state}; Stop it first")
            self.engine.update_config(vision_patch)
            self.update_config(config_patch, owner=owner)
            return self.start(owner=owner)

    def _gated(self, op: str):
        self._hook("before_gate", op)
        if not self._gate.acquire(timeout=30.0):
            raise IntegrationBusy(f"another engine operation is in progress ({op}); retry")
        return _Release(self._gate)

    def exclusive(self, op: str):
        """Phase 6A.1: the operation gate for a multi-step operation owned by another component (hardware
        activation). Inside it no Start, Stop, standalone operation or experiment admission can interleave; the
        caller may re-enter ``update_config`` (the gate is re-entrant; lock order gate -> _lifecycle unchanged)."""
        return self._gated(op)

    def standalone(self, fn, *args, owner: Optional[str] = None):
        """Run a STANDALONE state-changing engine operation (API) only if no integrated session owns the engines;
        the check and the operation are one critical section under the operation gate. Phase 5A.1: refused while
        an experiment holds ownership (``owner`` lets the experiment restore the standalone configuration)."""
        with self._gated(getattr(fn, "__name__", "standalone")):
            self._check_owner(owner)
            if self._session is not None:
                raise IntegratedSessionActive(
                    f"the integrated session ({self._session.state}) owns the vision and comms engines; use the "
                    "Integrated workspace (or Stop it) instead")
            self._hook("standalone_after_check", fn)
            return fn(*args)

    def route_vision_config(self, patch: dict, owner: Optional[str] = None):
        """/api/config: routed to the integrated session while it owns the engines (grid pinned), otherwise the
        standalone vision engine; decided and executed under the operation gate."""
        with self._gated("vision_config"):
            self._check_owner(owner)
            if self._session is not None:
                return self.update_vision(patch)
            self._hook("standalone_after_check", self.engine.update_config)
            return self.engine.update_config(patch)

    def _locked(self):
        if not self._lifecycle.acquire(timeout=30.0):
            raise IntegrationBusy("integration lifecycle busy")
        return _Release(self._lifecycle)

    @property
    def config(self) -> IntegrationConfig:
        return self._requested

    @property
    def session(self) -> Optional[IntegratedSession]:
        return self._session

    def owns_resources(self) -> bool:
        """True while an integrated session exists (running, failed-but-owning, or stopping)."""
        return self._session is not None

    # ------------------------------------------------------------------ configuration
    def update_config(self, patch: dict, owner: Optional[str] = None) -> IntegrationConfig:
        with self._gated("integrated_config"), self._locked():
            self._check_owner(owner)
            new = merge_integration_config(self._requested, patch)
            s = self._session
            if s is not None:
                changed = {k for k in IntegrationConfig.model_fields if k != "revision"
                           and getattr(new, k) != getattr(self._requested, k)}
                pinned = changed - LIVE_FIELDS
                if pinned:
                    raise IntegrationBusy(f"{sorted(pinned)} are pinned for the running integrated session; Stop and "
                                          "Start (Restart) to apply them. Live-editable: " + ", ".join(sorted(LIVE_FIELDS)))
                with s.lock:
                    s.norm = new.normalization  # results classified from now on embed the new snapshot
            self._requested = new
        self._publish()
        return new

    # ------------------------------------------------------------------ lifecycle
    def start(self, owner: Optional[str] = None) -> IntegratedSession:
        with self._gated("integrated_start"), self._locked():
            self._check_owner(owner)
            if self._session is not None:
                raise IntegrationBusy(f"integrated session is {self._session.state}; Stop it first")
            self._claim_engines()
            cfg = self._requested
            s = IntegratedSession(cfg)
            self._session = s  # provisional ownership from here: Stop can always reach what Start acquires
            try:
                grid = PROFILES[cfg.profile]["grid"]
                self.engine.update_config({"grid": {"mode": grid}})
                self.comms.update_config({"profile": cfg.profile, "send_hz": cfg.send_hz,
                                          "uart": cfg.uart.model_dump(), "pattern": "fill"})
                self._hook("before_vision_start", s)
                self.engine.start()
                vs = self.engine.session
                s.vision_session_id = vs.id if vs is not None else None
                if s.vision_session_id:
                    s.vision_sessions.append(s.vision_session_id)
                self._hook("before_comms_start", s)
                valid = mapping_wire_states(s.mapping) if s.mapping is not None else None
                prior = self.comms.session
                try:
                    cs = self.comms.start(source_factory=lambda _cs: ClassifierStateSource(self, s),
                                          valid_nibbles=valid)
                except Exception:
                    self._adopt_provisional_comms(s, prior)  # Phase 4B.1: a retained start_failed session is ours
                    raise
                s.comms, s.comms_session_id = cs, cs.id
                self._hook("before_worker_start", s)
                s.thread = threading.Thread(target=self._run, args=(s,), name=f"integration-{s.id[:8]}", daemon=True)
                s.thread.start()
                self.comms.set_continuous(True)
                with s.lock:
                    s.state = "running"
            except Exception as e:
                self._rollback(s, e)
                raise
            self._last_error = None
        self._publish()
        return s

    def _adopt_provisional_comms(self, s: IntegratedSession, prior) -> None:
        """Phase 4B.1: CommsEngine.start publishes its provisional session before acquiring anything and keeps it
        current (start_failed) if rollback leaves resources. Take responsibility for exactly that session: it is new
        (not ``prior``) and its state source is this integrated session's. Nothing unrelated is ever adopted (the
        operation gate excludes standalone operations while Start runs)."""
        cur = self.comms.session
        src = getattr(cur, "source", None) if cur is not None else None
        if cur is not None and cur is not prior and isinstance(src, ClassifierStateSource) and src._isession is s:
            s.comms, s.comms_session_id = cur, cur.id

    def _claim_engines(self) -> None:
        """Refuse while a STANDALONE session is active; clear finished standalone sessions (their own Stop)."""
        vs = self.engine.session
        if vs is not None:
            if vs.state in ("running", "paused"):
                raise IntegrationBusy("a standalone vision session is running; stop it before starting integrated mode")
            self.engine.stop()  # ended / error: the accepted Stop releases it (raises if it cannot)
        cs = self.comms.session
        if cs is not None:
            if cs.state == "running":
                raise IntegrationBusy("a standalone comms session is running; stop it before starting integrated mode")
            self.comms.stop()

    def _rollback(self, s: IntegratedSession, cause: Exception) -> None:
        with s.lock:
            s.error = f"start failed: {type(cause).__name__}: {cause}"
        errors = self._release(s)
        with s.lock:
            if errors:
                s.state = "start_failed"  # still owns something: stays current, Stop retries
                s.error += "; cleanup incomplete: " + "; ".join(errors)
            else:
                s.state = "stopped"
        if not errors:
            self._session, self._last = None, s
        self._last_error = s.error

    def stop(self, owner: Optional[str] = None) -> None:
        with self._gated("integrated_stop"), self._locked():
            s = self._session
            if s is None:
                return
            self._check_owner(owner)
            with s.lock:
                if s.state not in ("start_failed",):
                    s.state = "stopping"
            self._publish()
            errors = self._release(s)
            with s.lock:
                if errors:
                    s.state = "start_failed" if s.state == "start_failed" else "retiring"
                    s.error = "stop incomplete: " + "; ".join(errors) + "; the integrated session still owns them " \
                              "(retry Stop)"
                else:
                    s.state = "stopped"
            if errors:
                self._publish()
                raise IntegrationStopIncomplete(s.error)
            self._session, self._last = None, s  # Phase 5A.1: experiment ownership is NOT released by Stop
        self._publish()

    def restart(self) -> IntegratedSession:
        with self._gated("integrated_restart"):  # re-entrant: no standalone operation between Stop and Start
            self._check_owner(None)
            self.stop()
            return self.start()

    def _release(self, s: IntegratedSession) -> list[str]:
        """Stop everything this session started, each through its accepted lifecycle; returns what remains."""
        errors: list[str] = []
        s.stop_evt.set()
        if s.thread is not None and s.thread.is_alive():
            s.thread.join(self.join_timeout_s)
            if s.thread.is_alive():
                errors.append("coordinator thread did not exit")
        cs = s.comms
        if cs is not None and self.comms.session is cs:
            if cs.continuous:
                try:
                    self.comms.set_continuous(False)
                except Exception as e:
                    errors.append(f"comms worker: {e}")
            try:
                self.comms.stop()  # also retries a retained start_failed / retiring session (accepted contract)
            except (CommsAccountingOutstanding, CommsStopTimeout) as e:
                errors.append(f"comms: {e}")
            except Exception as e:
                errors.append(f"comms: {type(e).__name__}: {e}")
            if self.comms.session is cs and not any(x.startswith("comms") for x in errors):
                errors.append(f"comms: session {cs.id[:8]} is still {cs.state} and owns unreleased resources")
        if s.comms is not None and not errors:
            try:
                self._apply_receiver_events(s)  # final: what the receiver applied before it stopped
            except Exception as e:
                log.warning("final receiver drain failed: %s", e)
        vs = self.engine.session
        if vs is not None and vs.id in s.vision_sessions:
            try:
                self.engine.stop()
            except StopTimeout as e:
                errors.append(f"vision: {e}")
            except Exception as e:
                errors.append(f"vision: {type(e).__name__}: {e}")
        return errors

    def pause(self) -> None:
        with self._gated("integrated_pause"):
            self._check_owner(None)
            self._require_running()
            self.engine.pause()
        self._publish()

    def resume(self) -> None:
        with self._gated("integrated_resume"):
            self._check_owner(None)
            self._require_running()
            self.engine.resume()
        self._publish()

    def update_vision(self, patch: dict) -> Any:
        """Vision configuration through the accepted Engine.update_config (source switches are transactional and
        start a new vision session, recorded in this integrated session's provenance). The grid is pinned by the
        receiver profile."""
        with self._gated("integrated_vision"):
            self._check_owner(None)
            return self._update_vision_gated(patch)

    def _update_vision_gated(self, patch: dict) -> Any:
        s = self._require_running()
        grid = (patch.get("grid") or {}).get("mode") if isinstance(patch.get("grid"), dict) else None
        if grid is not None and grid != PROFILES[s.profile]["grid"]:
            raise IntegrationBusy(f"the {s.profile} profile pins the {PROFILES[s.profile]['grid']} grid; change the "
                                  "receiver profile through Restart instead")
        out = self.engine.update_config(patch)
        vs = self.engine.session
        with s.lock:
            if vs is not None and vs.id not in s.vision_sessions:
                s.vision_sessions.append(vs.id)
                s.vision_session_id = vs.id
        self._publish()
        return out

    def _require_running(self) -> IntegratedSession:
        s = self._session
        if s is None or s.state not in ("running", "error"):
            raise RuntimeError("no running integrated session")
        return s

    def shutdown(self) -> dict:
        err = None
        try:
            self.stop(owner=self._experiment_owner)  # process shutdown overrides experiment ownership
        except Exception as e:
            err = str(e)
        self._experiment_owner = None
        self._pub_stop.set()
        self._publisher.join(2.0)
        return {"retired": self._session is None, "error": err}

    # ------------------------------------------------------------------ coordinator thread
    def _run(self, s: IntegratedSession) -> None:
        while not s.stop_evt.wait(self.PERIOD_S):
            try:
                self._classify_latest(s)
                self._apply_receiver_events(s)
                self._check_health(s)
            except Exception as e:  # never silent: the session shows the error; resources stay owned until Stop
                log.exception("integrated session %s failed", s.id)
                with s.lock:
                    s.state, s.error = "error", f"coordinator failure: {type(e).__name__}: {e}"
                break

    def _classify_latest(self, s: IntegratedSession) -> None:
        out = self.engine.latest
        vs = self.engine.session
        if out is None or vs is None or vs.id not in s.vision_sessions:
            return
        f = out.features
        if f.session_id not in s.vision_sessions:
            return
        key = (f.session_id, f.frame_id)
        with s.lock:
            if key == s.last_frame_key:
                return
            prev = s.last_frame_key
            norm = s.norm
        t0 = time.perf_counter()
        t_export = None
        try:
            result = classify_feature_frame(f, norm, s.clf, mapping=s.mapping, legacy=s.legacy)
            err = None
        except (ValueError, ValidationError) as e:
            result, err = None, f"classification failed: {e}"
        states, reason = None, err
        if result is not None:
            t_export = time.perf_counter()  # Phase 5A: classification (incl. normalization) ends; export starts
            states, reason = export_wire_states(result, s.profile, s.cfg.unavailable_policy)
        t_end = time.perf_counter()
        dt_ms = (t_end - t0) * 1000
        with s.lock:
            s.result_seq += 1
            seq = s.result_seq
            if prev is not None and prev[0] == f.session_id and f.frame_id > prev[1] + 1:
                s.counts["frames_skipped"] += f.frame_id - prev[1] - 1
            s.last_frame_key = key
            s.counts["frames_classified"] += 1
            old = s.latest
            if old is not None and old["actionable"] and old["result_seq"] > s.sent_seq:
                s.counts["superseded_unsent"] += 1  # never reached a comms tick: replaced by a newer result
            prov = _frame_provenance(s, f, result, seq) if result is not None else {
                "integrated_session_id": s.id, "result_seq": seq, "vision_session_id": f.session_id,
                "frame_id": f.frame_id, "config_revision": f.config_revision,
                "continuity_generation": f.continuity_generation, "grid_mode": f.grid_mode}
            d = {"result_seq": seq, "provenance": prov, "actionable": states is not None, "states": states,
                 "reason": reason, "patches": [_patch_view(p) for p in result.patches] if result else None,
                 "grid_rows": f.grid_rows, "grid_cols": f.grid_cols, "classify_ms": round(dt_ms, 3),
                 "classified_wall": time.time(),
                 "capture_to_classified_ms": round((time.perf_counter_ns() - self.engine.epoch_ns - f.capture_ns) / 1e6, 2)
                 if f.capture_ns else None}
            s.latest = d
            if d["actionable"]:
                s.counts["actionable"] += 1
                s.last_actionable = d
            elif result is None:
                s.counts["classification_failed"] += 1
            else:
                s.counts["not_actionable"] += 1
            s.decisions.append({k: d[k] for k in ("result_seq", "actionable", "reason", "classify_ms")}
                               | {"frame_id": f.frame_id, "vision_session_id": f.session_id})
            s.classify_ms.append(dt_ms)
            s.classify_wall.append(time.perf_counter())
        if self.event_sink is not None:
            cats: dict = {}
            if result is not None:
                for p in result.patches:
                    cats[p.category or "unavailable"] = cats.get(p.category or "unavailable", 0) + 1
            wires: dict = {}
            for w in states or ():
                wires[str(w)] = wires.get(str(w), 0) + 1
            self._emit({"ev": "classified", "integrated_session": s.id, "vision_session": f.session_id,
                        "frame_id": f.frame_id, "result_seq": seq, "t_ns": time.perf_counter_ns(),
                        "classify_ms": ((t_export or t_end) - t0) * 1000,
                        "export_ms": (t_end - t_export) * 1000 if t_export is not None else None,
                        "total_ms": dt_ms, "actionable": states is not None, "failed": result is None,
                        "categories": cats, "wire_states": wires})

    def _take_candidate(self, s: IntegratedSession) -> tuple[Optional[dict], Optional[str]]:
        """Called by the comms tick (comms op_lock held; takes only s.lock)."""
        with s.lock:
            d = s.latest
            if s.state not in ("running", "starting"):
                why = f"integrated session {s.state}"
            elif d is None:
                why = "no classification result yet"
            elif d["result_seq"] <= s.sent_seq:
                why = f"no new classification result since result {s.sent_seq} (vision paused, slower than the send " \
                      "rate, or ended)"
            elif not d["actionable"]:
                why = f"result {d['result_seq']} is not actionable: {d['reason']}"
            else:
                s.sent_seq = d["result_seq"]
                s.counts["sent"] += 1
                return copy.deepcopy(d), None
            s.counts["no_new_command_ticks"] += 1
            return None, why

    def _apply_receiver_events(self, s: IntegratedSession) -> None:
        cs = s.comms
        if cs is None:
            return
        events, settled, total, _ = self.comms.receiver_applied_since(cs, s.rx_cursor)
        if events and events[0]["index"] > s.rx_cursor:
            with s.lock:
                s.counts["rx_events_lost"] += events[0]["index"] - s.rx_cursor
        for ev in events:
            self._apply_one(s, ev)
            s.rx_cursor = ev["index"] + 1
        adv = None
        with s.lock:  # motor state is only mutated under s.lock (snapshots never see half an operation)
            if s.motors is not None and settled > s.motors.t_us:
                t_from = s.motors.t_us
                t0 = time.perf_counter_ns()
                if s.pca is not None:
                    s.pca.sync(s.motors, settled)  # pattern / expiry edges -> modeled register writes
                s.motors.advance_to(settled)  # the receiver timeline advances even without a new command
                dt = (time.perf_counter_ns() - t0) / 1e6
                self._sample_motors_locked(s)
                if self.event_sink is not None:
                    chans = s.motors.channels
                    adv = {"ev": "motor_advance", "integrated_session": s.id, "t_ns": time.perf_counter_ns(),
                           "advance_ms": dt, "advanced_us": settled - t_from, "motor_t_us": settled,
                           "expired_channels": sum(1 for c in chans if not c.off and not c.active(c.t_us)),
                           "off_channels": sum(1 for c in chans if c.off),
                           "segments_total": sum(c.segments for c in chans)}
            s.motor_t_us = s.motors.t_us if s.motors is not None else settled
        if adv is not None:
            self._emit(adv)

    def _apply_one(self, s: IntegratedSession, ev: dict) -> None:
        src = ev.get("source_frame") or {}
        entry = {"index": ev["index"], "packet_seq": ev["packet_seq"], "wire_frame_id": ev["wire_frame_id"],
                 "vt_applied_us": ev["vt_applied_us"], "states": ev["states"], "result_seq": src.get("result_seq"),
                 "frame_id": src.get("frame_id"), "vision_session_id": src.get("vision_session_id"),
                 "basis": ev["basis"], "frame_provenance": ev["frame_provenance"]}
        why = self._admission_refusal(s, ev, src)
        apply_ms = None
        with s.lock:
            if why is None and s.motors is not None:
                t = int(math.ceil(ev["vt_applied_us"]))  # first integer us at which the receiver has applied it
                if t < s.motors.t_us:  # never re-time a command: report it instead
                    why = f"receiver time {t} us precedes motor time {s.motors.t_us} us (sequencing error)"
                else:
                    t0 = time.perf_counter_ns()
                    if s.pca is not None:
                        s.pca.sync(s.motors, t)  # edges before the new command use the previous commands
                    s.motors.apply_wire_states(t, ev["states"], s.mapping)
                    if s.pca is not None:
                        s.pca.after_command(s.motors, t)
                    apply_ms = (time.perf_counter_ns() - t0) / 1e6
                    entry["vt_motor_us"] = t
                    self._sample_motors_locked(s)
            if why is not None:
                s.counts["applications_skipped"] += 1
                s.skipped.append({**entry, "reason": why})
            else:
                s.counts["motor_applications"] += 1
                s.applications.append(entry)
        if self.event_sink is not None:
            off = None
            if why is None and s.mapping is not None:
                off = sum(1 for w in ev["states"] if s.mapping.command_for_wire_state(w).off)
            self._emit({"ev": "applied" if why is None else "application_skipped", "integrated_session": s.id,
                        "t_ns": time.perf_counter_ns(), "packet_seq": ev["packet_seq"],
                        "vt_enqueue_us": ev.get("vt_enqueue_us"), "vt_delivered_us": ev.get("vt_delivered_us"),
                        "vt_applied_us": ev["vt_applied_us"], "basis": ev["basis"], "motor_apply_ms": apply_ms,
                        "explicit_off_channels": off, "reason": why})

    @staticmethod
    def _admission_refusal(s: IntegratedSession, ev: dict, src: dict) -> Optional[str]:
        """Phase 4B.1 final admission: a receiver-applied event becomes an integrated application only with
        confirmed receiver evidence AND this integrated session's classification provenance under the pinned
        mapping. The applied states are always the receiver-decoded ones (never classifier intent)."""
        expected_basis = "receiver" if s.motors is not None else "firmware_observed"
        if ev["basis"] != expected_basis:
            return f"evidence basis {ev['basis']!r} is not a receiver observation"
        if ev["frame_provenance"] == "mixed":
            return "mixed-packet frame provenance: not an independent decode of one packet"
        if not src or src.get("integrated_session_id") != s.id:
            return "packet carries no integrated classification provenance for this session (standalone or foreign)"
        if not isinstance(src.get("result_seq"), int) or src.get("vision_session_id") not in s.vision_sessions:
            return "packet provenance does not name a classification result of this integrated session"
        if src.get("classifier_id") != s.clf_id:
            return "packet was produced by a different classifier configuration"
        want, got = (s.mapping_id, src.get("mapping_id")) if s.mapping is not None else \
            (s.legacy_id, src.get("legacy_mapping_id"))
        if got != want:
            return "packet was produced under a different mapping (never reinterpreted)"
        return None

    @staticmethod
    def _sample_motors_locked(s: IntegratedSession) -> None:
        m = s.motors
        s.motor_trace.append((m.t_us, [round(c.omega_rpm / s.cfg.motor.omega_max_rpm, 4) for c in m.channels]))

    def pca_control(self, action: str, controller: Optional[int] = None, value: Optional[bool] = None,
                    count: int = 1) -> dict:
        """Phase 6A fault controls of the MODELED output (running dual_pca9685 session only): controller presence,
        output enable, injected transaction failures, reinitialisation. Never touches real hardware."""
        s = self._session
        if s is None or s.pca is None or s.state not in ("running",):
            raise IntegrationBusy("no running integrated session with the dual_pca9685 output")
        if controller is not None and controller not in (0, 1):
            raise ValueError("controller must be 0 (A) or 1 (B)")
        with s.lock:
            hw, t = s.pca.hw, s.motors.t_us
            if action == "present":
                hw.set_present(controller, bool(value))
            elif action == "output_enable":
                hw.set_oe(bool(value), controller, t)
                s.pca.refresh_outputs(t)
            elif action == "fail_next":
                if not 1 <= count <= 100:
                    raise ValueError("count must be 1..100")
                hw.bus.fail_transactions |= set(range(hw.bus.seq + 1, hw.bus.seq + 1 + count))
            elif action == "recover":
                end = hw.recover(t)
                s.pca.init_done_us = end
                s.pca.refresh_outputs(t)  # the reset turned every channel off until it is written again
                s.pca.after_command(s.motors, t)
            else:
                raise ValueError(f"unknown action {action!r}")
            return s.pca.snapshot(s.cfg.motor.omega_max_rpm)

    def _check_health(self, s: IntegratedSession) -> None:
        cs = s.comms
        vs = self.engine.session
        problems = []
        if cs is not None and cs.state not in ("running",):
            problems.append(f"comms session {cs.state}: {cs.error}")
        elif cs is not None and not cs.continuous:  # the comms worker ended: nothing is transmitted any more
            with cs.lock:
                werr = [w.error for w in cs.workers if w.error] + [x["error"] for x in cs.worker_log if x.get("error")]
            problems.append(f"comms transmission stopped: {werr[-1] if werr else 'continuous worker exited'}")
        if vs is not None and vs.id in s.vision_sessions and vs.state == "error":
            problems.append(f"vision session error: {vs.error}")
        with s.lock:
            if problems and s.state == "running":
                s.state, s.error = "error", "; ".join(problems)

    # ------------------------------------------------------------------ snapshot / publication
    def snapshot(self, history: int = 20) -> dict:
        s = self._session or self._last
        base = {"type": "integrated", "epoch_wall_time": self.epoch_wall, "requested_config": self._requested.model_dump(),
                "options": {"strategies": sorted(CLASSIFIERS), "experimental_mappings": sorted(EXPERIMENTAL_MAPPINGS),
                            "legacy_mappings": sorted(LEGACY_MAPPINGS), "defaults": DEFAULT_MAPPINGS,
                            "live_fields": sorted(LIVE_FIELDS), "example_label": EXAMPLE_LABEL},
                "native": self.comms.native_status()}
        if s is None:
            return {**base, "session": None, "state": "error" if self._last_error else "idle", "error": self._last_error,
                    "current": False}
        current = s is self._session
        cs = s.comms
        comms_part = self._comms_view(s, cs, history) if cs is not None else None
        vs = self.engine.session
        with s.lock:
            latest = copy.deepcopy(s.latest)
            mot = None
            if s.motors is not None:
                chans = []
                for c in s.motors.channels:
                    smp = c.sample()
                    chans.append({"off": c.off, "duty": c.duty, "pattern": c.pattern.kind,
                                  "on_ms": c.pattern.on_ms, "off_ms": c.pattern.off_ms, "active": c.active(c.t_us),
                                  "expired": (not c.off) and not c.active(c.t_us), "gate_on": smp["gate_on"],
                                  "speed_norm": round(c.omega_rpm / s.cfg.motor.omega_max_rpm, 4),
                                  "omega_rpm": round(c.omega_rpm, 1), "command_t_us": c.command_t_us})
                mot = {"t_us": s.motors.t_us, "channels": chans, "params": s.cfg.motor.model_dump(),
                       "output": s.cfg.output,
                       "pca9685": s.pca.snapshot(s.cfg.motor.omega_max_rpm) if s.pca is not None else None,
                       "trace": [[t, v] for t, v in list(s.motor_trace)[-300:]],
                       "note": "Modeled response from illustrative parameters; not measured motor behaviour."}
            win = [t for t in s.classify_wall if time.perf_counter() - t <= 2.0]
            snap = {
                **base, "current": current, "state": s.state if current else "idle", "error": s.error,
                "session": {"id": s.id, "profile": s.profile, "rows": s.rows, "cols": s.cols,
                            "config": s.cfg.model_dump(), "normalization": s.norm.model_dump(),
                            "classifier_id": s.clf.config_id(), "classifier_strategy": s.clf.strategy,
                            "normalization_id": s.norm.config_id(), "mapping_id": s.mapping_id,
                            "mapping_name": s.mapping.name if s.mapping else None,
                            "mapping_label": s.mapping.label if s.mapping else None,
                            "legacy_mapping_id": s.legacy_id, "legacy_mapping_name": s.legacy.name if s.legacy else None,
                            "legacy_mapping_label": s.legacy.label if s.legacy else None,
                            "vision_session_id": s.vision_session_id, "vision_sessions": list(s.vision_sessions),
                            "vision_state": vs.state if vs is not None and vs.id in s.vision_sessions else None,
                            "comms_session_id": s.comms_session_id, "started_wall": s.started_wall},
                "classification": latest,
                "last_actionable_seq": s.last_actionable["result_seq"] if s.last_actionable else None,
                "decisions": list(s.decisions)[-history:][::-1],
                "applications": list(s.applications)[-history:][::-1],
                "skipped_applications": list(s.skipped)[::-1],
                "counts": dict(s.counts),
                "trajectory": {"complete": s.counts["rx_events_lost"] == 0, "lost_events": s.counts["rx_events_lost"],
                               "note": None if s.counts["rx_events_lost"] == 0 else
                               "receiver-event history was lost between polls: the motor trajectory is incomplete "
                               "(missing commands are not applied and nothing is fabricated)"},
                "metrics": {"classification_hz": round((len(win) - 1) / (win[-1] - win[0]), 2) if len(win) > 1 and win[-1] > win[0] else None,
                            "classify_ms_mean": round(sum(s.classify_ms) / len(s.classify_ms), 3) if s.classify_ms else None,
                            "motor_t_us": s.motor_t_us},
                "motors": mot,
                "comms": comms_part,
            }
        return snap

    def _comms_view(self, s: IntegratedSession, cs, history: int) -> dict:
        with cs.lock:
            recs = list(cs.history)[-history:][::-1]
            packets = [{"packet_seq": r["packet_seq"], "wire_frame_id": r["wire_frame_id"], "states": list(r["states"]),
                        "result_seq": (r.get("source_frame") or {}).get("result_seq"),
                        "frame_id": (r.get("source_frame") or {}).get("frame_id"),
                        "vt_enqueue_us": r["vt_enqueue_us"], "vt_delivered_us": r["vt_delivered_us"],
                        "vt_applied_us": r["vt_applied_us"], "stage": r["stage"], "result": r["result"],
                        "reason": r["reason"], "reason_basis": r["reason_basis"], "fault": r["fault"],
                        "wire_bytes": r["wire_bytes"], "decoded_states": r["decoded_states"],
                        "frame_provenance": r["frame_provenance"]} for r in recs]
            out = cs.last_output
            running = cs.state == "running"
            return {"session_id": cs.id, "state": cs.state, "error": cs.error, "vt_us": cs.vt_us,
                    "settled_us": cs.rx_settled_us, "counts": {**cs.counts, "delivered": cs.ledger.packets_delivered,
                                                               "bytes_delivered": cs.ledger.bytes_delivered},
                    "uart": cs.cfg.uart.model_dump(), "send_hz": cs.cfg.send_hz,
                    "valid_nibbles": list(cs.valid_nibbles), "no_command_reason": cs.no_command_reason,
                    "fifo_bytes": cs.uart.fifo_occupancy(cs.vt_us), "in_flight": len(cs.in_flight),
                    "native_failed": cs.host.failed if cs.host is not None else None,
                    "packets": packets,
                    # receiver output is authoritative only for a RUNNING comms session (never a failed receiver's)
                    "output": copy.deepcopy(out) if running and out is not None else None,
                    "output_authority": "current" if running and out is not None else (
                        "unavailable" if out is None else f"not authoritative (comms {cs.state})")}

    def _publish(self) -> None:
        try:
            snap = self.snapshot()
        except Exception:
            log.exception("integration snapshot failed")
            return
        with self._pub_lock:
            self._seq += 1
            self._message = (self._seq, json.dumps({**snap, "seq": self._seq}))

    def latest_message(self) -> tuple[int, str]:
        with self._pub_lock:
            return self._message

    def _publish_loop(self) -> None:
        self._publish()
        while not self._pub_stop.wait(self.PUBLISH_S):
            self._publish()


class _Release:
    def __init__(self, lock):
        self.lock = lock

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.lock.release()
