# M5F Final Implementation and Experimental Acceptance

The approved base is `m5e-live-integration` at `04cdc12e89826ffce6a041bb8998aca4df4d9742`. The Ubuntu base ran 1,017 tests with 979 passes and 38 optional Matplotlib skips. Integrate on `m5f-final-implementation`. The `main` branch stays at `b1153291fad5b7435017e82603e113f53f4c3edf`.

## Scope and evidence

- Verify everything offline using mocks, stubs, fixture builders and temporary directories. No push, merge into `main`, live process, external target, host networking change, privileged installation, formal pilot, paper or new top-level thread. Stop for Johaan's approval.
- Preserve the two predictions, `protocol/m4c/diamond-balanced-v1.json`, `scenarios/`, existing `schemas/` files, `adaptiveflow/m4c.py`, `adaptiveflow/policies.py`, `adaptiveflow/predictor.py`, `docs/m4c-experimental-protocol.md`, `docs/m4c-protocol-amendment-1.md`, `mapleleaf/routing.py`, `mapleleaf/reactive.py` and `mapleleaf/reactive_execution.py` byte for byte. The registered hypotheses and policy parameters are fixed. Original prediction SHA-256 `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8` and Git blob `123d44f16664b779d0d11c09f38f1c142b6758a1`; reserve SHA-256 `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2` and companion status `verified`.
- Keep `mapleleaf/controller.py` and `mapleleaf/mininet_adapter.py` frozen. The M5F trial entry point explicitly refuses live mode. Offline acceptance exercises the AdaptiveFlow engine through the framework and the existing forwarding interface. An approved controller connection, telemetry and capture production, and Ubuntu live verification remain operator work. Preserve the existing import isolation test. Live MapleLeaf modules cannot contain the string `adaptiveflow`, and AdaptiveFlow may depend on MapleLeaf.
- Mark synthetic live-format fixtures visibly in collector output and label their captures `synthetic`. Mock results are `simulated`. Reserve `measured` for unmarked captures with verified `live-mininet` source provenance. The collector reads input run directories without modifying them. `/tmp/mdemo-study-artifacts` and `artifacts/` are read-only.

## File ownership

| Owner | Files |
|---|---|
| A, framework | `adaptiveflow/live_engine.py`, `adaptiveflow/mock_experiment.py`, `scripts/run_m5e_trial.py` or new `scripts/run_m5f_trial.py`, `tests/test_m5f_framework.py`. A may edit `mapleleaf/runner.py` only for framework integration. |
| B, measurement | `mapleleaf/measurement_collection.py`, additive `mapleleaf/measurement_evidence.py`, `mapleleaf/metrics.py` for duplicate handling, `scripts/collect_m5e_capture.py`, new capture schema files, `tests/test_m5e_measurement.py` for fixture-marker changes, `tests/test_m5f_measurement.py`, and the fixture marker under `tests/fixtures/m5e_capture/live-run-001`. |
| C, reproducibility | `docs/m5f-numerical-reproducibility.md`, `tests/test_m5f_reproducibility.py`, and an order-defined helper if needed. After A and B are integrated, C owns the summation sites in `mapleleaf/measurement_collection.py`, `mapleleaf/measurement_evidence.py`, `mapleleaf/metrics.py`, and `mapleleaf/runner.py`, plus the numerical wording and preconditions in `tests/test_m5e_measurement.py`. |
| Manager | Integration contract, integration and acceptance fixes, `docs/m5e-operator-validation.md`, `docs/m5f-operator-validation.md`, `README.md`, `ROADMAP.md`. |

Each worker starts in an isolated delegated worktree from the current integration HEAD. A and B work in parallel. C starts after A and B are reviewed and integrated, so overlapping files have one active owner. Commits end with the model's `Co-Authored-By` trailer. The manager reviews and tests each diff before integration. A fresh read-only reviewer reviews the exact final SHA.

## Findings and acceptance

| Finding | Owner and files | Acceptance |
|---|---|---|
| 1. Rounded text backlog | B, `measurement_collection.py`, `test_m5f_measurement.py` | Define `tc -s -j qdisc show dev <if>` snapshots with exact integer backlog in the raw layout, including time alignment. Rounded `Kb`/`Mb` text reports an explicit reason if exact JSON is absent and never creates a fabricated exact count. Test congested samples and invalid input. |
| 2. Class statistics overwrite qdisc | B, `measurement_collection.py`, `test_m5f_measurement.py` | Appended `tc -s class show` backlog cannot create or replace a netem sample. Test distinct qdisc and class backlogs. |
| 3. Historical run 006 | B, `test_m5f_measurement.py`; manager, `docs/m5e-operator-validation.md` | A synthetic historical-format directory with a source manifest blocks with the missing capture plan reason. Document the optional real-directory precondition and exact expectation. |
| 4. Synthetic live-format provenance | B, collector, validator, CLI, fixture builder and `capture/FIXTURE` | The deterministic builder emits the marker. Keep both byte-rebuild tests intact and explain the marker in the commit. Ready output, capture and any CLI readiness report expose synthetic provenance. |
| 5. Duplicate ping replies | B, `metrics.py`, `measurement_collection.py`, regression tests | `(DUP!)` cannot add a received packet or RTT sample. Inputs without duplicates preserve existing summaries byte for byte. |
| 6. Capture schema | B, additive schema, collector, validator, tests; manager, operator guide | V1 stays frozen. New captures use an additive documented schema that agrees with Python validation about kind and provenance. Tests cover legacy synthetic, synthetic live-format and live-source document shapes and reject invalid combinations. |
| 7. `fsum` wording | C, `test_m5e_measurement.py` | Explain the difference between `math.fsum` and modern compensated builtin `sum`. Preserve the deliberately different arithmetic stub and fixture rebuild assertion. |
| 8. Numerical preconditions | C, `test_m5e_measurement.py` | Identify the two deliberate divergence checks as preconditions or restructure while retaining their coverage. |
| 9. Production summation | C, numerical guide and the four named production sites | Classify exact serialization versus tolerance comparison for collector link means, validator link means, ping and runner summaries. Fix reproducibility where required, preserve ordinary historical summaries and explain arithmetic shared only within or across interpreters accurately. |
| 10. Cross-version plotting | C, numerical guide and regression execution | Run Matplotlib tests on Python 3.14.10 with a user-space environment if available. Record interpreter, Matplotlib version, count and result, or the exact setup failure. |

## Framework and measurement interfaces

- A exercises both AdaptiveFlow arms on both diamond topologies with fake forwarding and deterministic telemetry. Configuration, plan provenance, decision records, summaries and manifests agree on the selected policy where applicable. Cover success, zero-switch, failure and attempted verification of failed results. Compare conventional and reactive mock output bytes to the approved base. Cover live-mode refusal before any output or backend creation.
- A's telemetry input remains `{interface_name: {"tx_bytes": int, "rx_bytes": int}}` with a monotonic timestamp. The collector consumes the established decision record, controller event and link counter interfaces. B documents the additive queue snapshot format and synthetic fixture marker. C preserves B's schema and provenance behavior.
- Manager acceptance covers all eight arm and topology combinations, live-mode refusals, synthetic fixture readiness and historical blocking. It checks the full suite in Python 3.11 and 3.14 with and without optional plotting where available, fixture rebuilds, changed-file lint, Git whitespace, frozen inputs, historical artifact count and mtimes, and the independent review verdict. The operator guide records separately executable Ubuntu commands, observable pass criteria and the implementation boundary.
