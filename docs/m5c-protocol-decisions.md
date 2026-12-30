# Protocol decisions for Johaan

These recommendations come from the independent M5C methodology
review. Approve them in a numbered amendment before the pilot and
before inspecting prospective outcomes. The M4C protocol, hypotheses,
policies, and frozen predictions are the reference.

| Decision | Recommended default |
| --- | --- |
| Pilot stop versus reordering fallback | Treat failed topology, queue, startup, teardown, and required telemetry checks as hard stops. If a controlled receiver test cannot verify the reordering counter and denominator, use the registered three-test Holm fallback. Confirm that this is a capability failure rather than an incomplete trial capture. |
| Pilot size | Use the first three eligible blocks per topology and sample SD with `ddof=1`. Take the maximum across the active primary hypotheses, retain the frozen planning quantile of 2.326, and compute one common capped sample size of 10–20 once. Record the decision before continuing. The three-block internal pilot and normal approximation do not establish a power guarantee. |
| Signed-rank tests and intervals | Define differences as AdaptiveFlow r1 minus comparator. Drop zero differences for the primary test, use midranks for tied magnitudes, and compute the exact lower-tail conditional sign-permutation p-value. Report nonzero pair count and attainable p-value. All-zero observed differences give p=1 and a Hodges–Lehmann estimate of zero. Compute the estimate from all paired Walsh averages and use two-sided 95% test inversion for the interval, including tied and all-zero inputs. Report any unbounded interval. Apply Holm to the active primary family. |
| Replacement blocks | Replace the full four-arm `(seed, topology)` block and keep any eligible block on the other topology. Take the next unused seed from one ordered 3021–3040 reserve. Finish the current primary seed's topology pair before replacements, run replacements in exclusion order with the frozen arm-order generator, and stop on reserve exhaustion. Log exclusions using capture criteria before examining outcomes and preserve the failed artifacts. |
| Metric definitions | Keep the registered arithmetic mean of per-flow receiver loss. A packet-weighted aggregate is a separately labeled diagnostic. Use half-open RTT phases and nearest-rank p95. Count route-carrying operations after run start and before run end, excluding setup, teardown and table-miss rules. Validate receiver datagram semantics with known traffic before computing reordering against received packets. |
| Prediction scoring | Score both models on the same eligible topology/arm/metric cells and matched executed seeds. Use measured uncongested mean RTT as the baseline for the model's queue-delay proxy and zero queue delay for the fluid case. Report metric subtotals on the common 24-cell grid when complete and identify any unscored cells. Before outcomes exist, approve a separate reserve-seed prediction companion or restrict S5 to executed seeds covered by the existing freeze. Keep measured reordering and modeled exposure out of any shared score. |
| Confounding controls | Keep the frozen arm order. Approve a fixed inter-trial cooldown with clean teardown, host-load and environment records, and order/drift diagnostics. Record actual poll timing, logging cost, reverse-path asymmetry and probe reply coverage. Interpret the forecast overshoot alongside the no-forecast arm and report first-switch phase. Correct the workload-rate prose only through the amendment process. |

Verify the analysis on synthetic blocks with ties, zero differences,
failed captures and reserve replacements before opening pilot data.
Approval of these choices is separate from wiring live AdaptiveFlow,
verifying all four arms on Ubuntu, and demonstrating durable clock,
receiver, queue and rule-application capture.
