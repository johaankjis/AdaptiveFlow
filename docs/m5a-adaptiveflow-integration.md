# M5A AdaptiveFlow offline integration

M5A prepares the two registered AdaptiveFlow arms for offline evaluation.
`adaptiveflow-r1` uses the registered damped-trend forecaster.
`adaptiveflow-r1-no-forecast` uses the registered last-value predictor.
Both retain r1's fresh-loss check, policy parameters, and stability
mechanisms. The conventional and reactive implementations and the frozen
M4C protocol and predictions are unchanged.

## Run a demand replay

From the repository root, use the existing Ubuntu Python environment and
point to the historical trial directories. Replay needs no Mininet,
controller, network privileges, or Matplotlib.

```sh
.venv/bin/python3 scripts/run_m5a.py \
  artifacts/m2b-run-001 artifacts/m2b-run-002 \
  artifacts/m3.2-run-006 artifacts/m3.2-run-007
```

The command evaluates both arms on every input, prints one JSON document
to stdout, and reads the trials without changing them. It exits with code
2 if an input is invalid. The default is the original diamond topology.
Use `--topology` with the matching topology if a recording was made on a
different supported diamond. Each evaluation is marked `offline-replay`
and `simulated`. The historical run ID, policy, and execution mode appear
within `source`. A live source still produces a simulated evaluation.

The replay uses the source access counters as the offered-demand input.
The queue model supplies feedback for each evaluated policy and supplies
the model's delivery and delay estimates. It uses a 0.5 s step and the
registered zero-outage assumption. Observed counter coverage is reported
per phase alongside the expected duration and `zero_filled_s`. A phase
without coverage is rejected. Missing time in partially covered phases contributes no demand
under the M4C resampling assumption. Examine coverage before interpreting
those replays. The same inputs on the same runtime produce deterministic
results.

## Python interfaces

- `build_policy(policy_id, topology)` creates a fresh registered policy.
- `replay_observations(policy_id, topology, observations)` accepts an
  ordered iterable of `Observation` objects. Supply strictly increasing
  positive elapsed timestamps, rates for all topology links, and explicit
  ingress and egress rates in bits per second. Missing or invalid
  telemetry raises an error. This path replays decisions against supplied
  telemetry, which can come from a mocked observation source. It cannot
  estimate delivery under the proposed routes from those observations.
- `evaluate_artifact(policy_id, topology, run_dir)` runs the queue-based
  demand replay above for one arm and one historical artifact.

## Measurement readiness

| Metric | Historical evidence available when present | M5A replay output and live requirement |
| --- | --- | --- |
| Goodput and packet loss | iperf3 receiver metrics from conventional and reactive trials | Simulated delivered frame bits and loss. Live AdaptiveFlow needs receiver output, phase alignment and complete packet accounting. Frame throughput is distinct from application payload goodput. |
| RTT and queueing delay | Probe RTT from the historical summary and ping log | Simulated queueing delay. Measure live probe RTT separately and verify the HTB class rate and netem limit. RTT includes propagation and processing as well as queueing. |
| Route stability | Historical policy decisions and controller events | Simulated route decisions and counts. Live trials need recorded decisions and confirmation of applied rules. A verified zero-switch trial is valid. |
| Packet reordering | No verified receiver-side reordering metric in the existing integration | `reorder_exposed_pct` is modeled old-route backlog exposure. Capture server-side iperf3 JSON and verify its per-stream reordering counts and denominator before using a measured reordering metric. |
| Control-plane overhead | Historical OpenFlow install and remove events | Simulated rule changes. Live trials need timestamped events, application timing, and separate accounting for startup, trial updates and teardown. |

## Prerequisites for live validation

The live controller still needs access-port and core telemetry with actual
poll intervals, handling for counter resets and missing samples, and a
validated rule-application path for both AdaptiveFlow arms. Check startup,
teardown and healthy zero-switch execution. Measure route-swap outage and
old-route delivery under buffering, and check whether event logging
changes swap timing.

Before the pilot, resolve the frozen protocol's reordering fallback,
pilot exclusions, signed-rank treatment of ties and zeros, and scoring
with replacement seeds through the M4C protocol approval process. Define
the matching phase and denominator for scoring queue-delay and reordering
proxies. Preserve the forecasting overshoot and interpret it together
with the no-forecast arm. See the
[M4C recorded validation handoff](m4c-recorded-validation.md).
