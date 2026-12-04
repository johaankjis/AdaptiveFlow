# M5E — Ownership and Integration Contract

Base: `m5d-final-readiness` at `d9df3e0b43020dd01c22ef5abc8749bdb21c1af4`
(908 tests, 38 optional skips). Branch: `m5e-live-integration`.

Written by the manager before any worker edits. Workers build against this
file; disagreements go to the manager, not into the code.

## 1. Fixed for everyone

- **Frozen, byte-identical:** `protocol/m4c/predictions.json`,
  `protocol/m4c/diamond-balanced-v1.json`, `scenarios/`, `schemas/`,
  `adaptiveflow/m4c.py`, `docs/m4c-experimental-protocol.md`,
  `adaptiveflow/policies.py`, `adaptiveflow/predictor.py`,
  `mapleleaf/reactive.py`, `mapleleaf/reactive_execution.py`,
  `mapleleaf/routing.py`, `mapleleaf/controller.py`,
  `mapleleaf/mininet_adapter.py`. Routing algorithms and parameters do not
  change.
- **Isolation:** no live module (`controller.py`, `mininet_adapter.py`,
  `runner.py`, `reactive.py`, `reactive_execution.py`, `routing.py`) may
  contain the string `adaptiveflow` (existing test). AdaptiveFlow code may
  import `mapleleaf`, never the reverse.
- **No live activity:** nothing starts Mininet, OVS, a controller, a host
  process, or touches a network target or physical interface. Tests use
  mocks, stubs and temporary directories only.
- **Evidence labels:** simulated output is labelled `simulated`, synthetic
  fixtures `synthetic`; the label `measured` is permitted only for data
  read from a run whose `execution_mode` is `live-mininet`, and never for a
  model quantity (`reorder_exposed_pct`, queue-model delay, predictions).
- **Historical artifacts** are read-only; nothing writes into an input run
  directory or a non-empty output directory.
- All 908 existing tests keep passing; `pyflakes` and `git diff --check`
  clean.

## 2. Ownership

| Worker | Owns (create or edit) | Must not edit |
|---|---|---|
| A — framework (Claude Code) | `adaptiveflow/live_engine.py` (new), `adaptiveflow/mock_experiment.py`, `mapleleaf/runner.py`, `scripts/run_m5e_trial.py` (new), `tests/test_m5e_framework.py` (new) | everything else |
| B — measurement (OpenCode) | `mapleleaf/measurement_collection.py` (new), `mapleleaf/measurement_evidence.py` (additive only), `scripts/collect_m5e_capture.py` (new), `tests/test_m5e_measurement.py` (new), `tests/fixtures/m5e_capture/` (new) | everything else |
| C — protocol (Antigravity) | `docs/m4c-protocol-amendment-1.md`, `adaptiveflow/amendment_analysis.py`, `adaptiveflow/reserve_companion.py` (new), `protocol/m4c/predictions-reserve-3021-3040.json` (new), `tests/test_m5e_protocol.py` (new) | everything else, including line 407's review comment (manager removes it) |
| Manager | this file, `docs/m5e-operator-validation.md`, `README.md`, `ROADMAP.md`, integration fixes, the review comment | — |

## 3. Interfaces between workers

- **A ↔ B.** A's live engine consumes interface counter snapshots
  `{interface_name: {"tx_bytes": int, "rx_bytes": int}}` plus a
  `RoutePlan` (its `port_bindings`). B's collector reads the same raw
  `link_counters.jsonl` format (`mapleleaf.emulation_contracts.LinkCounterSample`).
  Neither changes that format.
- **A ↔ C.** A's mock runs keep producing the five-document format of M5D;
  C's matched-seed scoring takes per-seed measured values keyed by
  `(topology_id, arm, seed)` and never reads mock output directly.
- **B ↔ C.** None.

## 4. Assignments

### A — AdaptiveFlow framework integration

1. `adaptiveflow/live_engine.py`: `AdaptiveFlowExecutionEngine` binding a
   registered AdaptiveFlow arm (`adaptiveflow-r1`,
   `adaptiveflow-r1-no-forecast`, built by the registered
   `study.ABLATIONS` factories) to a `mapleleaf.reactive_execution.ForwardingInterface`.
   Telemetry adapter: counter snapshots → `adaptiveflow.policies.Observation`
   (ingress = rx on the source-facing switch port, egress = tx on the
   destination-facing switch port, core links as the reactive loop does).
   Missing or regressing counters raise, never read as idle. Route changes
   remove the old route then install the new one. Each interval yields a
   decision record that passes `mapleleaf.decision_log.validate_decision_record`
   and carries the arm's `policy_id`. Ready for the controller to call in
   M6A; the controller is not changed now.
2. One entry point for all four arms, `scripts/run_m5e_trial.py`:
   `--mode offline-mock` runs the M5D mock path; `--mode live` fails with
   exit 2 and an explicit message for the AdaptiveFlow arms (not wired into
   the controller) and points the baselines to `python3 -m mapleleaf.runner`.
   Unknown arms and modes exit 2.
3. Finding 4: `mapleleaf.runner` must reject a supplied route plan whose
   `policy_id` is not the static shortest-path planner for every routing
   policy, before creating the output directory or starting a backend.
4. Finding 3: `verify_mock_run` must cross-check the decision-record count
   against the execution record (also for failed runs) and report any file
   in the run directory that the manifest does not list as `invalid`.
5. Tests: successful, zero-switch and failed executions for all four arms;
   engine with fake forwarding and synthetic counters; live-mode refusal;
   provenance rejection; baseline behaviour unchanged.

### B — measurement collection and validation

1. `mapleleaf/measurement_collection.py`: build a capture document in the
   `mapleleaf.instrumentation-capture-v1` shape from raw capture files of
   one run: shared clock anchor, `ping -D` probe log, iperf3 receiver JSON
   (per-flow received and out-of-order counts, the denominator), `tc -s
   qdisc` text (HTB rate, netem limit, backlog samples), controller rule
   events and the decision log. Define and document the raw file layout a
   live collector must write.
2. `measurement_evidence.py` additions only: accept `capture_kind`
   `"measured"` solely for a source run with `execution_mode`
   `live-mininet`; keep `"synthetic"` for fixtures. Existing behaviour and
   tests unchanged.
3. Missing or inconsistent evidence blocks readiness with a reason; nothing
   is imputed. Historical-format runs (no anchor, no queue samples) must
   come out blocked, not partially measured.
4. `scripts/collect_m5e_capture.py` CLI (read-only inputs, fresh output).
5. Tests: clock alignment, receiver denominators, queue evidence,
   transitions, zero-switch, failed execution, incomplete and inconsistent
   captures, label separation, read-only inputs.

### C — protocol finalisation

1. Approval record in `docs/m4c-protocol-amendment-1.md` (only the approval
   record, status lines and the companion fingerprint change): Johaan
   approved Amendment 1 and the 30-second cooldown on 2026-12-04 and
   selected the separately frozen reserve-seed prediction companion.
2. `adaptiveflow/reserve_companion.py`: generate the companion for seeds
   3021–3040 with the frozen generator
   `adaptiveflow.m4c.pre_registered_predictions(blocks=range(3021, 3041))`,
   wrapped with companion metadata (amendment id, seed range, sha256 of the
   original `predictions.json`). Write it to
   `protocol/m4c/predictions-reserve-3021-3040.json`; a verify function
   regenerates it and compares bytes. `predictions.json` stays
   byte-identical.
3. Finding 1: matched-seed S5 scoring — measured values per
   `(topology, arm, seed)`; predictions taken per seed from
   `predictions.json` (3001–3020) or the companion (3021–3040); any seed
   without a frozen prediction is rejected, never averaged in.
4. Finding 2: compute the pilot sample size with exact rational arithmetic
   (`raw_n = (z_α + z_β)² · s² / Δ²` needs no square root), so integer
   boundaries do not round up.
5. Tests: ties, zeros, replacement blocks, incomplete blocks, companion
   determinism, original predictions unchanged, matched-seed rejection.
