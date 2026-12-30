# Proposed M4C protocol clarifications

These proposals require approval before pilot outcomes are inspected.
The frozen protocol, registered hypotheses, and prediction files remain
the reference. Record approved decisions as a numbered amendment.

| Topic | Clarification proposed for approval |
| --- | --- |
| Pilot and reordering capability | Distinguish hard-stop topology, queue, startup and telemetry checks from the reordering capability check. Reconcile the hard-stop wording with the existing three-test Holm fallback when per-stream reordering is unavailable. Specify whether the original 0.01 planning level is retained and which hypotheses enter the sample-size maximum. |
| Sample size | Specify the first three eligible blocks and the sample SD convention (`ddof=1`). Record the pilot exclusion and replacement procedure and compute the capped sample size once. Treat the normal approximation and unblinded internal-pilot reuse as limitations rather than a power guarantee. |
| Ties, zeros and intervals | Specify an exact sign-permutation procedure on paired signed ranks, including midranks, whether zeros enter ranking, the all-zero case, and effect interval level, sidedness and calculation. Zero differences contribute no sign information under either Pratt or zero-dropping. Report the number of nonzero pairs and attainable p-values. Validate with tied and zero examples before opening data. |
| Replacement blocks | Define the unit of replacement, seed order, topology order, and treatment of a depleted reserve. Log all exclusions and decide using the capture criteria before examining outcome metrics. |
| Metric definitions | Preserve the registered per-flow arithmetic loss aggregate. Identify any packet-weighted aggregate as separate and resolve its use in scoring before analysis. Define whether flow-mod counts exclude initial rules and table-miss entries. Fix the RTT baseline, percentile conventions, phase windows and receiver reordering denominator. |
| Scoring | Choose the same eligible cells and executed blocks for both models, and specify the fluid model's no-queue RTT baseline if RTT is scored for both. Seeds 3021–3040 are reserved but lack frozen per-block predictions. Decide before observation whether to publish a separate pre-pilot companion or limit the registered score to matched frozen seeds. Keep whole-trial simulated reorder exposure distinct from measured phase-specific reordering. |
| Confounding | Document arm position imbalance and shared order across topologies. Control cooldown, CPU load and emulator versions. Measure controller logging cost and poll drift, and record reverse-path asymmetry and probe loss. Keep the forecast overshoot visible when interpreting the registered forecasting and ablation arms. |
