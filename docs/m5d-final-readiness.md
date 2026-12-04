# M5D implementation and operator readiness

M5D prepares the experimental framework for operator validation. The
implementation checks use mocked execution and synthetic evidence. The
[numbered protocol amendment](m4c-protocol-amendment-1.md) is a proposal
for approval before prospective trials. The frozen M4C protocol and
predictions remain the research reference.

The amendment analysis helpers operate on synthetic inputs and do not
activate the proposal. The draft recommends a fixed 30-second cooldown
after verified teardown and a separately frozen prediction companion for
reserve seeds 3021–3040. Both require Johaan's approval. The companion
has not been created.

## Evidence boundaries

- The historical audit reads preserved artifacts. A known reactive
  manifest mismatch remains unverified when the surrounding evidence
  corroborates it. Contradictions and damaged files remain invalid.
- Future runner manifests must identify the configured policy consistently
  with the execution record and summary. The route plan describes the
  topology and starting route.
- The four registered arms can be exercised with offline policy factories.
  Mock execution and its summary are synthetic. Offline verification,
  including when there are zero switches, is a statement about that mock
  execution.
- The synthetic capture validator checks clock alignment, phase metrics,
  queue evidence, packet counts, and transition records. It does not certify
  a live collector or replace missing historical measurements.

## Four-arm offline framework

`adaptiveflow.mock_experiment.run_mock_experiment` uses the registered
factories and the existing simulator without activating a backend. It
accepts the exact policy IDs `conventional-shortest-path`,
`reactive-congestion-v1`, `adaptiveflow-r1`, and
`adaptiveflow-r1-no-forecast`. The configuration, decision log, execution
record, summary, and versioned manifest carry the selected policy ID and
registered arm. Planned demand uses the M4C Ethernet-frame rate basis.
A successful execution can report either `no-switch` or
`route-switch`. Failed execution has an explicit status and lacks a
summary. When writing files, supply a fresh directory. Use
`verify_mock_run` to audit the output identities, completeness, and hashes.

The Mininet runner still accepts only conventional and reactive
selectors. Its future manifests now use the configured policy ID and
retain the static route plan as fingerprinted provenance. A conventional
run with an inconsistent supplied plan is rejected before backend startup.

## M6A operator readiness checklist

- [ ] Confirm the approved commit, pinned tool versions, isolated Ubuntu
  environment, and fresh output directory for each run. Record topology,
  workload, seed, arm, git identity, and environment in every manifest.
- [ ] Wire both AdaptiveFlow arms into the Mininet runner and controller.
  Reject unrecognized selectors and verify policy identity across the runner
  and controller. Exercise all four arms on both diamonds, including a
  healthy zero-switch trial and a failure that cleans up its own bridges,
  namespaces, and processes.
- [ ] Record directionally correct ingress, egress, and core counters with
  actual poll intervals and explicit reset/gap diagnostics. Persist a clock
  anchor shared by receiver, probe, and controller captures.
- [ ] Preserve receiver-side per-flow output and verify packet-count
  semantics with known traffic that includes loss and reordering. Retain
  probe timeouts and phase coverage. Keep simulated backlog exposure separate.
- [ ] Capture HTB/netem configuration and timestamped queue occupancy on
  the planned egresses. Reconcile each accepted decision with rule
  events, application or failure, and aligned packet sequence evidence.
  Distinguish a packet delivery gap from an outage and from old-route
  packet loss. Verify timing resolution and logging overhead.
- [ ] Approve the numbered amendment and the approach to reserve seeds.
  Confirm sizing, exact tests, and replacement handling on synthetic
  blocks. Freeze the analysis and evidence requirements before reviewing
  pilot outcomes. Obtain separate authorization for operator-led runs.

## Offline Ubuntu verification

Use the approved checkout and the existing Python environment. The
commands here use neither Mininet nor a running controller.

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m unittest discover -s tests -v
```

```sh
.venv/bin/python3 -B -m unittest discover -s tests -p 'test_m5d_*.py' -v
```

```sh
.venv/bin/python3 -B -m unittest discover -s tests -p test_adaptiveflow_m4c.py \
  -k test_frozen_predictions_are_reproducible -v
```

For the historical recordings, use the
[read-only Ubuntu staging and audit commands](m5c-instrumentation-readiness.md#ubuntu-historical-validation).
The staging step reads root-owned marker files into fresh copies and
preserves the original files and permissions. The historical readiness
audit is expected to exit 2 where instrumentation or verified
provenance is incomplete. Review each recorded check before interpretation.
