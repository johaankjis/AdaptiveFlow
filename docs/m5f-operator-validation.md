# M5F operator validation

M5F verifies the four registered arms against the offline experimental framework and the capture contract against synthetic inputs. The trial outputs are simulated. The committed live-format capture is synthetic. Both AdaptiveFlow arms receive deterministic simulated interface counters and apply their decisions to a recording forwarding fake. Each run preserves its route plan, engine decision log and forwarding log. The quantization to whole-byte counters can shift a reconstructed rate by up to 16 bit/s at the default 0.5-second interval. The fake checks remove-then-install order. Ubuntu checks of rule application and timing require the live controller connection. The M5F trial entry point refuses live mode before creating output or starting a backend.

## Implementation status

Implemented and verified offline in M5F (simulated or synthetic evidence only):

| Area | State |
|---|---|
| Four registered arms on both diamonds | `scripts/run_m5f_trial.py --mode offline-mock` runs all eight combinations. Both AdaptiveFlow arms run through the execution engine and the forwarding interface. Conventional and reactive mock outputs are byte-identical to the approved base. |
| Policy identity | The arm ID agrees across configuration, route-plan provenance, decision records, summary and manifest for all four arms. |
| Failure handling | Successful, zero-switch and failed executions are tested. A failed execution never verifies. Live mode refuses before creating output or a backend. |
| Queue evidence | Exact `tc -s -j` JSON snapshots (`capture/qdisc_<queue_id>.json`) are the preferred source. Rounded `Kb`/`Mb` text blocks with an explicit reason, and class statistics cannot overwrite the netem backlog. The HTB class rate is read from the class object's top-level `rate`, which iproute2 prints in bytes/s, and converted to bit/s; this follows the iproute2 source and still needs confirming on Ubuntu. |
| Provenance | Synthetic live-format fixtures carry `capture/FIXTURE` and always collect as `synthetic`. `measured` requires an unmarked run with a `live-mininet` source. New captures use the additive schema `schemas/instrumentation-capture-v2.schema.json`; the frozen v1 schema is unchanged. |
| Probe accounting | `(DUP!)` replies add neither a received packet nor an RTT sample. |
| Numerical reproducibility | Float sums that reach serialised output use a fixed left-to-right order (`mapleleaf.numeric.sequential_float_sum`, `adaptiveflow.simulator.plain_sum`). The two queue-model route sums in `adaptiveflow/queueing.py` still use the built-in `sum`; they are exact because every diamond route has two core links, and a topology with three or more core links per route would need the same fix. All 2,880 files of 480 mock runs (seeds 3001–3040, all arms, both topologies, both execution paths) and the fixture capture are byte-identical on Python 3.11.2 and 3.14.10. See [numerical reproducibility](m5f-numerical-reproducibility.md). |

> **Superseded in part by M6A.1:** the controller connection and live capture production in the first two items below are now implemented and verified offline. See [M6A.1 status](m6a1-operator-runbook.md). They are still unverified on Ubuntu.

Not yet verified, because it needs the live system:

- AdaptiveFlow is not connected to the live controller. `mapleleaf/controller.py` and `mapleleaf/mininet_adapter.py` are unchanged, and connecting them needs Johaan's approval.
- No live collector writes the clock anchor, capture plan, queue snapshots or receiver reports yet. The formats are defined and parsed; producing them during a trial is M6A work.
- The real Ubuntu output of `tc -s -j qdisc`, `tc -j -s class` (iproute2 after 6.1) and iperf3 `out_of_order` has not been checked.
- No measured result exists. Every M5F result is simulated or synthetic.

Residual notes from the independent review:

- The frozen v1 capture schema still allows only `synthetic`. The validator keeps accepting v1 `measured` documents with a `live-mininet` source for M5E compatibility. New captures use v2, where schema and validator agree.
- The synthetic fixture's `summary.json` says `execution_mode: live-mininet`, so step 4 passes `--source-execution-mode live-mininet`. The `capture/FIXTURE` marker still makes the capture `synthetic`.
- A blocked unmarked run reports the kind it would have had (`measured`) in `readiness.json`, but writes no capture document.

### Carried-forward findings

| # | Finding | Resolution |
|---|---|---|
| 1 | Rounded text backlog | Exact JSON snapshots preferred; rounded text blocks with a reason and is never converted to an exact count |
| 2 | Class statistics overwrite netem backlog | Section-tracking text parser; the JSON parser reads backlog only from the netem qdisc object |
| 3 | Historical run 006 check | Expected reason corrected to `no capture plan`; a synthetic historical-format regression replaces the dependence on local artifacts |
| 4 | Fixture declares live-mininet | `capture/FIXTURE` marker; captures from marked directories are `synthetic` and expose the marker |
| 5 | Duplicate ping replies | Excluded from samples and received counts; `duplicate_replies` is reported |
| 6 | Schema allows only synthetic | Additive v2 schema agrees with the validator; v1 frozen and still accepted for legacy documents |
| 7 | `math.fsum` described as the 3.12+ `sum` | Wording corrected; tests now patch plain, Neumaier (matches CPython 3.12+) and `fsum` semantics |
| 8 | Fragile precondition checks | Labelled as test-sensitivity preconditions with explanatory messages |
| 9 | Production float `sum()` | Each site classified. Serialised sums use order-defined helpers. Two latent cross-version differences fixed: collector `capture.json` (`rtt_mean_ms`) and mock `summary.json` from `simulator.summarize` (found by the independent review) |
| 10 | Matplotlib on Python 3.12+ | Full suite with Matplotlib passes on Python 3.14.10 with Matplotlib 3.11.2; no test compares image bytes |

## Offline acceptance on Ubuntu

Use the approved M5F checkout and its `.venv`. Run these checks from the repository root. The commands below use temporary output outside `artifacts/` and read the fixtures in place.

1. Run the full regression suite.

   ```sh
   PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg .venv/bin/python3 -m unittest discover -s tests
   ```

   Pass with exit `0` and `OK`. A Python environment without Matplotlib may skip its 38 optional plot tests. Both deterministic fixture rebuild checks must pass.

2. Run each of the four registered arms on each diamond with the same smoke-test seed. The verification must return `verified`, the evidence kind must be `simulated`, and the CLI must report `measured: false` for every run. AdaptiveFlow runs use the `forwarding-engine` execution path. The conventional and reactive runs use the `policy` path.

   ```sh
   .venv/bin/python3 -B - <<'PY'
   import json
   import pathlib
   import subprocess
   import sys
   import tempfile

   arms = ('conventional-shortest-path', 'reactive-congestion-v1',
           'adaptiveflow-r1', 'adaptiveflow-r1-no-forecast')
   topologies = ('scenarios/diamond-v1.json', 'protocol/m4c/diamond-balanced-v1.json')
   with tempfile.TemporaryDirectory(prefix='m5f-mock-') as temporary:
       for topology in topologies:
           for arm in arms:
               out = pathlib.Path(temporary) / pathlib.Path(topology).stem / arm
               out.parent.mkdir(exist_ok=True)
               result = subprocess.run([
                   sys.executable, '-B', 'scripts/run_m5f_trial.py', '--arm', arm,
                   '--seed', '3001', '--topology', topology, '--output-dir', str(out),
                   '--mode', 'offline-mock',
               ], check=True, capture_output=True, text=True)
               report = json.loads(result.stdout)
               assert report['verification']['status'] == 'verified', (topology, arm, report)
               assert report['evidence_kind'] == 'simulated' and report['measured'] is False
               expected_path = 'forwarding-engine' if arm.startswith('adaptiveflow-') else 'policy'
               assert report['execution_path'] == expected_path, report
               print(pathlib.Path(topology).stem, arm, 'verified simulated')
   PY
   ```

3. Check the live guard. The command must exit `2` with a controller-boundary refusal message. It must leave a supplied fresh output directory absent. The framework regression checks the refusal for all four arms.

   ```sh
   .venv/bin/python3 -B scripts/run_m5f_trial.py --arm adaptiveflow-r1 --seed 3001 --mode live --output-dir "$(mktemp -d)/refused"
   ```

4. Read the committed live-format fixture. The command must exit `0`. Readiness must be true, the fixture provenance must be visible, and `capture.json` must have `capture_kind` `synthetic`.

   ```sh
   .venv/bin/python3 -B scripts/collect_m5e_capture.py --run-dir tests/fixtures/m5e_capture/live-run-001 --output "$(mktemp -d)/synthetic-capture" --source-execution-mode live-mininet
   ```

   The measurement regression suite also builds a synthetic historical-format directory. It must block with the `no capture plan` reason. To repeat that check with an original run-006 directory on Ubuntu, use the [historical check](m5e-operator-validation.md#ubuntu-offline-validation) with its input precondition.

5. Verify both registered prediction files. The command must print the original fingerprint and Git blob, the reserve fingerprint, and `verified`.

   ```sh
   .venv/bin/python3 -B - <<'PY'
   import hashlib
   import pathlib
   import subprocess

   from adaptiveflow.reserve_companion import verify_reserve_companion

   original = pathlib.Path('protocol/m4c/predictions.json')
   reserve = pathlib.Path('protocol/m4c/predictions-reserve-3021-3040.json')
   fingerprints = {
       original: '34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8',
       reserve: 'e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2',
   }
   for path, expected in fingerprints.items():
       actual = hashlib.sha256(path.read_bytes()).hexdigest()
       assert actual == expected, (path, actual)
       print(actual, path)
   blob = subprocess.check_output(['git', 'hash-object', str(original)], text=True).strip()
   assert blob == '123d44f16664b779d0d11c09f38f1c142b6758a1', blob
   print(blob, original)
   status = verify_reserve_companion(reserve)['status']
   assert status == 'verified', status
   print(status)
   PY
   ```

## Operator gates for M6A

1. Obtain Johaan's approval for the live connection. Wire both AdaptiveFlow IDs into the runner/controller path and attach the engine to the live forwarding plane. Check that the policy ID agrees at runner configuration, controller decisions, summary, and manifest. Collect actual direction-specific ingress, egress and core counters with monotonic poll times and detectable gaps or resets. Unsupported IDs, failed startup, telemetry errors, or failed route swaps must stop verification. The M5F CLI's live refusal remains the applicable command until the approved connection is implemented.

2. On the isolated approved Ubuntu emulation host, record versions and verify the frozen topology, link capacities and delays. After authorization, use the trial's virtual switch interfaces only. Inspect the HTB class and the netem qdisc, keeping per-sample exact JSON backlog and a monotonic timestamp. For example, on an active run containing `s2-eth2`:

   ```sh
   tc -s -j qdisc show dev s2-eth2
   ```

   ```sh
   tc -j -s class show dev s2-eth2
   ```

   Record each sample in `capture/qdisc_<queue_id>.json` as a `# mono <raw monotonic seconds>` line followed by the verbatim qdisc JSON array and then the class JSON array, as documented in `mapleleaf/measurement_collection.py`. Record the iproute2 version, because class JSON output needs iproute2 later than 6.1.0. In the class JSON, `rate` is a top-level key in bytes/s: 1250000 for a 10 Mbit/s class and 12500000 for 100 Mbit/s. If `rate` appears only under `options`, or its value times 8 does not equal the configured link rate, stop and report it, because the collector would block or mislabel the rate. Pass when the intended netem leaf has integer byte and packet backlog, a 1,000-packet limit and the matching HTB class rate. Check the planned egress queues on each topology, including `s3-eth2` on the balanced topology. Confirm the 10 Mbit/s bottleneck and the topology's 100 or 10 Mbit/s alternate. A missing, inaccessible, or ambiguous virtual interface blocks the check.

3. Persist the shared wall/monotonic anchor once, the capture plan before traffic, and receiver, probe, queue, link and rule evidence through each phase. Verify the pinned iperf3 receiver with known intentionally reordered UDP inside the isolated emulation. Check per-stream `out_of_order` and the received-packet denominator. An incomplete trial capture blocks. A receiver capability limitation can trigger the registered fallback only under the conditions in [Amendment 1](m4c-protocol-amendment-1.md#12-reordering-capability-check-and-registered-three-test-holm-fallback).

4. Run separately authorized smoke trials across all four arms and both topologies, including a healthy zero-switch dynamic case. Confirm expected forwarding paths, route application tied to transition and packet evidence, actual probe coverage, and clean teardown on success and failure. Check the approved 30 seconds of cooldown after verified clean teardown. Preserve failed-run evidence and block on failed execution, missing receiver flows, counter gaps, uncorroborated rule changes, or failed teardown.

5. Run the capture CLI on each actual Ubuntu smoke directory after its provenance is verified. Set `M6A_RUN_DIR` to the completed smoke run directory. Expect exit `0`, readiness true and a `measured` capture for qualifying live source evidence. A blocked case exits `2`, writes the evidence reasons and emits no capture document.

   ```sh
   .venv/bin/python3 -B scripts/collect_m5e_capture.py --run-dir "${M6A_RUN_DIR:?Set M6A_RUN_DIR to the completed smoke run directory}" --output "$(mktemp -d)/capture" --source-execution-mode live-mininet
   ```

6. Audit the original Ubuntu directories and manifests for runs 006 and 007 with the [historical audit procedure](m5c-instrumentation-readiness.md#ubuntu-historical-validation). The expected overall historical gate is blocked by missing instruments. Record manifest and provenance findings and preserve the originals.

7. Record the verified code, topology, instrument versions and acceptance artifacts. Seek Johaan's approval for the next milestone. Formal pilot execution has its own approval gate.
