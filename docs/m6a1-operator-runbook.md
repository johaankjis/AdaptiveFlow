# M6A.1 Emulation Integration: Status and Ubuntu Operator Runbook

M6A.1 connects both registered AdaptiveFlow arms to the emulation framework.
It adds the live instrumentation the approved amendment requires and the
tools to run validation blocks and sessions. All of this work was developed
and verified **offline**. No Mininet, OVS, controller, `tc`, `iperf3` or
`ping` process was started. No measured evidence exists yet, and nothing in
this document reports live validation as complete.

Related documents:
- [contract](m6a1-integration-contract.md)
- [Ubuntu tool compatibility](m6a1-ubuntu-tool-compatibility.md)
- [approved amendment](m4c-protocol-amendment-1.md)
- [M5F runbook](m5f-operator-validation.md)

## 1. Status by evidence level

| Functionality | Implemented | Verified with mocks | Verified with Ubuntu measurements |
|---|---|---|---|
| Both AdaptiveFlow arms in the controller (configured engine path `adaptiveflow.live_binding:build_engine`; `mapleleaf` never names AdaptiveFlow) | yes | yes: the stub OS-Ken app and the offline mock run the real engines through `mapleleaf/policy_loop.py` | no |
| Conventional and reactive behaviour preserved | yes | yes: the reactive decision records through the shared loop are byte-identical to the previous path. Conventional flow rules, controller events, workload, route plan, iperf3 reports and verdicts are unchanged. The synthetic link counters of the offline mock come from a new physically bounded traffic model, so offline link statistics differ from the base (for example, s2-s4 utilisation 1.0 instead of 1.2); they were never measurements | no |
| Policy identity across runner, controller environment, decision log, poll log, summary and manifest | yes | yes: all four arms on both diamonds | no |
| Dynamic-arm verification: healthy zero-switch trials verify; failures never do | yes | yes | no |
| Live poll start after every planned switch connects; warm-up poll on loop entry | yes | yes, with injected switch events and clocks | no |
| Teardown: controller stopped before Mininet | yes | yes, with fakes | no |
| Clock anchor at the shared trial origin `t0` | yes | yes | no |
| Capture plan, M6A.1 layout | yes | yes | no |
| Exact `tc -s -j` qdisc and `tc -j -s class` sampling every poll | yes | yes: synthetic iproute2-layout JSON | no |
| Per-port tx/rx telemetry on all 10 switch ports | yes | yes | no |
| Controller poll log and drift diagnostics | yes | yes | no |
| Receiver (`iperf3` server) JSON as the loss and reordering source, client JSON as a cross-check | yes | yes | no |
| Environment snapshots before and after: kernel, OS, tool versions, governors, load, memory | yes | yes | no |
| Controller CPU record from `/proc/<pid>/stat` | yes | yes, with injected readers | no |
| Route-transition records: all route-carrying installs of one switch form one batch | yes | yes | no |
| First-switch phase, probe coverage, duplicates, reverse-path asymmetry | yes | yes | no |
| Block runner: frozen arm order, 30 s cooldown, exclusion log, hard stop | yes | yes, with an injected clock and sleeper | no |
| Session runner: frozen topology alternation, FIFO reserve replacement | yes | yes, with a fake executor | no |
| Purpose gating: validation seeds only outside 3001–3040; pilot and formal live with a named approver | yes | yes | not applicable |

Still unverified:
- every behaviour that depends on real Mininet, OVS, OS-Ken, `tc`, `iperf3`
  and `ping` output;
- clock agreement between processes;
- real teardown hygiene;
- the reordering capability test (amendment §1.2);
- the audit of the original manifests of runs 006 and 007.

## 2. Measurement readiness matrix

Each evidence class blocks capture readiness when it is missing or
inconsistent. "Offline" means synthetic inputs through the real runner and
collector.

| Evidence class | Raw file | Blocks when | Offline | Ubuntu |
|---|---|---|---|---|
| Shared clock anchor | `capture/clock_anchor.json` | missing; wall and monotonic scales mixed | verified | unverified |
| Capture plan (`layout_version: m6a1`) | `capture/capture_plan.json` | missing or malformed | verified | unverified |
| Queue occupancy and configuration | `capture/qdisc_<queue>.json` | missing; rounded text without JSON; gap over 1.5 × interval; a non-empty `capture/capture_errors.jsonl`; HTB rate or netem limit differing from the plan's `queue_expectations` (amendment §1.1(2)) | verified | unverified (iproute2 JSON layout, class `rate` in bytes/s) |
| Directional port telemetry | `raw/link_counters.jsonl` | a planned interface missing; counter reset or regression; gap over 1.5 × interval | verified | unverified |
| Controller poll log | `raw/controller_polls.jsonl` | an error poll, gap or missing interface inside the trial (teardown polls are notes); policy ID mismatch | verified | unverified |
| Decision log | `raw/decision_log.jsonl` | invalid; foreign policy ID; uncorroborated switch | verified | unverified |
| Receiver goodput, loss and reordering | `raw/iperf3_server_<phase>_<flow>.json` | missing for any planned flow; `out_of_order` greater than received; zero denominator | verified | unverified (iperf3 fields) |
| Client cross-check | `raw/iperf3_<phase>_<flow>.json` | missing; disagreement beyond the documented rule | verified | unverified |
| Probe RTT and coverage | `raw/ping.log` | anchor missing; malformed lines (duplicates are counted, never received) | verified | unverified |
| Rule application | `raw/controller_events.jsonl` | a switch with no remove before install on every switch of the route | verified | unverified |
| Environment and host load | `capture/environment_{before,after}.json` | missing (unreadable fields are recorded as null with a reason) | verified | unverified |
| Controller CPU | `capture/controller_cpu.json` | missing on a live run | verified with injected readers | unverified |

## 3. Ubuntu tool requirements

[m6a1-ubuntu-tool-compatibility.md](m6a1-ubuntu-tool-compatibility.md) has
the full list. These are the items to confirm first:
- iproute2 newer than 6.1.0, so that `tc -j -s class show` emits JSON;
- HTB class `rate` printed at the top level of the class object, in bytes per
  second (1250000 for 10 Mbit/s);
- `iperf3 -s -1 -J` receiver JSON with `packets` and `out_of_order` per
  stream, and complete when the server exits at phase end;
- iputils `ping -D`;
- os-ken 4.x, whose version is read from package metadata (there is no
  `osken-manager` CLI);
- Open vSwitch, Mininet and Python versions as recorded by the environment
  snapshot.

## 4. Ubuntu validation commands

Run every command from the repository root, using the checkout of the
approved M6A.1 commit and its `.venv`. Each block is a separate command.
Commands 1–5 are offline. Commands 6–9 are live, need root, and run only
after Johaan authorises M6A.2. They use non-pilot seeds 9001 and 9002,
because seeds 3001–3040 are refused for validation.

1. Full regression suite:

```sh
PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg .venv/bin/python3 -m unittest discover -s tests
```

2. M6A.1 tests only:

```sh
.venv/bin/python3 -B -m unittest discover -s tests -p 'test_m6a1_*.py'
```

3. Frozen predictions and reserve companion:

```sh
.venv/bin/python3 -B -c "from adaptiveflow.reserve_companion import verify_reserve_companion as v; print(v('protocol/m4c/predictions-reserve-3021-3040.json')['status'])"
```

4. One offline block (four arms, frozen order; cooldowns recorded, not
   slept):

```sh
.venv/bin/python3 -B scripts/run_m6a_block.py --seed 9001 --topology diamond-v1 --mode offline --purpose non-pilot-validation --output-dir "$(mktemp -d)/block"
```

5. The purpose gate. Expect exit 2 and nothing created:

```sh
.venv/bin/python3 -B scripts/run_m6a_block.py --seed 3001 --topology diamond-v1 --mode offline --purpose pilot --output-dir "$(mktemp -d)/refused"; echo "exit=$?"
```

6. Live, after authorisation. Record the tool versions:

```sh
tc -V; iperf3 --version; ovs-vsctl --version; mn --version; .venv/bin/python3 -c "import importlib.metadata as m; print(m.version('os-ken'))"
```

7. Live, after authorisation. One non-pilot trial per arm. Repeat with each
   `--arm`, and with `--topology protocol/m4c/diamond-balanced-v1.json`:

```sh
sudo -E .venv/bin/python3 -B scripts/run_m6a_trial.py --arm adaptiveflow-r1 --seed 9001 --mode live --purpose non-pilot-validation --output-dir "artifacts/m6a2/trial-af-r1-9001"
```

8. Live, after authorisation. Collect the trial as measured evidence:

```sh
.venv/bin/python3 -B scripts/collect_m5e_capture.py --run-dir artifacts/m6a2/trial-af-r1-9001 --output "$(mktemp -d)/capture" --source-execution-mode live-mininet
```

9. Live, after authorisation. One validation session covering both
   topologies in frozen order, with the 30 s cooldown:

```sh
sudo -E .venv/bin/python3 -B scripts/run_m6a_session.py --seeds 9001 9002 --mode live --purpose non-pilot-validation --output-dir artifacts/m6a2/session-1
```

## 5. M6A.2 operator-validation acceptance criteria

M6A.2 passes only if every item holds on the Ubuntu host, using non-pilot
seeds only.

1. **Tools.** Every requirement in section 3 is confirmed and the versions
   are recorded. Real `tc -j` class output gives `rate × 8` equal to the
   configured HTB rate on `s2-eth2`, plus `s3-eth2` on both topologies. The
   netem `limit` is 1000.
2. **Topology and queues** (amendment §1.1(1)–(2)). Both diamonds match the
   frozen JSON definitions. HTB is 10 Mbit/s on the bottleneck, with a
   100 Mbit/s alternate on `diamond-v1` and a 10 Mbit/s alternate on
   `diamond-balanced-v1`.
3. **Startup, identity and teardown** (§1.1(3)), for all four arms on both
   topologies:
   - the trial CLI exits 0 with `execution_verified: true`;
   - the policy ID agrees in every record;
   - teardown is clean, with no leftover bridges, interfaces, processes or
     namespaces;
   - at least one healthy zero-switch dynamic trial verifies.
4. **Telemetry** (§1.1(4)):
   - `collect_m5e_capture.py` with `--source-execution-mode live-mininet`
     exits 0 and gives `capture_kind: measured` for each trial;
   - every evidence class in section 2 is present;
   - there are no in-trial error polls;
   - the first decision falls at most 0.6 s after `t0`. Healthy runs land at
     about 0.4–0.6 s, and the verifier's bound is 1.0 s;
   - the controller, runner and probe clocks agree within 0.1 s.
5. **Reordering capability** (§1.2):
   - the controlled receiver test with known reordered UDP yields per-stream
     `out_of_order` and a received denominator;
   - the result is recorded before any protocol seed is used;
   - a failure selects the registered three-test Holm family. It is not a
     capture failure.
6. **Session discipline.**
   - The validation session runs topologies in frozen order and arms in
     frozen order, with 30 s cooldowns after verified teardown.
   - Its block logs record every exclusion.
   - It writes environment snapshots around every block.
7. **Failure paths observed live.** A deliberately broken configuration (for
   example an engine path that does not exist) is refused before readiness,
   and its trial is never verified.
8. **Historical audit.** The original Ubuntu manifests for runs 006 and 007
   are audited (M5C procedure), without modifying them.
9. **Preservation.** Both prediction files match their fingerprints and the
   reserve companion verifies on the Ubuntu checkout.

## 6. Readiness verdict for the prospective pilot

**Not ready.** The implementation is complete as far as offline evidence can
show. The pilot (seeds 3001–3003) still needs:
- every M6A.2 criterion above to pass with measured evidence;
- the reordering capability decision to be recorded;
- the measured-data analysis entry point listed below;
- Johaan's explicit pilot authorisation, recorded with `--authorized-by`.

Known limitations carried to the pilot gate:
- `adaptiveflow/amendment_analysis.py` labels its outputs
  `synthetic-offline`. A measured-analysis entry point with measured
  provenance is needed before pilot sample sizing (methodology review m1).
- The reverse-path diagnostic compares forward and reverse byte volumes on
  the access links. Amendment §6.4 asks about the ICMP and control return
  path against the forward data path. The return route per candidate is not
  recorded yet, so the asymmetry diagnostic covers volumes only.
- `scripts/verify_controller_startup.py` and the M2B runbook's checks R2 and
  R3 predate M6A.1. Polling now starts only after every planned switch
  connects, and the controller stops before Mininet. A standalone startup
  check therefore shows no loop error (`no-error-observed`), and a live
  trial shows no teardown telemetry error. Read those two checks with the
  note in `docs/ubuntu-m2b-runbook.md`.
