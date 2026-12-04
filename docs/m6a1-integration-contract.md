# M6A.1 Emulation Integration and Instrumentation: Contract

The approved base is `m5f-final-implementation` at
`ad9f490a38320d305c5f43cfd84793e660057380` (1115 tests; on Ubuntu 1077 passed
and 38 optional Matplotlib tests skipped). Integration happens on
`m6a1-emulation-integration`. `main` stays at
`b1153291fad5b7435017e82603e113f53f4c3edf`. Manager: Claude Code
`claude-opus-5-5`. Codex takes no part.

The manager wrote this file before any worker edit. Workers build against
it; any disagreement goes to the manager, not into the code.

## 1. Fixed for everyone

- **Offline only.** Nothing starts Mininet, OVS, a controller, `tc`,
  `iperf3`, `ping` or any host process. Nothing touches a network target or
  physical interface. Tests use mocks, stubs, injected command runners and
  temporary directories. Live code paths are written and unit-tested through
  injection; they are not executed.
- **Byte-identical to the base:**
  - `protocol/`, including `predictions.json`
    (sha256 `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8`)
    and `predictions-reserve-3021-3040.json`
    (sha256 `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2`);
  - `scenarios/` and the existing `schemas/` files;
  - `adaptiveflow/m4c.py`, `adaptiveflow/policies.py`,
    `adaptiveflow/predictor.py` and `adaptiveflow/study.py` (the registered
    algorithms and parameters);
  - `docs/m4c-*.md`, `mapleleaf/routing.py`, `mapleleaf/reactive.py`,
    `mapleleaf/reactive_execution.py` and `mapleleaf/workload.py`;
  - all committed fixtures under `tests/fixtures/`.
- **Isolation.** No `mapleleaf/` module contains the string `adaptiveflow` in
  any letter case; the existing test checks runner, controller,
  mininet_adapter and reactive_execution, and new mapleleaf modules are added
  to it. AdaptiveFlow code may import `mapleleaf`, never the reverse. The
  controller reaches AdaptiveFlow only through a module path passed in
  configuration (section 3.1).
- **Evidence labels.**
  - Offline runner output has execution mode `offline-dry-run` and its
    capture is `synthetic`.
  - `measured` is reserved for unmarked captures from a `live-mininet` run.
  - Model quantities are never measurements.
  - Nothing in M6A.1 is described as live-validated.
- **Historical artifacts** under `/tmp/mdemo-study-artifacts` and
  `artifacts/` are read-only. No input run directory is ever written to.
- **Regressions.** All 1115 base tests keep passing on Python 3.11 and 3.14.
  `pyflakes` and `git diff --check` are clean. Float sums that reach
  serialised output use an order-defined sum (`mapleleaf.numeric` or
  `adaptiveflow.simulator.plain_sum`).

## 2. Manager decisions

1. **Controller change authorised by the M6A.1 brief.** The brief asks for
   the AdaptiveFlow integration to be completed in the emulation framework,
   so `mapleleaf/controller.py`, `mapleleaf/mininet_adapter.py` and
   `mapleleaf/runner.py` may change. For conventional and reactive trials:
   - the flow rules, decision records and routing behaviour stay identical;
   - existing tests keep passing without edits, except where decision 2
     intentionally changes an expectation.
2. **Healthy zero-switch dynamic trials verify** (amendment §1.1(3),
   §5.1(3)). Each dynamic arm (reactive and both AdaptiveFlow arms) is
   verified when all of these hold:
   - its decision log is present and valid;
   - it names the configured policy on every record;
   - it covers the trial (at least one record per poll interval from the
     first post-warm-up poll to the trial end, tolerance one interval);
   - its `switch-route` count is corroborated by mid-trial route-carrying
     flow-mods: zero switches requires zero mid-trial changes, and each
     switch requires at least one remove and one install inside
     `(0, trial_duration_s)`.

   Under the old rule, a reactive trial with no route change was unverified.
   That was a defect against the amendment; tests that pinned it are updated
   and say so.
3. **One code path for the live controller and the offline mock.** The
   per-poll policy step lives in a new `mapleleaf/policy_loop.py`, which the
   controller and the offline mock backend both call. The offline runner
   path therefore runs the real registered engines.
4. **Separating validation from formal experiments.** The block runner
   (section 3.4) needs a declared purpose:
   - `non-pilot-validation` accepts only seeds outside `3001`–`3040`;
   - `pilot` and `formal` accept only protocol seeds, and refuse to run
     unless `--authorized-by` names the approver and the mode is live.

   M6A.1 executes neither `pilot` nor `formal`.
5. **Receiver-side evidence.** The runner keeps the `iperf3` server's JSON
   (the receiver) in addition to the client's. The collector takes received
   packets and `out_of_order` from the receiver report and uses the client
   report only as a cross-check. Which fields a given `iperf3` emits is a
   documented Ubuntu compatibility requirement, not an assumption.

## 3. Interfaces

### 3.1 Controller and external policy engine (A, phase 2a)

- New environment variables in `mapleleaf/emulation_contracts.py`:
  - `ENV_POLICY_ENGINE = "MAPLELEAF_POLICY_ENGINE"`, whose value is
    `"package.module:factory"`;
  - `ENV_CONTROLLER_POLLS = "MAPLELEAF_CONTROLLER_POLLS"`.
- `MAPLELEAF_ROUTING_POLICY` carries the policy ID itself. A policy other
  than conventional or reactive requires `MAPLELEAF_POLICY_ENGINE` and
  `MAPLELEAF_DECISION_LOG`; otherwise the controller refuses to start,
  before readiness.
- Factory signature:
  `factory(plan: RoutePlan, policy_id: str, forwarding: ForwardingInterface, *, dt_s: float) -> engine`.
- The returned engine provides:
  - `.policy_id`, which must equal the configured policy ID or the
    controller refuses to start;
  - `.current_route`;
  - `.required_interfaces`;
  - `.observe(snapshot, monotonic_s, timestamp_s=...)`, returning a decision
    record or `None`.
- `adaptiveflow/live_binding.py` provides `build_engine` for both registered
  arms. It wraps `AdaptiveFlowExecutionEngine` and leaves the engine logic
  unchanged.
- Snapshot: `{interface_name: {"tx_bytes": int, "rx_bytes": int}}` for every
  port binding, both access and core, read from
  `/sys/class/net/<if>/statistics/{tx,rx}_bytes`. A missing interface raises
  and is reported as a controller event, never read as idle.
- Poll log, `raw/controller_polls.jsonl`, written for every dynamic arm, one
  line per poll:
  - `{"schema": "mapleleaf.controller-poll-v1", "policy_id", "poll_index",
    "monotonic_s", "timestamp_s", "interval_s", "nominal_interval_s",
    "interfaces_read", "status"}`;
  - `interval_s` is `null` on the first poll;
  - `status` is one of `"warm-up"`, `"decided"` or `"error"`.

  Reactive trials also get this file. Their decision records are unchanged.

### 3.2 Root-namespace commands (A, phase 2a)

- Both backends gain
  `run_root_command(argv: Sequence[str], *, timeout_s: float) -> HostCommandResult`.
- The live backend runs the command in the host's root namespace, where
  the switch interfaces live, and allows only `tc` and `ip`.
- The offline mock returns deterministic synthetic output for
  `tc -s -j qdisc show dev <if>` and `tc -j -s class show dev <if>`, in the
  iproute2 layout fixed in M5F:
  - qdisc stats flat, with `backlog` (bytes) and `qlen`;
  - netem `options.limit`;
  - HTB class `rate` at the top level, in bytes per second.

### 3.3 Capture writer (B, phase 3)

New module `mapleleaf/capture_writer.py`. It is pure and injectable: no
clock reads and no subprocesses, only the injected callables. It provides:

- `planned_queue_interfaces(plan) -> dict[str, str]`: queue ID such as
  `"s2-s4-egress"` mapped to the egress interface of each core link entering
  the destination switch (on the diamonds, `s2-eth2` and `s3-eth2`).
  Derived from `plan.port_bindings`, never hard-coded.
- `write_clock_anchor(run_dir, *, wall_time_s, monotonic_s)` writes
  `capture/clock_anchor.json` (`mapleleaf.clock-anchor-v1`).
- `write_capture_plan(run_dir, *, queue_ids, qdisc_sample_interval_s)` writes
  `capture/capture_plan.json` in the exact shape the M5E collector parses.
- `QdiscSampler(run_dir, queue_interfaces, *, run_root_command, monotonic_clock)`:
  - `.sample()` runs both `tc` commands per queue through the injected
    runner;
  - it checks that each output parses as a JSON array;
  - it appends one block (`# mono <t>`, the qdisc JSON, then the class JSON)
    to `capture/qdisc_<queue_id>.json`, the M5F format;
  - a non-zero exit or unparsable output raises `CaptureError` and is never
    written as a sample.
- `write_environment_snapshot(run_dir, stage, *, run_root_command, read_text)`
  writes `capture/environment_<stage>.json` (stage `before` or `after`). It
  records:
  - kernel, OS release, Python, and the `mn`, `ovs-vsctl`, `osken-manager`,
    `iperf3` and `tc`/iproute2 versions;
  - the CPU governor per CPU;
  - `/proc/loadavg` and `/proc/meminfo`.

  Fields that cannot be read are recorded as `null` with a reason, never
  dropped.
- `write_fixture_marker(run_dir, description)` writes the M5F
  `capture/FIXTURE` marker. Offline runs use it so that their capture can
  only be `synthetic`.

The collector and validator changes are B's, in
`mapleleaf/measurement_collection.py` and additive changes to
`mapleleaf/measurement_evidence.py`:

- **Access-port telemetry** from `raw/link_counters.jsonl`:
  - require `rx_bytes` and `tx_bytes` for every planned interface on every
    poll;
  - report actual poll intervals and gaps (an interval above 1.5 times
    nominal blocks readiness);
  - a counter reset or regression blocks readiness.
- **Controller poll log**, `raw/controller_polls.jsonl` (3.1):
  - check coverage and the interval and drift diagnostics against nominal
    0.5 s;
  - an error poll blocks readiness.
- **Receiver JSON** `raw/iperf3_server_<phase>_<flow>.json`:
  - the source of received packets and `out_of_order`;
  - the client `raw/iperf3_<phase>_<flow>.json` is a cross-check;
  - a missing receiver report for a planned flow blocks readiness.
- **Environment snapshots:** both stages are required for a live capture.
- **Diagnostics** (amendment §6.4–6.5):
  - first-switch phase;
  - per-phase probe coverage and lost replies;
  - duplicate packet and probe accounting.
- `docs/m6a1-ubuntu-tool-compatibility.md`: required tool versions, the
  exact commands, and the fields each must emit.

### 3.4 Runner capture wiring and block runner (A, phase 2b, after B is integrated)

- `run_experiment` writes the clock anchor once, at the shared trial origin
  `t0`, with wall and monotonic time read together. It then writes the
  capture plan and the `before` environment snapshot before any traffic. It
  samples qdiscs at every poll event and writes the `after` snapshot after
  teardown.
- It saves the receiver JSON. Offline runs write the fixture marker.
- `routing_policy` accepts any policy ID when a `policy_engine` spec is
  given. Conventional and reactive keep their existing calls.
- `adaptiveflow/block_runner.py` and `scripts/run_m6a_block.py`:
  - one `(seed, topology)` block of four arms in the frozen
    `adaptiveflow.m4c.arm_order(seed)`;
  - verified clean teardown, then the 30 s cooldown (injectable sleeper);
  - environment snapshots around the block;
  - a block log of exclusions (`execution_verified == false`, capture
    blocked);
  - stops on a hard-stop failure;
  - the purpose gating in section 2, decision 4.
- `scripts/run_m6a_trial.py` runs one trial of any of the four arms:
  - `--mode offline` uses the mock backend through the real runner;
  - `--mode live` needs root and the Mininet backend and builds the same
    command. It is not executed in M6A.1.

### 3.5 Methodology review (C, phase 4, read-only)

Gemini 4 Neon reviews the integrated head against the approved amendment,
reads it, and runs the tests. It edits no files and reports findings by
severity.

## 4. Ownership

| Owner | Files |
|---|---|
| A, phase 2a | `mapleleaf/policy_loop.py` (new), `mapleleaf/controller.py`, `mapleleaf/mininet_adapter.py`, `mapleleaf/runner.py`, `mapleleaf/emulation_contracts.py` (additive), `adaptiveflow/live_binding.py` (new), `scripts/run_m6a_trial.py` (new), `tests/test_m6a1_framework.py` (new); updates to existing tests only where decision 2 changes an expectation |
| B, phase 3 | `mapleleaf/capture_writer.py` (new), `mapleleaf/measurement_collection.py`, `mapleleaf/measurement_evidence.py` (additive), `scripts/collect_m5e_capture.py`, new schema files under `schemas/`, `tests/test_m6a1_measurement.py` (new), new fixtures under `tests/fixtures/m6a1_capture/`, `docs/m6a1-ubuntu-tool-compatibility.md` (new) |
| A, phase 2b | `mapleleaf/runner.py`, `adaptiveflow/block_runner.py` (new), `scripts/run_m6a_block.py` (new), `tests/test_m6a1_end_to_end.py` (new) |
| C | none (read-only) |
| Manager | this file, `docs/m6a1-operator-runbook.md`, `README.md`, `ROADMAP.md`, integration and review fixes |

Phases 2a and 3 run in parallel in separate worktrees from the commit that
adds this file. Phase 2b starts from the integration head once both are
reviewed and merged. C reviews that head while 2b runs, and again at the end
if needed.

## 5. Acceptance criteria (measurable)

| # | Criterion | Check |
|---|---|---|
| 1 | All four arms run through the real runner on both diamonds offline, through the shared policy loop | 8 offline runs exit 0 with `execution_verified: true` |
| 2 | Policy identity is one value across runner configuration, controller environment, decision records, poll log, summary and manifest | Test per arm |
| 3 | Conventional and reactive behaviour preserved | Base tests pass; reactive decision records for a fixed counter sequence are byte-identical to the base engine's |
| 4 | Healthy zero-switch dynamic trials verify; uncorroborated or missing decisions do not | Tests per dynamic arm |
| 5 | Failed execution never verifies | Engine failure, telemetry error, missing log, foreign policy ID and failed teardown each give `execution_verified: false` and CLI exit 1 |
| 6 | Each missing required measurement blocks readiness with a reason | One test per evidence class in 3.3 |
| 7 | Offline captures are `synthetic`; `measured` only for unmarked live-mininet sources | Tests |
| 8 | Block runner order, cooldown, purpose gating, exclusion log and hard stop | Tests with an injected clock and sleeper |
| 9 | Live code paths exist and are exercised through injection | Controller policy step, root commands and the live runner command line, tested with fakes |
| 10 | Regression and reproducibility | Full suite on Python 3.11 and 3.14 with and without Matplotlib; pyflakes; `git diff --check`; fixture rebuilds; frozen predictions, reserve companion and fingerprints; historical artifacts unchanged |
| 11 | Independent review | A fresh Claude Code Opus reviewer approves the exact final SHA |
