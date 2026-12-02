# M4C recorded validation handoff

Run the commands from the MapleLeaf repository root on the Ubuntu experiment
machine. Use the approved integration checkout and the existing Python
environment. Figure generation uses the packages in
`requirements-visualization.txt`. Replay is offline and needs no switch,
controller, Mininet, or root privileges.

```sh
.venv/bin/python3 scripts/run_m4c.py \
  --calibration artifacts/m2b-run-001 \
  --calibration artifacts/m2b-run-002 \
  --evaluation artifacts/m3.2-run-006 \
  --evaluation artifacts/m3.2-run-007 \
  --output-dir artifacts/m4c-001 --jobs 4
```

Check that the command exits successfully and reports four trials,
`predictions_match_frozen: true`, and `prediction_agreement: "exact"`.
Inspect `recorded_validation.md` and
`recorded_validation.json` for each trial's congested-phase loss, route
changes and RTT. The same reports show ingress counter coverage, recorded
execution verification and mid-trial telemetry errors. Missing RTT or loss
is shown as `n/a`. Resolve any missing or suspect evidence before drawing a
conclusion. If `artifacts/m4c-001` already contains a run, retain it and use
a new path.

The JSON includes the recording commit when present and hashes of the
source files used by the comparison.

## Cross-version prediction verification

CPython 3.12 changed the floating-point accumulation used by `sum()`.
The Ubuntu replay on Python 3.14.4 exposed 23 roundoff differences in the
registered predictions. Prediction generation now explicitly accumulates
rate and backlog totals and block means left to right, preserving the
original Python 3.11 results. The frozen JSON is kept byte-for-byte.
The change applies to prediction generation. Other replay and confirmation
outputs can still show roundoff when compared across Python versions.

The CLI and `report.md` distinguish `exact`, `roundoff-equivalent`, and
`substantive-mismatch`. Only exact equality after parsing and sorting JSON
keys passes the gate. Roundoff equivalence requires matching structure,
types and discrete values, and a relative or absolute tolerance of
`1e-12` at differing float leaves. Both non-exact outcomes exit with code
1. Figure generation happens after the comparison and Matplotlib is not
required for it.

If `artifacts/m4c-001` already holds the Ubuntu validation, retain it.
Replay with a fresh path such as `artifacts/m4c-001-reproducibility` and
repeat on the same interpreter into
`artifacts/m4c-001-reproducibility-repeat`.

To check repeatability, run the same command with
`--output-dir artifacts/m4c-001-repeat`. Compare the numerical artifacts and
text report. Figure files may contain renderer metadata.

```sh
for name in validation.json confirmation.json recorded_validation.json recorded_validation.md; do
  cmp "artifacts/m4c-001/$name" "artifacts/m4c-001-repeat/$name" || exit 1
done
```

The runner requires `live-mininet` artifact metadata by default.
`--allow-offline-fixtures` accepts explicitly marked dry-run inputs for
pipeline testing. The decimal values in those fixtures are synthetic. The
M4B aggregate values in `validation.json` come from operator reports and
remain separate from per-trial results.

The RTT replay adds a modeled queue-delay percentile to the recorded
uncongested mean RTT. This is a proxy, sensitive to sampling cadence,
probe handling and fixed path delay. The route-change counts are logged
policy decisions. They cannot establish the switch rule outage. Ingress
counters approximate offered load and include non-workload traffic.
Uncovered parts of the replay are zero-filled and their phase coverage
is reported. The frozen predictions and protocol remain the reference
for the later experiment.

The frozen queue model delivers traffic still buffered on the old route
after a switch. Live rule removal can prevent that traffic from being
delivered. The separate `queue-drop-stranded` replay discards old-route
managed backlog and is a sensitivity case. Confirm the data-plane behavior
before treating either assumption as a measured property. The zero-outage
scenario was motivated by the operator-reported reactive loss. Agreement
with that same aggregate carries no independent validation weight. The RTT
comparison is follow-up evidence, subject to the quality of the probe
samples and the queue-delay proxy.

## Readiness for the prospective experiment

The Ubuntu replay checks existing recordings. The prospective protocol
still needs evidence that the actual HTB class rate and netem limit match
the model, and that the controller and traffic tooling expose all required
metrics. The qdisc and HTB class are inspected separately with
`tc -s qdisc show dev s2-eth2` and `tc -s class show dev s2-eth2`.
Old-route packet delivery needs a separate observation during a swap.

The frozen protocol uses a three-block pilot and a normal approximation to
choose sample size for a discrete signed-rank test. It should not be
interpreted as a demonstrated 80% power guarantee. Before trial outcomes
are inspected, resolve any ambiguity over the signed-rank zero and tie
rules or the reordering fallback through the protocol's amendment process.

The review identified the following prospective blockers and design
decisions. They do not change the existing recording replay or re-register
the predictions.

| Area | Decision or evidence required before prospective trials |
| --- | --- |
| Live instrumentation | Implement both AdaptiveFlow arms and verify healthy zero-switch trials. Preserve server-side iperf3 JSON and establish whether it supplies per-stream reordering. Check actual poll intervals and rule-update timing, including synchronous event logging. |
| Pilot and tests | Reconcile the pilot's hard-stop wording with the three-test Holm fallback if reordering is unavailable. Record how pilot exclusions, sample standard deviation, exact tie/zero tests and effect-size intervals will be handled. |
| Prediction scoring | Specify the scoring set for executed and replacement seeds and common model denominators. Frozen queue delay and reorder exposure use whole-trial simulation samples, while the corresponding live outcomes are congested-phase metrics. Keep the two quantities separate until a prospective scoring rule is approved. |
| Confounders | Interpret the full and no-forecast arms jointly. The forecast overshoot puts the full r1 arm on the faster alternate before congestion in the registered original-diamond runs. Address shared arm order between topologies, position imbalance and trial carryover in the analysis plan. |

The workload generator yields congested-phase payload rates of
12.75–14.90 Mbit/s for seeds 3001–3020 and 12.75–15.05 Mbit/s including
reserve seeds. The frozen prose range is narrower. The generator and
registered predictions already use the actual rates. Correct the prose
through the protocol approval process.
