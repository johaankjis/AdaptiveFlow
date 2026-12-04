# MapleLeaf / AdaptiveFlow

MapleLeaf is a research codebase for comparing routing policies in a
software-defined network. It compares three approaches on a small
two-path ("diamond") topology:

- **conventional**: static shortest-path routing, installed once;
- **reactive**: congestion-aware rerouting driven by observed link
  utilisation, with hysteresis and a minimum dwell time;
- **AdaptiveFlow**: a predictive, stability-aware policy. It forecasts
  demand, predicts the utilisation of every candidate route, and moves only
  when the predicted gain is sustained and its stability limits allow it. A
  no-forecast variant is the ablation arm.

The study combines two kinds of work. Live emulation uses Mininet, Open
vSwitch (OpenFlow 1.3) and an OS-Ken controller on an Ubuntu host. Offline
work uses fluid and queue models of the same network. The protocol records
loss, delay, reordering, route changes and flow-mod overhead, and keeps
measured, simulated and synthetic results apart.

## Status by evidence level

| What | Measured (Mininet) | Simulated (models) | Implementation |
|---|---|---|---|
| Conventional | 2 historical trials (`m2b-run-001`, `-002`, seed 42, `diamond-v1`) | yes | live-capable |
| Reactive | 2 historical trials (`m3.2-run-006`, `-007`, seed 42, `diamond-v1`) | yes | live-capable |
| AdaptiveFlow r1 | **none** | yes (M4A–M4C, frozen predictions) | wired into the controller and runner; **verified offline only** |
| AdaptiveFlow r1, no forecast | **none** | yes | as above |
| Registered prospective study ([protocol](docs/m4c-experimental-protocol.md), seeds 3001–3040) | **not run** (neither pilot nor formal) | predictions frozen | runners and purpose gates verified offline |

- The measured runs are two trials per arm. No statistical inference is
  drawn from them, and their raw files are not in this repository (see
  the [evidence index](docs/evidence-index.md)).
- No AdaptiveFlow arm has run on Mininet. Nothing in this repository shows
  that AdaptiveFlow performs better or worse on the emulator than the other
  arms; the simulated results are model output.
- Live validation of the AdaptiveFlow integration (M6A.2) and the
  prospective pilot need Johaan's separate authorisation.

## Repository map

| Path | Contents |
|---|---|
| [`mapleleaf/`](mapleleaf/) | Live framework: topology, workload, routing, reactive policy, OpenFlow 1.3 controller and shared policy loop, Mininet adapter, runner, metrics, manifests, capture writer, measurement collection and audits |
| [`adaptiveflow/`](adaptiveflow/) | AdaptiveFlow predictor and policies, fluid and queue models, simulator, M4A–M4C studies, frozen protocol (`m4c.py`), Amendment 1 statistics, AdaptiveFlow engine and controller binding, block and session runners |
| [`visualization/`](visualization/) | Figure rendering from recorded summaries and run directories |
| [`scripts/`](scripts/) | Command-line entry points (trials, blocks, sessions, studies, figures, audits, Ubuntu setup) |
| [`protocol/m4c/`](protocol/m4c/) | Balanced diamond topology, frozen predictions and the reserve-seed companion |
| [`scenarios/`](scenarios/), [`schemas/`](schemas/) | `diamond-v1` topology; JSON Schemas for workloads, manifests, summaries, decision logs and captures |
| [`tests/`](tests/) | 1346 offline tests and synthetic fixtures |
| [`docs/`](docs/) | Design notes, protocol, amendment, runbooks and milestone reports |
| `paper/` | The paper, written in parallel ([`paper/paper.md`](paper/paper.md)) |

Start with [architecture](docs/architecture.md), then
[reproducibility](docs/reproducibility.md) and the
[evidence index](docs/evidence-index.md). The submission checklist is
[SUBMISSION.md](SUBMISSION.md).

## Quick start (offline)

Python 3.11 or later, standard library only. Nothing to install.

```sh
# Full test suite: 1346 tests, 39 skipped without Matplotlib/jsonschema (about 2.5 min)
PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg python3 -m unittest discover -s tests

# One offline trial of an AdaptiveFlow arm (mock backend, virtual clock; synthetic output)
python3 -B scripts/run_m6a_trial.py --arm adaptiveflow-r1 --seed 9001 \
  --mode offline --purpose non-pilot-validation --output-dir "$(mktemp -d)/trial"

# One offline block: the four arms in the frozen order
python3 -B scripts/run_m6a_block.py --seed 9001 --topology diamond-v1 \
  --mode offline --purpose non-pilot-validation --output-dir "$(mktemp -d)/block"

# Check the frozen predictions (prints: verified)
python3 -B -c "from adaptiveflow.reserve_companion import verify_reserve_companion as v; print(v('protocol/m4c/predictions-reserve-3021-3040.json')['status'])"
```

Offline trial and block output is `offline-dry-run` with synthetic
telemetry. The simulated studies, prediction regeneration and figures are
in [reproducibility](docs/reproducibility.md). Live emulation runs only on
the Ubuntu host: [installation](docs/ubuntu-install.md) and the
[M6A.1 operator runbook](docs/m6a1-operator-runbook.md).

## Protocol and approvals

- [Frozen experimental protocol](docs/m4c-experimental-protocol.md)
  (`mapleleaf-m4c-protocol-v1`): randomised complete blocks, four arms,
  two topologies, exact Wilcoxon signed-rank tests with Holm adjustment,
  pre-registered model predictions.
- [Protocol Amendment 1](docs/m4c-protocol-amendment-1.md), approved by
  Johaan on 2026-12-04: pilot hard stops, the sample-size rule, test and
  interval details, replacement blocks with a frozen reserve-seed
  companion, and a 30 s inter-trial cooldown.
- [M6A.1 operator runbook](docs/m6a1-operator-runbook.md): evidence status,
  Ubuntu commands and the M6A.2 acceptance criteria.
- [M6A.2 submission contract](docs/m6a2-submission-contract.md).

## Milestones

The [roadmap](ROADMAP.md) has the full history.

| Milestone | Result |
|---|---|
| M1 | Environment audit: the development container cannot run Mininet, so live emulation runs on a separate Ubuntu 24.04 host |
| M2A–M2C | Offline baseline (topology, shortest path, seeded workload, manifests); Mininet/OVS/OS-Ken runner and controller; baseline figures. Conventional trials `m2b-run-001/002` recorded on Ubuntu |
| M3 | Reactive policy, decision log and comparison figures. Reactive trials `m3.2-run-006/007` recorded on Ubuntu |
| M4A–M4C | AdaptiveFlow design and offline evaluation; M4B ablation study; M4C queue model, r1 revision and the frozen protocol and predictions. All simulated |
| M5A–M5F | Offline replay, measurement audits, capture contract, Amendment 1, reserve companion, AdaptiveFlow engine, four-arm framework, cross-version numerical reproducibility. Verified offline |
| M6A.1 | AdaptiveFlow arms in the controller and runner; live instrumentation; block and session runners. Verified offline only |
| M6A.2 | Operator validation and submission (in progress) |

## Limitations

- **Measured evidence is small and covers two arms.** Two trials each of
  conventional and reactive routing, one seed, one topology. The
  AdaptiveFlow arms have no measured data.
- **The prospective study has not been run.** Its hypotheses are untested;
  no significance is claimed for any result.
- **Simulated results depend on the models.** The fluid and queue models
  were checked against the recorded aggregates, and that check was not
  blind (M4C section 3). The AdaptiveFlow parameters were chosen while
  looking at offline results. The full r1 arm has a documented
  forecast-overshoot defect on `diamond-v1`, which is registered as is.
- **Scope.** One emulator, one host, a 1000-packet queue at 10 Mbit/s,
  open-loop UDP only, two small topologies.
- **Open live checks.** Every behaviour that depends on real Mininet, OVS,
  OS-Ken, `tc`, `iperf3` and `ping` output, clock agreement between
  processes, real teardown hygiene, the reordering capability test and the
  audit of the original manifests of runs 006 and 007
  ([runbook §1](docs/m6a1-operator-runbook.md#1-status-by-evidence-level)).
