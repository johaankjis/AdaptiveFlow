# M5B live emulation and measurement readiness

The four registered arms are conventional, reactive, AdaptiveFlow r1
and AdaptiveFlow r1 without forecasting. The first two have implemented
Mininet runner and controller paths. The AdaptiveFlow arms are available
through the M5A offline interfaces. This milestone checks their policy
behavior with mocked telemetry and audits what a recording can support.

## Audit an existing recording

Run from the repository root on Ubuntu using the existing environment.
This command reads historical artifacts and prints JSON to stdout. It
requires no privilege, Mininet session, switch, or running controller.
For a recording from the balanced diamond, supply
`--topology protocol/m4c/diamond-balanced-v1.json`.

```sh
output="$(mktemp -d artifacts/m5b-audit.XXXXXX)"
status=0
.venv/bin/python3 -B scripts/audit_m5b.py \
  artifacts/m2b-run-001 artifacts/m2b-run-002 \
  artifacts/m3.2-run-006 artifacts/m3.2-run-007 \
  > "$output/audit.json" || status=$?
printf 'Audit exit status %s. Report %s/audit.json\n' "$status" "$output"
```

A report names the run and its source execution mode. It uses
`verified`, `missing`, `invalid`, `unverified`, and `unavailable`
for individual checks. `verified` means the stated evidence check
passed. A dry-run fixture can pass structural checks and remains a
fixture. The overall gate requires a live source and all checks to
verify. Exit 2 indicates the gate is blocked. Current artifact formats
cannot pass the complete gate because they lack required captures.
Historical artifacts remain valid for their original scope.

For the checks supported by the existing format, the audit verifies
manifest fingerprints, work and run identity, clean teardown, every
phase and flow's receiver data, coverage of both workload phases by
each topology link, and controller and decision records. The counter
check rejects a reset, non-increasing per-interface timestamps, and a gap
greater than twice the declared polling interval. This is an audit check
for missing telemetry. It is independent of the protocol's statistical
exclusion rule. RTT replies are checked, but full phase alignment
requires a shared run-start clock anchor that current artifacts lack.
The audit uses iperf3's explicit `sum_received` block for receiver
goodput, regardless of the report's `sender` flag. Legacy UDP `sum`
blocks can carry receiver loss alongside sender bytes. They can support
loss when receiver fields agree with the summary, while goodput remains
unverified.
Move or copy a complete run directory as a unit. Manifest paths from a
different checkout are resolved against that copy.

## Measurement-readiness matrix

| Quantity | Current evidence | Before a prospective pilot |
| --- | --- | --- |
| Goodput | Receiver iperf3 payload throughput is measurable on the implemented baselines. The audit requires a receiver result for every planned flow and phase and checks the sum against the reported aggregate. | Preserve receiver reports for all four arms and record actual flow windows. Reject sender-only results, missing flows, and aborted reports. |
| Packet loss | Receiver loss percentage per flow is measurable. The existing aggregate is the arithmetic mean of available per-flow percentages. The audit requires every flow and agreement with the summary. | Preserve receiver packet counts and define valid denominators. Keep any pooled packet-loss statistic distinct from the registered aggregate. |
| Mean and p95 RTT | Individual timestamped ICMP replies and stored phase summaries exist on historical runs. A queue-model delay or an RTT proxy is simulated. | Persist a shared run-start anchor and actual probe times, define reply/timeout coverage and phase boundaries, and recompute mean and nearest-rank p95. Retain raw probes. |
| Queue occupancy | The offline model tracks backlog. Cumulative byte and drop counters cannot establish occupancy. | Capture timestamped qdisc backlog in bytes and packets on each relevant egress, with cadence, interface identity and capture gaps. |
| Queue limits | M4C assumes netem's 1000-packet default and the configured HTB rate. | Capture `tc -s qdisc` and `tc -s class` for each relevant egress on both topologies. Preserve captured limits, rates, and actual queue hierarchy. |
| Route changes | Logged decisions are countable for the reactive baseline; a conventional static route has no changes. Replayed decisions for r1 and its ablation are simulated. | Verify both live arms, including healthy zero-switch trials. Associate each accepted decision with observed rule application or an explicit failure. |
| Forwarding-rule modifications | Controller logs record install and remove events. They establish logged sends. | Separate startup, experiment and teardown events. Capture errors, acknowledgments, and data-plane verification, and match them to each route transition. |
| Packet reordering | The current runner does not persist receiver server JSON as a verified per-stream measurement. Modeled backlog exposure remains a separate quantity. | Verify receiver instrumentation on an intentionally reordered test stream, retain raw per-stream sequence or `out_of_order` counts, and record received-packet denominators by phase. |
| Route-transition interruption | The registered zero-outage case and the outage grid are model assumptions. Ordinary ping cadence and controller log spacing cannot measure a short interruption. | Align a dense timestamped sequence trace with rule removal and application. Establish timing resolution and distinguish interruption, delayed delivery, and loss on the abandoned route. |

## Ubuntu operator prerequisites

Use the isolated Ubuntu Mininet host with pinned Python and emulation
tool versions and a clean checkout. Keep each approved run in a fresh
directory with its topology, workload, git commit, versions, raw streams,
and completion status. Before any live work, implement the two
AdaptiveFlow controller paths, validate ingress and egress collection,
use actual poll intervals for counter deltas, and define how to stop or
mark a trial on telemetry failure. Establish a shared clock reference for
probe, counter, rule and packet evidence. Verify namespace and bridge
ownership and teardown on success and failure.

The runner rejects AdaptiveFlow arm IDs today. Bypassing it and setting
the controller policy environment variable directly can silently run
the static path, since controller startup enables the dynamic loop only
for the reactive ID. Make unsupported IDs fail closed and verify policy
identity at runner, controller, and artifact boundaries before enabling
either arm. A dynamic execution engine and a decision schema must carry
the registered arm ID even when zero switches are made.
The current runner populates manifest policy identity from the static
route plan and summary identity from the configured routing policy. The
audit flags a mismatch. Preserve old manifests as recorded and fix the
producer for future runs.

The current reactive counter helper can hide interface resets by taking
the larger endpoint delta or clipping a reset to zero. Discover gaps
and resets in each input interface's cumulative counters before
combining them. Collect directionally correct ingress, egress, and core
rates for each live observation. Use the mocked parity cases on both
diamonds to check telemetry and forwarding integration. Those cases
do not establish successful dataplane rule application.

## Proposed M6A pilot-readiness criteria

1. In separately authorized Ubuntu smoke runs, all four arms establish
   forwarding, execute the intended policy and complete cleanly on both
   topologies. Include a healthy dynamic trial that makes zero switches.
2. Complete dry runs of the evidence pipeline detect missing receiver
   flows, null metrics, counter gaps and resets, incomplete rule logs,
   unsuccessful transitions, and teardown failure before any outcome
   analysis. Preserve inputs and failed-run artifacts.
3. Validate receiver and queue instrumentation against known cases.
   Establish the probe and transition timing resolution. Confirm that
   the required metrics can be traced to raw outputs and that simulated
   proxies remain separate.
4. Approve a numbered protocol clarification for fallback, estimators,
   exclusion and replacement decisions, and prediction scoring. Run the
   analysis on synthetic blocks with ties, zeros, failures and a
   replacement before opening pilot outcomes.
5. Freeze the approved software, configuration, capture formats and
   analysis procedure for the pilot. Verify exact M4C prediction
   agreement and get Johaan's authorization for operator-led execution.

See [proposed protocol clarifications](m5b-protocol-clarifications.md).
