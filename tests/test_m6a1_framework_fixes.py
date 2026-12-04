"""M6A.1 worker A fix round: regression tests for the independent-review findings.

One test class per finding (1-10).  Everything is offline: the live
backend runs against injected command runners, a fake sysfs, fake
``/proc`` readers and fake Mininet/controller objects; the live controller
poll greenlet runs against the in-process ``os_ken`` stub; trials run on the
offline mock backend; sessions run against a fake block executor (or the
real block runner with the offline mock).  Nothing is started.
"""

from __future__ import annotations

import builtins
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adaptiveflow import block_runner, session_runner
from adaptiveflow.amendment_analysis import plan_block_replacements
from adaptiveflow.m4c import arm_order
from mapleleaf import capture_writer, decision_log, metrics, runner
from mapleleaf.emulation_contracts import (
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
)
from mapleleaf.measurement_collection import POLL_GAP_FACTOR
from mapleleaf.mininet_adapter import (
    ENVIRONMENT_TEXT_PATHS,
    MininetBackend,
    canonical_link_interfaces,
    check_environment_path,
    owned_interface_names,
    parse_proc_stat_cpu,
)
from mapleleaf.policy_loop import (
    COLLECTOR_POLL_GAP_FACTOR,
    POLL_SCHEMA,
    SWITCH_WAIT_POLL_S,
    in_trial_route_flow_mods,
    read_poll_log,
    run_poll_schedule,
    snapshot_interfaces,
    verify_dynamic_execution,
)

import test_m6a1_end_to_end as e2e
import test_m6a1_framework as framework

REPO = Path(__file__).resolve().parents[1]
TOPOLOGIES = framework.TOPOLOGIES
COMMIT = framework.COMMIT
OLD_ROUTE, NEW_ROUTE = framework.OLD_ROUTE, framework.NEW_ROUTE
trial_script = framework.trial_script
_spec = importlib.util.spec_from_file_location(
    "run_m6a_session", REPO / "scripts" / "run_m6a_session.py")
session_script = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = session_script
_spec.loader.exec_module(session_script)


class _TempDir(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory(prefix="m6a1-fix-")
        self.addCleanup(handle.cleanup)
        self.root = Path(handle.name)


def _plan(topology="diamond-v1"):
    return framework._plan(topology)


# ---------------------------------------------------------------------------
# Finding 1: every port binding is read; the summary keeps one per link
# ---------------------------------------------------------------------------


class _FakeNet:
    def __init__(self, order):
        self.order = order

    def stop(self):
        self.order.append("net.stop")


class _FakeController:
    pid = 4321

    def __init__(self, order):
        self.order = order
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.order.append("controller.terminate")
        self.returncode = -15

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class _LiveBackendCase(_TempDir):
    def setUp(self):
        super().setUp()
        self.sysfs = self.root / "net"
        self.sysfs.mkdir()
        self.plan = _plan()
        self.bridges = set()
        self.order = []

        def run(argv, timeout):
            if argv[:2] == ["ovs-vsctl", "list-br"]:
                return 0, "\n".join(sorted(self.bridges)) + "\n", ""
            if argv[:3] == ["ovs-vsctl", "--if-exists", "del-br"]:
                self.order.append(f"del-br {argv[3]}")
                self.bridges.discard(argv[3])
                return 0, "", ""
            if argv[:3] == ["ip", "link", "delete"]:
                (self.sysfs / argv[3]).rmdir()
                return 0, "", ""
            return 1, "", "unexpected"

        self.backend = MininetBackend(sysfs_net_root=self.sysfs, command_runner=run)

    def started(self):
        b = self.backend
        b._active = True
        b.plan = self.plan
        b.net = _FakeNet(self.order)
        b.controller_process = _FakeController(self.order)
        b._owned_bridges = tuple(sorted(self.plan.switch_dpids))
        b._owned_interfaces = owned_interface_names(self.plan)
        self.bridges.update(b._owned_bridges)
        return b


class PortCounterTest(_LiveBackendCase):
    def _sysfs(self, names):
        for i, name in enumerate(sorted(names)):
            d = self.sysfs / name / "statistics"
            d.mkdir(parents=True)
            for j, counter in enumerate(("tx_bytes", "rx_bytes", "tx_packets",
                                         "rx_packets", "tx_dropped", "rx_dropped")):
                (d / counter).write_text(f"{i * 100 + j}\n")

    def test_the_live_backend_reads_tx_and_rx_of_every_port_binding(self):
        backend = self.started()
        self._sysfs({b.interface_name for b in self.plan.port_bindings})
        samples = backend.read_port_counters(1.5)
        planned = snapshot_interfaces(self.plan)
        self.assertEqual(len(planned), 10)
        self.assertEqual(tuple(s.interface_name for s in samples), planned)
        by_name = {s.interface_name: s for s in samples}
        for b in self.plan.port_bindings:      # both ends of every core link
            self.assertEqual(by_name[b.interface_name].link_id, b.link_id)
        for s in samples:                       # tx_bytes and rx_bytes as written
            self.assertEqual(s.rx_bytes, s.tx_bytes + 1)
        self.assertEqual(len({s.rx_bytes for s in samples}), 10)
        # The historical per-link reader still returns one interface per link.
        self.assertEqual([s.interface_name for s in backend.read_link_counters(1.5)],
                         [b.interface_name for b in canonical_link_interfaces(self.plan)])

    def test_a_missing_interface_raises_and_is_never_idle(self):
        backend = self.started()
        names = sorted(b.interface_name for b in self.plan.port_bindings)
        self._sysfs(names[1:])
        with self.assertRaises(FileNotFoundError):
            backend.read_port_counters(0.0)

    def test_the_runner_records_every_port_but_summarises_one_interface_per_link(self):
        for topology in TOPOLOGIES:
            with self.subTest(topology=topology):
                result, _ = framework.run_trial(self.root, topology, ROUTING_POLICY_CONVENTIONAL,
                                                topology=topology)
                run = self.root / topology
                plan = _plan(topology)
                samples = metrics.parse_link_counters_jsonl(run / "raw" / "link_counters.jsonl")
                per_poll = {}
                for s in samples:
                    per_poll.setdefault(round(s.elapsed_s, 6), []).append(s.interface_name)
                for names in per_poll.values():
                    self.assertEqual(sorted(names), sorted(snapshot_interfaces(plan)))
                canonical = runner._canonical_link_samples(samples, plan)
                self.assertEqual(
                    {s.interface_name for s in canonical},
                    {b.interface_name for b in canonical_link_interfaces(plan)})
                for names in ({(round(s.elapsed_s, 6), s.link_id) for s in canonical},):
                    self.assertEqual(len(names), len(canonical))   # one per link per poll
                phases = [{"phase_id": p["phase_id"], "start_s": p["start_s"],
                           "end_s": p["end_s"]}
                          for p in json.loads((run / "workload.json").read_text())["phases"]]
                expected = metrics.compute_link_utilization(canonical, phases)
                for phase_id, links in expected.items():
                    self.assertEqual(result["summary"]["phases"][phase_id]["links"], links)
                    self.assertEqual(len(links), len(canonical_link_interfaces(plan)))


# ---------------------------------------------------------------------------
# Finding 2: the controller stops before Mininet
# ---------------------------------------------------------------------------


class TeardownOrderTest(_LiveBackendCase):
    def test_the_controller_is_terminated_before_mininet_stops(self):
        self.started()
        report = self.backend.stop()
        self.assertTrue(report.clean, report)
        self.assertEqual(self.order[:2], ["controller.terminate", "net.stop"])
        self.assertTrue(all(step.startswith("del-br") for step in self.order[2:]))

    def test_hygiene_checks_still_report_leftovers_and_failures(self):
        backend = self.started()

        def boom():
            self.order.append("net.stop")
            raise RuntimeError("mininet exploded")

        backend.net.stop = boom
        (self.sysfs / "s1-eth1").mkdir()
        report = self.backend.stop()
        self.assertFalse(report.clean)
        self.assertTrue(any("mininet exploded" in e for e in report.errors))
        self.assertEqual(self.order[:2], ["controller.terminate", "net.stop"])
        self.assertFalse((self.sysfs / "s1-eth1").exists())   # interfaces still removed


# ---------------------------------------------------------------------------
# Finding 3: the warm-up poll runs at loop entry; the first-decision bound
# ---------------------------------------------------------------------------


def _write_logs(run, poll_times, *, decided_from=1, policy="p-1", planned=("s1-eth1",),
                switches=None, mods=None):
    """Synthetic decision and poll logs for polls at the given times."""
    run.mkdir(parents=True, exist_ok=True)
    switches = switches or {}
    records, polls, events = [], [], []
    route = list(OLD_ROUTE)
    previous_time = None
    for k, now in enumerate(poll_times):
        status = "decided" if k >= decided_from else "warm-up"
        if status == "decided":
            action, previous = "keep-route", list(route)
            if k in switches:
                action, previous, route = "switch-route", list(route), list(switches[k])
                if mods is None:
                    steps = [("flow_mod_remove", previous, sw) for sw in previous[1:-1]]
                    steps += [("flow_mod_install", route, sw) for sw in route[1:-1]]
                    events += [{"event_type": kind, "monotonic_s": now + 0.001 * (i + 1),
                                "switch_id": sw, "detail": {"route": r}}
                               for i, (kind, r, sw) in enumerate(steps)]
            records.append({
                "schema": decision_log.SCHEMA_NAME, "policy_id": policy,
                "timestamp_s": now, "monotonic_s": now, "action": action, "route": route,
                "previous_route": previous, "trigger_link_id": "s2-s4",
                "trigger_utilization": 0.9, "high_threshold": 0.8, "low_threshold": 0.5,
                "decision_latency_s": 0.0, "reason": "test"})
        polls.append({"schema": POLL_SCHEMA, "policy_id": policy, "poll_index": k,
                      "monotonic_s": now, "timestamp_s": now,
                      "interval_s": None if previous_time is None else now - previous_time,
                      "nominal_interval_s": 0.5, "interfaces_read": list(planned),
                      "status": status})
        previous_time = now
    events += list(mods or [])
    (run / "decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (run / "polls.jsonl").write_text("".join(json.dumps(p) + "\n" for p in polls))
    return events


def _verify(run, events, t0, duration=10.0, **kwargs):
    return verify_dynamic_execution(
        policy_id=kwargs.pop("policy_id", "p-1"), decision_log_path=run / "decisions.jsonl",
        poll_log_path=run / "polls.jsonl", controller_events=events,
        trial_start_monotonic_s=t0, trial_duration_s=duration, **kwargs)


class PollTimingTest(_TempDir):
    def test_the_schedule_polls_at_entry_then_on_a_drift_free_grid(self):
        clock = {"t": 10.0}
        polls, sleeps = [], []

        def poll():
            polls.append(clock["t"])
            clock["t"] += 0.07          # each poll takes 70 ms

        def sleep(seconds):
            sleeps.append(seconds)
            clock["t"] += seconds

        self.assertEqual(run_poll_schedule(poll, sleep=sleep, monotonic=lambda: clock["t"],
                                           interval_s=0.5, max_polls=5), 5)
        self.assertEqual(polls[0], 10.0)                       # warm-up at loop entry
        self.assertEqual([round(p - 10.0, 9) for p in polls], [0.0, 0.5, 1.0, 1.5, 2.0])
        self.assertEqual(len(sleeps), 4)

    def test_an_overrun_runs_one_late_poll_then_resumes_the_grid(self):
        clock = {"t": 0.0}
        polls = []
        durations = iter([0.0, 1.3, 0.0, 0.0, 0.0])

        def poll():
            polls.append(round(clock["t"], 9))
            clock["t"] += next(durations)

        def sleep(seconds):
            self.assertGreaterEqual(seconds, 0.0)
            clock["t"] += seconds

        run_poll_schedule(poll, sleep=sleep, monotonic=lambda: clock["t"],
                          interval_s=0.5, max_polls=5)
        # poll 1 at 0.5 overran to 1.8: one late poll at 1.8 (slot 1.5), then 2.0, 2.5.
        self.assertEqual(polls, [0.0, 0.5, 1.8, 2.0, 2.5])

    def test_the_live_controller_warms_up_at_loop_entry(self):
        app = framework._StubController(self, "adaptiveflow-r1",
                                        engine=framework.engine_spec_for("adaptiveflow-r1"))
        app.start()                        # every planned switch is connected
        sequence = framework._counter_sequence(app.plan, polls=6)
        clock = {"t": 200.0}
        real_open = builtins.open

        def fake_open(path, *args, **kwargs):
            text = str(path)
            if text.startswith("/sys/class/net/"):
                parts = text.split("/")
                done = len(app.polls.read_text().splitlines()) if app.polls.exists() else 0
                return io.StringIO(str(sequence[done][parts[4]][parts[6]]))
            return real_open(path, *args, **kwargs)

        def sleep(seconds):
            clock["t"] += seconds

        with mock.patch.object(app.mod._hub, "sleep", sleep), \
                mock.patch("builtins.open", fake_open), \
                mock.patch.object(app.mod.time, "monotonic", lambda: clock["t"]):
            loop = app.app._engine_loop
            app.app._run_policy_polls(loop, "policy_loop_error", max_polls=4)
        polls = read_poll_log(app.polls)
        self.assertEqual([p["status"] for p in polls], ["warm-up", "decided", "decided", "decided"])
        self.assertEqual([p["monotonic_s"] - 200.0 for p in polls], [0.0, 0.5, 1.0, 1.5])
        self.assertEqual([p["interfaces_read"] for p in polls],
                         [sorted(snapshot_interfaces(app.plan))] * 4)

    def test_first_decision_relative_to_t0_with_jitter(self):
        # C: last switch handled at 100.0; the loop enters at the end of the
        # switch-wait granularity plus 1 ms jitter; the runner's t0 is C.
        c = 100.0
        entry = c + SWITCH_WAIT_POLL_S + 0.001
        t0 = c
        new = [entry + 0.5 * k for k in range(0, 24)]
        events = _write_logs(self.root / "new", new)
        result = _verify(self.root / "new", events, t0)
        self.assertTrue(result["verified"], result["reasons"])
        coverage = result["coverage"]
        self.assertAlmostEqual(coverage["first_decided_monotonic_s"] - t0, 0.601)
        self.assertEqual(coverage["first_decision_bound_s"], 1.0)
        self.assertAlmostEqual(coverage["expected_first_decision_max_s"], 0.6)
        self.assertAlmostEqual(coverage["first_decision_jitter_margin_s"], 0.4)
        # The old schedule slept one interval before its warm-up poll: the
        # first decision landed at C + 2I + 0.101 s and failed the bound.
        old = [entry + 0.5 + 0.5 * k for k in range(0, 24)]
        events = _write_logs(self.root / "old", old)
        result = _verify(self.root / "old", events, t0)
        self.assertIn("later than the first post-warm-up poll", " ".join(result["reasons"]))


# ---------------------------------------------------------------------------
# Finding 4: receiver-sourced per-flow loss and goodput; no silent omission
# ---------------------------------------------------------------------------


class _ReceiverBackend(runner.OfflineMockBackend):
    """The receiver report says 10% less goodput than the client's copy."""

    def _mock_server_output(self, port):
        text = super()._mock_server_output(port)
        if not text:
            return text
        document = json.loads(text)
        for key in ("sum_received", "sum"):
            document["end"][key]["bits_per_second"] *= 0.9
        return json.dumps(document)


class _NoReceiverBackend(runner.OfflineMockBackend):
    """A legacy run: no receiver report at all (client reports only)."""

    def _mock_server_output(self, port):
        return ""


class _MissingFlowBackend(runner.OfflineMockBackend):
    """One uncongested flow has neither a receiver nor a client report."""

    def __init__(self, port, **kwargs):
        super().__init__(**kwargs)
        self.port = str(port)

    def start_host_process(self, host_id, command):
        args = list(command)
        if "-p" in args and args[args.index("-p") + 1] == self.port:
            return runner._MockManagedProcess(host_id, tuple(args), "")
        return super().start_host_process(host_id, command)


class FlowReportTest(_TempDir):
    def _flows(self, result, phase):
        return result["summary"]["phases"][phase]

    def test_the_receiver_report_is_the_source_when_present(self):
        base, _ = framework.run_trial(self.root, "base", ROUTING_POLICY_CONVENTIONAL)
        rx, _ = framework.run_trial(self.root, "rx", ROUTING_POLICY_CONVENTIONAL,
                                    backend=_ReceiverBackend(monotonic_clock=framework.Clock()))
        for phase in ("uncongested", "congested"):
            for a, b in zip(self._flows(base, phase)["flows"], self._flows(rx, phase)["flows"]):
                self.assertAlmostEqual(b["measured_goodput_bps"], 0.9 * a["measured_goodput_bps"])
                self.assertEqual(a["loss_pct"], b["loss_pct"])
            sources = rx["flow_report_sources"][phase]
            self.assertTrue(all(name.startswith("iperf3_server_") for name in sources.values()))

    def test_the_offline_mock_receiver_and_client_reports_agree(self):
        result, _ = framework.run_trial(self.root, "agree", ROUTING_POLICY_CONVENTIONAL)
        raw = self.root / "agree" / "raw"
        for phase in ("uncongested", "congested"):
            for flow in self._flows(result, phase)["flows"]:
                server = metrics.parse_iperf3_udp_json(
                    raw / f"iperf3_server_{phase}_{flow['flow_id']}.json")
                client = metrics.parse_iperf3_udp_json(raw / f"iperf3_{phase}_{flow['flow_id']}.json")
                for key in ("achieved_goodput_bps", "loss_percent", "jitter_ms"):
                    self.assertEqual(server[key], client[key])

    def test_the_client_report_is_used_only_without_a_receiver_report(self):
        base, _ = framework.run_trial(self.root, "base", ROUTING_POLICY_CONVENTIONAL)
        legacy, _ = framework.run_trial(self.root, "legacy", ROUTING_POLICY_CONVENTIONAL,
                                        backend=_NoReceiverBackend(monotonic_clock=framework.Clock()))
        self.assertEqual(base["summary"]["phases"], legacy["summary"]["phases"])
        for sources in legacy["flow_report_sources"].values():
            self.assertTrue(all(name.startswith("iperf3_u") or name.startswith("iperf3_c")
                                for name in sources.values()))

    def test_a_planned_flow_without_a_report_nulls_the_aggregate(self):
        workload = json.loads(json.dumps(runner.generate_workload(3001, bottleneck_bps=10_000_000)))
        phase = next(p for p in workload["phases"] if p["phase_id"] == "uncongested")
        port = phase["flows"][1]["dst_port"]
        result, _ = framework.run_trial(
            self.root, "missing", ROUTING_POLICY_CONVENTIONAL,
            backend=_MissingFlowBackend(port, monotonic_clock=framework.Clock()))
        block = self._flows(result, "uncongested")
        missing = block["flows"][1]
        self.assertEqual((missing["measured_goodput_bps"], missing["loss_pct"]), (None, None))
        self.assertIsNone(block["aggregate"]["goodput_bps"])
        self.assertIsNone(block["aggregate"]["loss_pct"])
        self.assertFalse(result["summary"]["baseline_checks"]["uncongested_delivered"])
        self.assertIsNone(result["flow_report_sources"]["uncongested"][missing["flow_id"]])
        present = [f for f in block["flows"] if f is not missing]
        self.assertTrue(all(f["loss_pct"] is not None for f in present))


# ---------------------------------------------------------------------------
# Finding 5: verification edge cases
# ---------------------------------------------------------------------------


class VerificationEdgeTest(_TempDir):
    T0 = 100.0
    TIMES = [100.0 + 0.5 * k for k in range(0, 21)]          # polls 100.0 .. 110.0

    def test_route_changes_count_only_strictly_inside_the_trial(self):
        events = _write_logs(self.root / "a", self.TIMES, switches={8: NEW_ROUTE, 20: OLD_ROUTE})
        result = _verify(self.root / "a", events, self.T0)
        self.assertTrue(result["verified"], result["reasons"])
        self.assertEqual(result["route_change_count"], 1)        # the one at E is not counted
        self.assertEqual(result["out_of_trial_switch_count"], 1)
        self.assertEqual(result["post_trial_route_flow_mod_count"], 6)

    def test_the_runner_reports_the_in_trial_count(self):
        result, _ = framework.run_trial(self.root, "r", ROUTING_POLICY_REACTIVE)
        records = decision_log.read_decision_log(self.root / "r" / "raw" / "decision_log.jsonl")
        t0 = result["policy_verification"]["trial_start_monotonic_s"]
        inside = sum(r["action"] == "switch-route" and 0 < r["monotonic_s"] - t0 < 60.0
                     for r in records)
        self.assertEqual(result["policy_execution"]["route_change_count"], inside)
        self.assertEqual(result["manifest"]["policy"]["observed_route_changes"], inside)
        self.assertLess(inside, sum(r["action"] == "switch-route" for r in records))

    def test_install_before_remove_on_a_switch_is_not_corroborated(self):
        t = self.TIMES[8]
        mods = [{"event_type": "flow_mod_install", "monotonic_s": t + 0.001, "switch_id": sw,
                 "detail": {"route": list(NEW_ROUTE)}} for sw in NEW_ROUTE[1:-1]]
        mods += [{"event_type": "flow_mod_remove", "monotonic_s": t + 0.002, "switch_id": sw,
                  "detail": {"route": list(OLD_ROUTE)}} for sw in OLD_ROUTE[1:-1]]
        events = _write_logs(self.root / "o", self.TIMES, switches={8: NEW_ROUTE}, mods=mods)
        result = _verify(self.root / "o", events, self.T0)
        self.assertIn("before removing the previous one on switch(es) ['s1', 's4']",
                      " ".join(result["reasons"]))
        # Equal timestamps are ordered by the log position.
        same = [dict(m, monotonic_s=t + 0.001) for m in mods]
        events = _write_logs(self.root / "s", self.TIMES, switches={8: NEW_ROUTE}, mods=same)
        self.assertFalse(_verify(self.root / "s", events, self.T0)["verified"])
        ordered = same[3:] + same[:3]
        events = _write_logs(self.root / "k", self.TIMES, switches={8: NEW_ROUTE}, mods=ordered)
        self.assertTrue(_verify(self.root / "k", events, self.T0)["verified"])

    def test_installs_must_cover_every_switch_of_the_new_route(self):
        t = self.TIMES[8]
        mods = [{"event_type": "flow_mod_remove", "monotonic_s": t + 0.001, "switch_id": sw,
                 "detail": {"route": list(OLD_ROUTE)}} for sw in OLD_ROUTE[1:-1]]
        mods += [{"event_type": "flow_mod_install", "monotonic_s": t + 0.002, "switch_id": "s1",
                  "detail": {"route": list(NEW_ROUTE)}}]
        events = _write_logs(self.root / "c", self.TIMES, switches={8: NEW_ROUTE}, mods=mods)
        result = _verify(self.root / "c", events, self.T0, switch_ids=_plan().switch_dpids)
        self.assertIn("installed no rule on new-route switch(es) ['s3', 's4']",
                      " ".join(result["reasons"]))

    def test_rule_application_may_complete_after_the_end_within_one_interval(self):
        t = self.TIMES[19]                       # decision at E - 0.5
        late = [{"event_type": kind, "monotonic_s": self.T0 + 10.0 + 0.2 + 0.001 * i,
                 "switch_id": sw, "detail": {"route": list(route)}}
                for i, (kind, route, sw) in enumerate(
                    [("flow_mod_remove", OLD_ROUTE, sw) for sw in OLD_ROUTE[1:-1]]
                    + [("flow_mod_install", NEW_ROUTE, sw) for sw in NEW_ROUTE[1:-1]])]
        times = self.TIMES[:20]                  # no decision after the switch
        events = _write_logs(self.root / "g", times, switches={19: NEW_ROUTE}, mods=late)
        result = _verify(self.root / "g", events, self.T0)
        self.assertTrue(result["verified"], result["reasons"])
        self.assertEqual(result["route_flow_mod_count"], 0)       # none inside (t0, E)
        self.assertEqual(t, self.T0 + 9.5)
        beyond = [dict(m, monotonic_s=m["monotonic_s"] + 0.5) for m in late]
        events = _write_logs(self.root / "b", times, switches={19: NEW_ROUTE}, mods=beyond)
        self.assertIn("not corroborated", " ".join(_verify(self.root / "b", events, self.T0)["reasons"]))
        # The window closes at the next decision record.
        after_next = [dict(m, monotonic_s=self.TIMES[9] + 0.01) for m in late]
        events = _write_logs(self.root / "n", self.TIMES, switches={8: NEW_ROUTE}, mods=after_next)
        reasons = " ".join(_verify(self.root / "n", events, self.T0)["reasons"])
        self.assertIn("not corroborated", reasons)

    def test_interfaces_read_must_cover_the_plan_on_decided_polls(self):
        planned = snapshot_interfaces(_plan())
        events = _write_logs(self.root / "ok", self.TIMES, planned=planned)
        self.assertTrue(_verify(self.root / "ok", events, self.T0,
                                planned_interfaces=planned)["verified"])
        events = _write_logs(self.root / "part", self.TIMES, planned=planned[:-1])
        reasons = " ".join(_verify(self.root / "part", events, self.T0,
                                   planned_interfaces=planned)["reasons"])
        self.assertIn(f"did not read the planned interface(s) ['{planned[-1]}']", reasons)
        events = _write_logs(self.root / "none", self.TIMES, planned=())
        self.assertIn("read no interface", " ".join(_verify(self.root / "none", events,
                                                            self.T0)["reasons"]))

    def test_poll_gap_diagnostics_name_the_collector_threshold(self):
        self.assertEqual(COLLECTOR_POLL_GAP_FACTOR, POLL_GAP_FACTOR)
        times = [t for k, t in enumerate(self.TIMES) if k != 7]   # one missed poll: 1.0 s
        events = _write_logs(self.root / "gap", times)
        result = _verify(self.root / "gap", events, self.T0)
        self.assertTrue(result["verified"], result["reasons"])   # contract tolerance
        self.assertEqual(result["poll_intervals"]["intervals_over_collector_threshold"], 1)
        self.assertEqual(result["poll_intervals"]["collector_gap_threshold_s"], 0.75)
        self.assertIn("the M6A.1 collector blocks this capture", " ".join(result["notes"]))

    def test_conventional_counts_only_in_trial_route_flow_mods(self):
        def appender(*events):
            def tamper(backend, report):
                with open(backend.paths["events"], "a", encoding="utf-8") as handle:
                    for when, kind, detail in events:
                        handle.write(json.dumps({
                            "timestamp_s": when, "monotonic_s": when, "event_type": kind,
                            "dpid": 1, "switch_id": "s1", "detail": detail}) + "\n")
            return tamper

        cases = {
            "teardown": ([(1060.5, "flow_mod_remove", {"route": list(OLD_ROUTE)}),
                          (1060.0, "flow_mod_remove", {"kind": "ipv4_unicast"})], True),
            "table-miss": ([(1030.0, "flow_mod_install", {"kind": "table_miss_drop"})], True),
            "mid-trial": ([(1030.0, "flow_mod_remove", {"kind": "ipv4_unicast"})], False),
        }
        for name, (events, verified) in cases.items():
            with self.subTest(case=name):
                backend = framework._TamperingBackend(appender(*events),
                                                      monotonic_clock=framework.Clock())
                result, _ = framework.run_trial(self.root, name, ROUTING_POLICY_CONVENTIONAL,
                                                backend=backend)
                self.assertEqual(result["policy_execution"]["execution_verified"], verified)
                self.assertEqual(result["summary"]["controller"]["static_route_retained"], verified)
                self.assertGreater(result["summary"]["controller"]["mid_trial_rule_changes"], 0)
        self.assertEqual(len(in_trial_route_flow_mods(
            [{"event_type": "flow_mod_install", "monotonic_s": 5.0, "detail": {}}],
            trial_start_monotonic_s=0.0, trial_duration_s=5.0)), 0)


# ---------------------------------------------------------------------------
# Finding 6: purpose and seed gating of the trial script
# ---------------------------------------------------------------------------


class TrialPurposeTest(_TempDir):
    def _main(self, *argv, root=False, factory=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = trial_script.main(list(argv), backend_factory=factory,
                                     is_root=lambda: root)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_refusals_exit_2_before_creating_anything(self):
        cases = (
            ("3001", "offline", []),                                    # default purpose
            ("3040", "live", ["--authorized-by", "Johaan"]),
            ("3001", "offline", ["--purpose", "pilot", "--authorized-by", "Johaan"]),
            ("3001", "live", ["--purpose", "pilot"]),
            ("3002", "live", ["--purpose", "formal", "--authorized-by", "  "]),
            ("9001", "live", ["--purpose", "formal", "--authorized-by", "Johaan"]),
            ("3041", "live", ["--purpose", "pilot", "--authorized-by", "Johaan"]),
        )
        for seed, mode, extra in cases:
            with self.subTest(seed=seed, mode=mode, extra=extra):
                out = self.root / f"{seed}-{mode}-{len(extra)}"
                code, _, err = self._main("--arm", "reactive-congestion-v1", "--seed", seed,
                                          "--output-dir", str(out), "--mode", mode,
                                          "--git-commit", COMMIT, *extra, root=True,
                                          factory=lambda m, c: self.fail("backend built"))
                self.assertEqual(code, 2, err)
                self.assertIn("nothing was created", err)
                self.assertFalse(out.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_purpose_is_stamped_into_the_report_and_the_manifest(self):
        out = self.root / "ok"
        code, stdout, _ = self._main("--arm", "conventional-shortest-path", "--seed", "9001",
                                     "--output-dir", str(out), "--mode", "offline",
                                     "--git-commit", COMMIT)
        self.assertEqual(code, 0)
        report = json.loads(stdout)
        self.assertEqual((report["purpose"], report["authorized_by"]),
                         ("non-pilot-validation", None))
        notes = json.loads((out / "manifest.json").read_text())["provenance"]["notes"]
        self.assertTrue(notes.endswith("; m6a1 purpose: non-pilot-validation"), notes)

    def test_an_authorised_live_formal_trial_passes_the_gate(self):
        out = self.root / "formal"
        code, stdout, _ = self._main(
            "--arm", "adaptiveflow-r1", "--seed", "3005", "--output-dir", str(out),
            "--mode", "live", "--purpose", "formal", "--authorized-by", "Johaan",
            "--git-commit", COMMIT, root=True,
            factory=lambda mode, clock: framework._StartFailure())
        self.assertEqual(code, 1)          # the injected backend refuses to start
        report = json.loads(stdout)
        self.assertEqual((report["purpose"], report["authorized_by"]), ("formal", "Johaan"))

    def test_the_block_runner_passes_its_purpose_to_every_trial(self):
        log = block_runner.run_block(
            seed=9003, topology="diamond-v1", output_dir=self.root / "block", mode="offline",
            purpose="non-pilot-validation", git_commit=COMMIT,
            environment=e2e._FakeEnvironment(), sleeper=lambda s: None)
        self.assertEqual(len(log["trials"]), 4)
        for trial in log["trials"]:
            manifest = json.loads((self.root / "block" / trial["run_dir"] / "manifest.json")
                                  .read_text())
            self.assertIn("m6a1 purpose: non-pilot-validation", manifest["provenance"]["notes"])
        with self.assertRaises(block_runner.BlockRefusal):
            block_runner.default_trial_runner(
                "reactive-congestion-v1", self.root / "x", seed=3001,
                topology_path=TOPOLOGIES["diamond-v1"], mode="offline", git_commit=COMMIT)
        self.assertFalse((self.root / "x").exists())


# ---------------------------------------------------------------------------
# Finding 7: controller CPU overhead
# ---------------------------------------------------------------------------


class _CpuBackend(runner.OfflineMockBackend):
    def __init__(self, samples, **kwargs):
        super().__init__(**kwargs)
        self._samples = iter(samples)

    def read_controller_cpu(self):
        sample = next(self._samples)
        if isinstance(sample, Exception):
            raise sample
        return sample


def _cpu(pid=77, ticks=100, utime=0, stime=0):
    return {"pid": pid, "clock_ticks_per_s": ticks, "utime_ticks": utime, "stime_ticks": stime}


class ControllerCpuTest(_LiveBackendCase):
    STAT = ("4321 (python3 osken (launcher)) S 1 4321 4321 0 -1 4194560 100 0 0 0 "
            "{utime} {stime} 0 0 20 0 3 0 12345 1000000 2000 18446744073709551615\n")

    def test_proc_stat_parsing_handles_a_comm_with_spaces_and_parentheses(self):
        self.assertEqual(parse_proc_stat_cpu(self.STAT.format(utime=111, stime=222)), (111, 222))
        for bad in ("", "4321 (x) S 1 2", "4321 (x) S 1 2 3 4 5 6 7 8 9 10 -1 5"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_proc_stat_cpu(bad)

    def test_the_live_backend_reads_proc_stat_of_the_controller(self):
        reads = []
        backend = MininetBackend(
            sysfs_net_root=self.sysfs, command_runner=lambda a, t: (1, "", ""),
            proc_stat_reader=lambda path: reads.append(path) or self.STAT.format(utime=5, stime=7),
            clock_ticks=lambda: 100)
        self.assertIsNone(backend.read_controller_cpu())         # no controller yet
        backend.controller_process = _FakeController(self.order)
        self.assertEqual(backend.read_controller_cpu(),
                         {"pid": 4321, "clock_ticks_per_s": 100, "utime_ticks": 5,
                          "stime_ticks": 7})
        self.assertEqual(reads, ["/proc/4321/stat"])
        backend.controller_process.returncode = 1
        with self.assertRaisesRegex(RuntimeError, "controller exited"):
            backend.read_controller_cpu()

    def test_the_runner_writes_the_record_from_t0_to_just_before_teardown(self):
        clock = framework.Clock()
        backend = _CpuBackend([_cpu(utime=10, stime=4), _cpu(utime=250, stime=60)],
                              monotonic_clock=clock)
        result, _ = framework.run_trial(self.root, "cpu", ROUTING_POLICY_REACTIVE,
                                        backend=backend, clock=clock)
        document = json.loads((self.root / "cpu" / "capture" / "controller_cpu.json").read_text())
        self.assertEqual(document, {
            "schema": "mapleleaf.controller-cpu-v1", "pid": 77, "clock_ticks_per_s": 100,
            "utime_ticks_start": 10, "stime_ticks_start": 4, "utime_ticks_end": 250,
            "stime_ticks_end": 60, "monotonic_start_s": 1000.0, "monotonic_end_s": 1060.0})
        self.assertEqual(result["capture_errors"], [])

    def test_a_failed_or_inconsistent_sample_is_a_capture_error_and_no_record(self):
        for name, samples in (("raise", [_cpu(), OSError("no such process")]),
                              ("pid", [_cpu(), _cpu(pid=78)])):
            with self.subTest(case=name):
                clock = framework.Clock()
                result, _ = framework.run_trial(self.root, name, ROUTING_POLICY_CONVENTIONAL,
                                                backend=_CpuBackend(samples, monotonic_clock=clock),
                                                clock=clock)
                self.assertFalse((self.root / name / "capture" / "controller_cpu.json").exists())
                self.assertEqual([e["stage"] for e in result["capture_errors"]],
                                 ["controller-cpu-end"])

    def test_offline_runs_write_no_record(self):
        framework.run_trial(self.root, "offline", ROUTING_POLICY_CONVENTIONAL)
        self.assertFalse((self.root / "offline" / "capture" / "controller_cpu.json").exists())


# ---------------------------------------------------------------------------
# Finding 8: multi-block sessions
# ---------------------------------------------------------------------------


class _FakeBlocks:
    """A block executor that runs nothing: four 'trials' and their cooldowns."""

    def __init__(self, outcome=None, *, trailing_cooldown=True):
        self.outcome = outcome or (lambda seed, topology: "eligible")
        self.trailing = trailing_cooldown
        self.calls = []

    def __call__(self, *, seed, topology, output_dir, mode, purpose, authorized_by,
                 git_commit, sleeper, **kwargs):
        self.calls.append((seed, topology))
        Path(output_dir).mkdir(parents=True)
        status = self.outcome(seed, topology)
        trials, cooldowns = [], []
        for position in range(1, 5):
            trials.append({"position": position})
            if status == "hard-stop" and position == 2:
                break
            if position < 4 or self.trailing:
                sleeper(block_runner.COOLDOWN_S)
                cooldowns.append({"after_position": position, "seconds": block_runner.COOLDOWN_S})
        exclusions = [] if status == "eligible" else [{"reason": f"injected {status}"}]
        return {"status": status, "trials": trials, "cooldowns": cooldowns,
                "exclusions": exclusions, "block_excluded": status != "eligible",
                "hard_stop": {"class": "teardown-not-clean", "reason": "injected"}
                if status == "hard-stop" else None}


class SessionTest(_TempDir):
    def _session(self, name, seeds, *, purpose="pilot", mode="live", authorized_by="Johaan",
                 blocks=None, **kwargs):
        blocks = blocks or _FakeBlocks()
        sleeps = []
        log = session_runner.run_session(
            seeds=seeds, output_dir=self.root / name, mode=mode, purpose=purpose,
            authorized_by=authorized_by, git_commit=COMMIT, block_executor=blocks,
            sleeper=sleeps.append, clock=lambda: 0.0, **kwargs)
        return log, blocks, sleeps

    def test_topology_order_matches_the_frozen_rule(self):
        from adaptiveflow.amendment_analysis import _primary_topology_order
        for seed in range(3001, 3041):
            self.assertEqual(session_runner.topology_order(seed), _primary_topology_order(seed))

    def test_a_validation_session_runs_both_topologies_per_seed_with_cooldowns(self):
        blocks = _FakeBlocks(lambda s, t: "excluded" if (s, t) == (9002, "diamond-v1")
                             else "eligible")
        log, _, sleeps = self._session("v", [9001, 9002], purpose="non-pilot-validation",
                                       mode="offline", authorized_by=None, blocks=blocks)
        self.assertEqual(blocks.calls, [(9001, "diamond-v1"), (9001, "diamond-balanced-v1"),
                                        (9002, "diamond-balanced-v1"), (9002, "diamond-v1")])
        self.assertEqual(sleeps, [30.0] * 16)       # every trial, across blocks too
        self.assertEqual(log["status"], "complete")
        self.assertEqual(log["unreplaced_exclusions"][0]["replaces_seed"], 9002)
        self.assertEqual(session_runner.session_exit_code(log), 1)
        self.assertEqual(sorted(p.name for p in (self.root / "v").iterdir()),
                         ["01-seed9001-diamond-v1", "02-seed9001-diamond-balanced-v1",
                          "03-seed9002-diamond-balanced-v1", "04-seed9002-diamond-v1",
                          "session_log.json"])

    def test_exclusions_are_replaced_fifo_exactly_as_the_registered_planner(self):
        bad = {(3001, "diamond-v1"), (3021, "diamond-v1"), (3002, "diamond-balanced-v1"),
               (3002, "diamond-v1")}
        blocks = _FakeBlocks(lambda s, t: "excluded" if (s, t) in bad else "eligible")
        log, _, sleeps = self._session("p", [3001, 3002, 3003], blocks=blocks)
        plan = plan_block_replacements(3, excluded_blocks=sorted(bad))
        self.assertEqual(blocks.calls, [(e["seed"], e["topology"]) for e in plan["execution_log"]])
        self.assertEqual(log["reserve_used"], plan["reserve_used"])
        self.assertEqual(log["reserve_used"], [3021, 3022, 3023, 3024])
        self.assertEqual([b["role"] for b in log["blocks"]],
                         [e["role"] for e in plan["execution_log"]])
        self.assertEqual(log["eligible_blocks_by_topology"],
                         plan["eligible_blocks_by_topology"])
        self.assertEqual([b["arm_order"] for b in log["blocks"]],
                         [arm_order(s) for s, _ in blocks.calls])
        self.assertEqual(log["status"], "complete")
        self.assertEqual(session_runner.session_exit_code(log), 0)
        self.assertEqual(len(sleeps), 4 * len(blocks.calls))

    def test_reserve_depletion_stops_the_session(self):
        blocks = _FakeBlocks(lambda s, t: "excluded" if s >= 3021 or (s, t) == (3001, "diamond-v1")
                             else "eligible")
        log, _, _ = self._session("d", [3001, 3002, 3003], blocks=blocks)
        self.assertEqual(log["status"], "reserve-depleted")
        self.assertEqual(log["reserve_used"], list(range(3021, 3041)))
        self.assertEqual(len(blocks.calls), 22)                  # 3002 never runs
        self.assertEqual(session_runner.session_exit_code(log), 4)
        self.assertIn("3021-3040 are exhausted", log["stop_reason"])

    def test_a_hard_stop_stops_the_session(self):
        blocks = _FakeBlocks(lambda s, t: "hard-stop" if (s, t) == (3001, "diamond-balanced-v1")
                             else "eligible")
        log, _, sleeps = self._session("h", [3001, 3002, 3003], blocks=blocks)
        self.assertEqual(blocks.calls, [(3001, "diamond-v1"), (3001, "diamond-balanced-v1")])
        self.assertEqual(log["status"], "hard-stop")
        self.assertEqual(log["hard_stop"]["step"], 2)
        self.assertEqual(session_runner.session_exit_code(log), 3)
        on_disk = json.loads((self.root / "h" / "session_log.json").read_text())
        self.assertEqual(on_disk["status"], "hard-stop")

    def test_the_session_keeps_the_cooldown_between_blocks(self):
        blocks = _FakeBlocks(trailing_cooldown=False)
        log, _, sleeps = self._session("c", [9001], purpose="non-pilot-validation",
                                       mode="offline", authorized_by=None, blocks=blocks)
        self.assertEqual(sleeps, [30.0] * 7)    # 3 + 3 in the blocks, 1 between them
        self.assertEqual(log["session_cooldowns"], [{"before_step": 2, "seconds": 30.0}])

    def test_a_formal_session_continues_after_the_pilot(self):
        pilot_bad = {(3002, "diamond-v1")}
        pilot, _, _ = self._session("pilot", [3001, 3002, 3003],
                                    blocks=_FakeBlocks(lambda s, t: "excluded"
                                                       if (s, t) in pilot_bad else "eligible"))
        (self.root / "pilot.json").write_text(json.dumps(pilot))
        prior = session_script.prior_blocks_from(self.root / "pilot.json")
        self.assertEqual(len(prior), 7)
        formal_bad = {(3005, "diamond-balanced-v1")}
        blocks = _FakeBlocks(lambda s, t: "excluded" if (s, t) in formal_bad else "eligible")
        log, _, _ = self._session("formal", list(range(3004, 3011)), purpose="formal",
                                  blocks=blocks, prior_blocks=prior)
        plan = plan_block_replacements(10, excluded_blocks=sorted(pilot_bad | formal_bad))
        expected = [(e["seed"], e["topology"]) for e in plan["execution_log"]]
        self.assertEqual(blocks.calls, expected[7:])
        self.assertIn((3022, "diamond-balanced-v1"), blocks.calls)   # 3021 went to the pilot
        self.assertEqual(log["eligible_blocks_by_topology"], plan["eligible_blocks_by_topology"])
        self.assertEqual(log["status"], "complete")

    def test_refusals_create_nothing(self):
        cases = (
            dict(seeds=[3001, 3002, 3003], mode="offline"),
            dict(seeds=[3001, 3002, 3003], authorized_by=None),
            dict(seeds=[3001, 3002]),
            dict(seeds=[3001, 3003, 3002]),
            dict(seeds=[9001], purpose="pilot"),
            dict(seeds=[3004, 3005, 3006, 3007, 3008, 3009, 3010], purpose="formal"),
            dict(seeds=list(range(3001, 3010)), purpose="formal"),
            dict(seeds=[3021], purpose="formal"),
            dict(seeds=[3005], purpose="non-pilot-validation", mode="offline",
                 authorized_by=None),
            dict(seeds=[9001, 9001], purpose="non-pilot-validation", mode="offline"),
            dict(seeds=[], purpose="non-pilot-validation", mode="offline"),
            dict(seeds=list(range(3004, 3011)), purpose="formal",
                 prior_blocks=[{"seed": 3001, "topology": "diamond-v1", "eligible": True}]),
        )
        for number, kwargs in enumerate(cases):
            kwargs = {"purpose": "pilot", "mode": "live", "authorized_by": "Johaan", **kwargs}
            with self.subTest(case=kwargs), self.assertRaises(session_runner.SessionRefusal):
                session_runner.run_session(output_dir=self.root / f"r{number}",
                                           git_commit=COMMIT, block_executor=_FakeBlocks(),
                                           **kwargs)
        (self.root / "exists").mkdir()
        with self.assertRaises(session_runner.SessionRefusal):
            session_runner.run_session(seeds=[9001], output_dir=self.root / "exists",
                                       mode="offline", purpose="non-pilot-validation",
                                       git_commit=COMMIT, block_executor=_FakeBlocks())
        self.assertEqual([p.name for p in self.root.iterdir()], ["exists"])

    def test_the_cli_refuses_with_2_and_runs_a_session(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(session_script.main(
                ["--seeds", "3001", "3002", "3003", "--mode", "offline", "--purpose", "pilot",
                 "--authorized-by", "Johaan", "--output-dir", str(self.root / "cli")]), 2)
            self.assertEqual(session_script.main(
                ["--seeds", "3001", "3002", "3003", "--mode", "live", "--purpose", "pilot",
                 "--authorized-by", "Johaan", "--output-dir", str(self.root / "cli")],
                is_root=lambda: False), 2)
        self.assertFalse((self.root / "cli").exists())
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = session_script.main(
                ["--seeds", "9001", "--mode", "offline", "--purpose", "non-pilot-validation",
                 "--output-dir", str(self.root / "cli"), "--git-commit", COMMIT],
                block_executor=_FakeBlocks(), sleeper=lambda s: None)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "complete")

    def test_an_offline_session_through_the_real_block_runner(self):
        sleeps = []
        log = session_runner.run_session(
            seeds=[9005], output_dir=self.root / "real", mode="offline",
            purpose="non-pilot-validation", git_commit=COMMIT, sleeper=sleeps.append,
            block_kwargs={"trial_runner": e2e.trial_runner_with(e2e.quiet_backend),
                          "environment": e2e._FakeEnvironment()})
        self.assertEqual([(b["seed"], b["topology"], b["status"]) for b in log["blocks"]],
                         [(9005, "diamond-v1", "eligible"),
                          (9005, "diamond-balanced-v1", "eligible")])
        self.assertEqual(sleeps, [30.0] * 8)
        self.assertTrue(all(b["trailing_cooldown"] for b in log["blocks"]))
        self.assertEqual(log["session_cooldowns"], [])


# ---------------------------------------------------------------------------
# Finding 9: environment snapshot wiring
# ---------------------------------------------------------------------------


class EnvironmentSnapshotTest(_TempDir):
    def test_package_version_is_passed_only_when_accepted(self):
        seen = {}

        def without(run_dir, stage, *, run_root_command, read_text):
            seen["without"] = (stage, run_root_command, read_text)
            return Path(run_dir) / "x"

        def with_kw(run_dir, stage, *, run_root_command, read_text, package_version=None):
            seen["with"] = package_version
            return Path(run_dir) / "y"

        backend = runner.OfflineMockBackend()
        with mock.patch.object(capture_writer, "write_environment_snapshot", without):
            runner.write_environment_snapshot_for(self.root, "before", backend)
        self.assertEqual(seen["without"][0], "before")
        with mock.patch.object(capture_writer, "write_environment_snapshot", with_kw):
            runner.write_environment_snapshot_for(self.root, "after", backend)
            self.assertEqual(seen["with"]("os-ken"), "os-ken offline-mock")
            runner.write_environment_snapshot_for(self.root, "after", object())
            self.assertIs(seen["with"], runner.installed_package_version)

    def test_installed_package_version(self):
        self.assertIsNone(runner.installed_package_version("mapleleaf-surely-not-installed-x"))

    def test_the_cpu_online_list_is_an_allowed_read_with_a_mock_value(self):
        self.assertIn("/sys/devices/system/cpu/online", ENVIRONMENT_TEXT_PATHS)
        self.assertEqual(check_environment_path("/sys/devices/system/cpu/online"),
                         "/sys/devices/system/cpu/online")
        self.assertEqual(runner.OfflineMockBackend().read_environment_text(
            "/sys/devices/system/cpu/online"), "0-1\n")


# ---------------------------------------------------------------------------
# Finding 10: offline rx follows tx along the installed route
# ---------------------------------------------------------------------------


class MockRxTest(_TempDir):
    def test_rx_bytes_follow_tx_along_the_static_route(self):
        result, _ = framework.run_trial(self.root, "rx", ROUTING_POLICY_CONVENTIONAL)
        plan = _plan()
        samples = metrics.parse_link_counters_jsonl(self.root / "rx" / "raw" / "link_counters.jsonl")
        last = {s.interface_name: s for s in samples if abs(s.elapsed_s - 60.0) < 1e-6}
        port_of = {(b.switch_id, b.peer_id): b.interface_name for b in plan.port_bindings}
        route = runner._static_route(plan)
        self.assertGreater(last[port_of[(route[1], route[0])]].rx_bytes, 0)   # h1 -> s1
        for u, v in zip(route[1:-2], route[2:-1]):                             # core hops
            self.assertEqual(last[port_of[(u, v)]].tx_bytes, last[port_of[(v, u)]].rx_bytes)
            self.assertGreater(last[port_of[(v, u)]].rx_bytes, 0)
        self.assertIn("plumbing values, not data", runner.OfflineMockBackend.__doc__)


# ---------------------------------------------------------------------------
# Isolation: the new module paths stay clean
# ---------------------------------------------------------------------------


class IsolationTest(unittest.TestCase):
    def test_mapleleaf_modules_never_name_adaptiveflow(self):
        for name in ("runner.py", "controller.py", "policy_loop.py", "mininet_adapter.py",
                     "emulation_contracts.py"):
            text = (REPO / "mapleleaf" / name).read_text(encoding="utf-8")
            self.assertNotIn("adaptiveflow", text.lower(), name)


if __name__ == "__main__":
    unittest.main()
