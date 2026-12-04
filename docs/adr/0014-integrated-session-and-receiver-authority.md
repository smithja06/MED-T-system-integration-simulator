# ADR-0014: Integrated session ownership and receiver-authorized tactile output

**Status:** Accepted for implementation (Phase 4B). Decisions confirmed by the project lead (`phase-04b-handoff.md` §9); independent review pending.

**Context.** Phase 4B connects the accepted vision engine, the Phase 4A tactile components and the Phase 3 comms runtime into one pipeline. Three questions had to be settled:
- who owns the vision and comms engines while the pipeline runs;
- what evidence may drive the modeled motors;
- how the experimental receiver validates wire states that the example mappings use but the legacy firmware does not (the nine-state example uses 1–8 and 15).

**Decision.**

1. **One integrated session coordinates the existing engines.** `IntegrationCoordinator` starts and stops one vision session and one comms session through their accepted lifecycles (ADR-0011, ADR-0013, Phase 3.10/3.11 transactions). It adds no parallel engine and no weaker lifecycle. While it owns resources, including after a failed start or an incomplete stop, standalone state-changing routes are refused with `409 integrated_session_active`.
2. **Only receiver-applied commands drive motors.** The comms runtime records a bounded log of receiver-applied events (accepted, applied, decoded states, receiver virtual time, provenance). The coordinator applies them to `ErmArray` in log order at `ceil(vt_applied_us)`, under the mapping pinned for the session. Classifier intent, mixed-provenance frames, host-inferred outcomes, unresolved, incomplete, dropped and rejected packets never drive motors. A missing command is never an implied off.
3. **Motor time is comms virtual time.** The motor timeline advances to the comms session's settled virtual horizon, so expiry and pulse behaviour are visible without new commands.
4. **The experimental receiver's nibble set is pinned per session to the mapping's wire states.** The V1 frame format, CRC, COBS and the legacy/native receiver are unchanged. The set is fixed at comms session start and recorded in the snapshot.
5. **Latest-valid, send-once freshness.** Only the newest classification result is a candidate; each is sent at most once; ticks without a new actionable result send nothing.
6. **Configuration that changes the meaning of packets is pinned per session** (profile, classifier, mappings, unavailable policy, transport, motor). Normalization is live and recorded per result.

**Consequences.**
- The standalone Live and Communications workspaces keep working unchanged when no integrated session exists.
- Applying a received packet under a different mapping is impossible by construction; a mismatch is reported as a skipped application.
- The receiver-applied log is bounded (4 096 entries). Loss between polls is counted, never hidden.
- Changing the nibble set for the experimental receiver is a simulator policy, not a protocol change. It is accepted only because the mapping is pinned per session and the behaviour is labelled experimental in the UI. Production firmware semantics are represented only by the legacy profile.
- The default unavailable-patch policy is no new command for the entire batch.
- Classifiers, mappings and motor parameters remain configurable examples until the team supplies its actual algorithms and hardware parameters.
- Exclusion stays at the API (TD-16) unless a supported integrated workflow is found to bypass ownership.

**Amendment (Phase 4B.1).** The independent review found two ways around ownership in the first implementation. Both are closed without moving enforcement into the engines:
- **Overlapping API requests.** The route checked ownership and then awaited the mutation on a worker thread; integrated Start could acquire the engines in between. The check and the mutation now form one critical section under the coordinator's operation gate, which the integrated lifecycle also holds (`integrated-runtime.md` §3).
- **Failed Start.** A provisional comms session retained in `start_failed` was not recorded by the integrated session. The coordinator now adopts exactly that session, keeps ownership and retries it through the accepted comms Stop.
- **Final motor admission.** Applications additionally require this session's classification provenance (session, result, classifier and mapping ids).

**Amendment (Phase 5A).** Controlled experiments run on the real integrated session; no separate benchmark engine was added.
- `configure_and_start(..., owner)` applies the experiment's vision and integration settings and starts the session in one operation-gate section.
- The session then records an **experiment owner**. Integrated mutations without that owner are refused (`409 experiment_active`), and the existing standalone exclusion is unchanged.
- The runner stops the session with its owner id and restores the previous configuration through the gated routes.
- Observation (status, live metrics, experiment status) never takes the gate.

**Amendment (Phase 5A.1): experiment ownership through restoration.**
- Ownership is explicit coordinator state, acquired with `acquire_experiment(owner, precheck)` under the operation
  gate when the runner admits a queue and released with `release_experiment(owner)` after the queue's last run has
  stopped AND restored the workstation configuration. `stop(owner)` no longer releases it; `shutdown` does.
- While held, `standalone`, `route_vision_config`, `update_config`, `start`, `restart`, `pause`, `resume`,
  `update_vision` and `stop` refuse every caller but the owner (`409 experiment_active`). The runner restores the
  configuration through these same routes with its owner id, so no edit is accepted between Stop and restore and no
  accepted edit can be overwritten.
- The gate is held only per operation, never for a whole run. Lock order is unchanged (runner lock → gate →
  lifecycle → engine/comms).
