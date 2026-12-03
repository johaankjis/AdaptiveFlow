# M5C integration and instrumentation readiness

M5C separates historical artifact provenance, offline measurement-contract
validation, and the future Ubuntu capture path. The base runner, controller,
registered policies, and frozen M4C protocol and predictions remain the
reference.

## Historical provenance

The runner uses the configured policy for the summary and the static
route plan's policy ID for the manifest. A historical reactive trial can
therefore have a conventional manifest ID despite having reactive
decision records. The audit keeps both the provenance status and the
registered arm visible. Matching identities and file fingerprints can pass
manifest verification. The known producer pattern can be flagged as
unverified when independent recorded fields corroborate the reactive
configuration and the fingerprints hold. A conflicting run identity,
contradictory evidence, or damaged artifacts remains invalid.

The copies of `m3.2-run-006` and `m3.2-run-007` available during M5C
development are dry-run fixtures without the original manifests. The
producer defect explains a plausible pattern. Confirm the status for the
actual Ubuntu artifacts with the read-only audit. Do not edit the
recordings or substitute reconstructed manifests for the originals.

## Experimental interfaces

| Registered arm | Run or evaluation policy ID | Verified interface in M5C |
| --- | --- | --- |
| Conventional | `conventional-shortest-path` | Historical audit and existing mocked runner |
| Reactive | `reactive-congestion-v1` | Historical audit and existing mocked runner |
| AdaptiveFlow r1 | `adaptiveflow-r1` | Offline observation replay and historical-demand simulation |
| AdaptiveFlow r1 without forecasting | `adaptiveflow-r1-no-forecast` | Offline observation replay and historical-demand simulation |

The historical audit reports `policy_id` and `registered_arm` from the
summary as identity fields. The manifest check reports whether the
surviving artifacts corroborate that identity. Mock teardown checks
cover normal completion and injected counter failure. They do not
establish Mininet cleanup on a physical host.

The proposed instrumentation capture format is validated separately from
historical artifacts. It uses the realized workload, planned queue IDs,
and an expected transition ledger as external completeness references.
It accepts synthetic examples only. Passing its schema and semantic
checks does not make a file live measurement evidence or change a
historical audit outcome.

Use `scripts/validate_m5c_capture.py CAPTURE --workload WORKLOAD` for a
synthetic contract fixture. Repeat `--queue-id` for every planned queue
and `--transition-id` for every switch in the mock ledger. Omit
`--transition-id` for a complete, healthy zero-switch fixture.

## Measurement readiness

| Quantity | M5C validation | Required before live measurement |
| --- | --- | --- |
| Goodput and loss | Historical receiver reports checked against all planned flows and the stored aggregate. | Retain receiver-side bytes, packet counts and timings for all arms. Preserve the registered per-flow loss mean and label any packet-weighted result separately. |
| Mean and p95 RTT | Synthetic probes aligned to phase windows using an explicit clock anchor. Historical summary RTT remains unverified for independent phase alignment without that anchor. | Persist the anchor, probe timestamps, and lost-reply information. Validate clocks across processes and preserve sample coverage. |
| Queue occupancy and limits | Synthetic byte and packet samples checked against declared queue configuration and coverage. | Capture timestamped qdisc backlog and HTB/netem evidence on each planned egress. |
| Route changes and rule operations | Mocked arm identity and historical decision logs. Synthetic rule events distinguish initial, trial, and teardown operations. | Verify applied forwarding and barrier/error evidence for each logged transition. Include healthy zero-switch trials. |
| Packet reordering | Synthetic receiver counts use a received-packet denominator. Historical runs lack verified receiver sequence evidence. | Capture and validate receiver tuples per planned phase and flow. Report missing denominators. Keep modeled backlog exposure separate. |
| Route-transition interruption | Synthetic packet delivery gaps can be related to rule application. A delivery gap includes probe cadence and cannot establish a true outage by itself. | Install aligned packet and control-plane capture, calibrate timing resolution, and observe the fate of old-route packets. |

The synthetic rule stage boundary is the run-start clock anchor. An
operation after the anchor and before the first workload phase is
mid-trial. Route-carrying counts are reported separately by stage, and
controller log events alone do not prove forwarding changed. The
synthetic capture uses reply-only RTT statistics, so it cannot infer
probe loss or rule-application success from missing events.

## Before operator-led validation

1. Implement runner and controller paths for the AdaptiveFlow arms. Reject
   unknown IDs at startup. Ensure future manifests carry the configured
   identity. Keep baseline semantics and old artifacts intact.
2. Collect directionally correct ingress, egress and core counters with
   actual poll intervals, reset diagnostics and a shared time origin.
   Persist receiver JSON, qdisc configuration and backlog, and aligned
   transition evidence. Bind those captures to run provenance.
3. In separately authorized Ubuntu checks, verify all four arms on both
   topologies with known traffic, clean teardown and preserved artifacts.
   Exercise controlled failure and healthy zero-switch cases.
4. Approve the [proposed protocol decisions](m5c-protocol-decisions.md) and verify the analysis on synthetic
   data before opening prospective outcomes. Use the frozen M4C files to
   check exact prediction agreement.

## Ubuntu historical validation

Run the full offline suite from the repository root in the approved
checkout.

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -m unittest discover -s tests -v
```

In the same Bash session, stage the original runs in a fresh directory.
Only the archive reader uses elevated access, so root-owned ready-marker
files remain readable without changing the originals.

```bash
set -euo pipefail
runs=(artifacts/m2b-run-001 artifacts/m2b-run-002
      artifacts/m3.2-run-006 artifacts/m3.2-run-007)
out="$(mktemp -d artifacts/m5c-validation.XXXXXX)"
mkdir "$out/staged" "$out/first" "$out/repeat"
sudo tar --atime-preserve=system -cf - -- "${runs[@]}" |
  tar --no-same-owner --no-same-permissions -xf - -C "$out/staged"
chmod -R u+rX "$out/staged"
staged=()
for run in "${runs[@]}"; do staged+=("$out/staged/$run"); done
```

Audit twice against the same staged inputs. Exit code 2 is expected and
means that overall readiness is blocked. Read the individual checks for
the reason, including historical provenance and unavailable instrumentation.

```bash
for pass in first repeat; do
  status=0
  .venv/bin/python3 -B scripts/audit_m5b.py "${staged[@]}" > "$out/$pass/audit.json" || status=$?
  test "$status" -eq 2 || exit 1
done
cmp "$out/first/audit.json" "$out/repeat/audit.json"
```

Use the [measurement audit guide](m5b-measurement-readiness.md) to
interpret the report. Missing historical instruments remain unavailable.
