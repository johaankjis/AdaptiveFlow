"""Offline tests for mapleleaf.mininet_adapter.

These tests use only the Python standard library.  They never import
Mininet, never touch Open vSwitch, never need root, and never claim that a
live emulation ran: live-only code paths are exercised against fakes
(injected command runner, popen factory, fake ``net`` object, temporary
sysfs tree).
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mapleleaf.controller import BaselineRuleEngine
from mapleleaf.emulation_contracts import (
    EmulationBackend,
    RoutePlan,
    SwitchFlowRule,
    TeardownReport,
)
from mapleleaf.mininet_adapter import (
    MininetBackend,
    PopenManagedProcess,
    build_controller_command,
    build_controller_env,
    build_route_plan,
    canonical_link_interfaces,
    check_teardown_hygiene,
    find_name_conflicts,
    format_dpid,
    host_mac,
    link_spec_for_mininet,
    owned_interface_names,
    parse_ovs_list_br,
    parse_ping_output,
    parse_sysfs_counters,
    read_sysfs_counters,
    resolve_controller_launcher,
    resolve_osken_bin,
    smoke_test_topology,
    validate_plan_isolation,
)
from mapleleaf.topology import Link, load_topology, parse_topology

DIAMOND = Path(__file__).resolve().parents[1] / "scenarios" / "diamond-v1.json"
H1_MAC, H2_MAC = "00:00:00:00:00:01", "00:00:00:00:00:02"
H1_IP, H2_IP = "10.10.0.1", "10.10.0.2"


def _rule(sw, dpid, in_port, dst_mac, dst_ip, out_port, src, dst):
    return SwitchFlowRule(sw, dpid, 100, in_port, dst_mac, dst_ip, out_port, src, dst)


def _topo(nodes, links):
    return parse_topology(
        {
            "schema_version": 1,
            "topology_id": "t",
            "nodes": [{"id": n, "kind": k} for n, k in nodes],
            "links": [
                {"endpoints": list(e), "capacity_bps": 1_000_000, "delay_ms": 0}
                for e in links
            ],
        }
    )


class DiamondRoutePlanTest(unittest.TestCase):
    def setUp(self):
        self.plan = build_route_plan(load_topology(DIAMOND))

    def test_metadata(self):
        self.assertEqual(self.plan.topology_id, "diamond-v1")
        self.assertEqual(self.plan.topology_version, 1)
        self.assertEqual(self.plan.policy_id, "conventional-shortest-path")
        self.assertEqual(self.plan.policy_version, 1)

    def test_host_addressing(self):
        h1, h2 = self.plan.hosts["h1"], self.plan.hosts["h2"]
        self.assertEqual((h1.ip, h1.prefixlen, h1.mac, h1.cidr), (H1_IP, 24, H1_MAC, "10.10.0.1/24"))
        self.assertEqual((h2.ip, h2.prefixlen, h2.mac, h2.cidr), (H2_IP, 24, H2_MAC, "10.10.0.2/24"))
        self.assertEqual(sorted(self.plan.hosts), ["h1", "h2"])

    def test_dpids(self):
        self.assertEqual(dict(self.plan.switch_dpids), {"s1": 1, "s2": 2, "s3": 3, "s4": 4})
        self.assertEqual(format_dpid(1), "0000000000000001")
        self.assertEqual(format_dpid(255), "00000000000000ff")

    def test_port_bindings(self):
        got = [
            (b.switch_id, b.dpid, b.port_no, b.interface_name, b.peer_id, b.peer_kind,
             b.link_endpoints, b.capacity_bps, b.delay_ms)
            for b in self.plan.port_bindings
        ]
        self.assertEqual(
            got,
            [
                ("s1", 1, 1, "s1-eth1", "h1", "host", ("h1", "s1"), 100_000_000, 1),
                ("s1", 1, 2, "s1-eth2", "s2", "switch", ("s1", "s2"), 100_000_000, 5),
                ("s1", 1, 3, "s1-eth3", "s3", "switch", ("s1", "s3"), 100_000_000, 5),
                ("s2", 2, 1, "s2-eth1", "s1", "switch", ("s1", "s2"), 100_000_000, 5),
                ("s2", 2, 2, "s2-eth2", "s4", "switch", ("s2", "s4"), 10_000_000, 5),
                ("s3", 3, 1, "s3-eth1", "s1", "switch", ("s1", "s3"), 100_000_000, 5),
                ("s3", 3, 2, "s3-eth2", "s4", "switch", ("s3", "s4"), 100_000_000, 5),
                ("s4", 4, 1, "s4-eth1", "h2", "host", ("h2", "s4"), 100_000_000, 1),
                ("s4", 4, 2, "s4-eth2", "s2", "switch", ("s2", "s4"), 10_000_000, 5),
                ("s4", 4, 3, "s4-eth3", "s3", "switch", ("s3", "s4"), 100_000_000, 5),
            ],
        )

    def test_routes(self):
        self.assertEqual(
            dict(self.plan.routes),
            {
                "h1->h2": ("h1", "s1", "s2", "s4", "h2"),
                "h2->h1": ("h2", "s4", "s2", "s1", "h1"),
            },
        )

    def test_exact_flow_rules(self):
        self.assertEqual(
            self.plan.flow_rules,
            (
                _rule("s1", 1, 1, H2_MAC, H2_IP, 2, "h1", "h2"),
                _rule("s1", 1, 2, H1_MAC, H1_IP, 1, "h2", "h1"),
                _rule("s2", 2, 1, H2_MAC, H2_IP, 2, "h1", "h2"),
                _rule("s2", 2, 2, H1_MAC, H1_IP, 1, "h2", "h1"),
                _rule("s4", 4, 1, H1_MAC, H1_IP, 2, "h2", "h1"),
                _rule("s4", 4, 2, H2_MAC, H2_IP, 1, "h1", "h2"),
            ),
        )

    def test_unused_branch_has_no_rules(self):
        self.assertEqual([r for r in self.plan.flow_rules if r.switch_id == "s3"], [])

    def test_no_loop_forwarding(self):
        # Every rule forwards out of a different port than it came in on,
        # and no rule ever outputs toward s3 (the loop's unused branch).
        for r in self.plan.flow_rules:
            self.assertNotEqual(r.in_port, r.out_port)
            self.assertEqual(r.priority, 100)
        self.assertNotIn(3, [r.out_port for r in self.plan.flow_rules if r.switch_id in ("s1", "s4")])

    def test_json_round_trip(self):
        text = json.dumps(self.plan.to_dict(), sort_keys=True)
        again = RoutePlan.from_dict(json.loads(text))
        self.assertEqual(again.to_dict(), self.plan.to_dict())
        self.assertEqual(again.flow_rules, self.plan.flow_rules)
        self.assertEqual(again.port_bindings, self.plan.port_bindings)

    def test_deterministic_and_file_order_independent(self):
        doc = json.loads(DIAMOND.read_text())
        doc["nodes"].reverse()
        doc["links"].reverse()
        shuffled = build_route_plan(parse_topology(doc))
        self.assertEqual(shuffled.to_dict(), self.plan.to_dict())

    def test_plan_passes_controller_validation(self):
        engine = BaselineRuleEngine(self.plan)
        self.assertEqual(engine.dpids(), (1, 2, 3, 4))

    def test_policy_override(self):
        plan = build_route_plan(load_topology(DIAMOND), policy_id="x", policy_version=7)
        self.assertEqual((plan.policy_id, plan.policy_version), ("x", 7))


class RoutePlanErrorTest(unittest.TestCase):
    def test_unreachable_host_pair_raises(self):
        topo = _topo(
            [("h1", "host"), ("h2", "host"), ("s1", "switch"), ("s2", "switch")],
            [("h1", "s1"), ("h2", "s2")],
        )
        with self.assertRaisesRegex(ValueError, "unreachable"):
            build_route_plan(topo)

    def test_host_to_host_link_rejected(self):
        topo = _topo([("h1", "host"), ("h2", "host")], [("h1", "h2")])
        with self.assertRaises(ValueError):
            build_route_plan(topo)

    def test_multihomed_host_rejected(self):
        topo = _topo(
            [("h1", "host"), ("s1", "switch"), ("s2", "switch")],
            [("h1", "s1"), ("h1", "s2"), ("s1", "s2")],
        )
        with self.assertRaisesRegex(ValueError, "exactly one"):
            build_route_plan(topo)

    def test_long_interface_name_rejected(self):
        topo = _topo(
            [("h1", "host"), ("switch-very-long", "switch")],
            [("h1", "switch-very-long")],
        )
        with self.assertRaisesRegex(ValueError, "exceeds"):
            build_route_plan(topo)

    def test_three_hosts_share_rules_without_conflict(self):
        topo = _topo(
            [("h1", "host"), ("h2", "host"), ("h3", "host"),
             ("s1", "switch"), ("s2", "switch")],
            [("h1", "s1"), ("h2", "s1"), ("h3", "s2"), ("s1", "s2")],
        )
        plan = build_route_plan(topo)
        self.assertEqual(len(plan.routes), 6)
        self.assertEqual(plan.hosts["h3"].ip, "10.10.0.3")
        self.assertEqual(plan.hosts["h3"].mac, "00:00:00:00:00:03")
        BaselineRuleEngine(plan)  # validates
        # Rules on s2 toward h1 and h2 both enter on port 1 (from s1)
        s2_rules = [r for r in plan.flow_rules if r.switch_id == "s2"]
        self.assertEqual(len(s2_rules), 3)

    def test_host_mac_format(self):
        self.assertEqual(host_mac(1), "00:00:00:00:00:01")
        self.assertEqual(host_mac(254), "00:00:00:00:00:fe")
        self.assertEqual(host_mac(256), "00:00:00:00:01:00")
        with self.assertRaises(ValueError):
            host_mac(0)


class LinkSpecTest(unittest.TestCase):
    def test_100mbps(self):
        spec = link_spec_for_mininet(Link("h1", "s1", 100_000_000, 1))
        self.assertEqual(spec, {"bw": 100.0, "delay": "1ms", "use_htb": True})

    def test_10mbps(self):
        spec = link_spec_for_mininet(Link("s2", "s4", 10_000_000, 5))
        self.assertEqual(spec, {"bw": 10.0, "delay": "5ms", "use_htb": True})

    def test_accepts_port_binding(self):
        plan = build_route_plan(load_topology(DIAMOND))
        b = plan.port_bindings[4]  # s2-eth2 -> s4, 10 Mbps
        self.assertEqual(link_spec_for_mininet(b), {"bw": 10.0, "delay": "5ms", "use_htb": True})


class NamingAndIsolationTest(unittest.TestCase):
    def setUp(self):
        self.plan = build_route_plan(load_topology(DIAMOND))

    def test_canonical_link_interfaces(self):
        got = [(b.link_id, b.interface_name) for b in canonical_link_interfaces(self.plan)]
        self.assertEqual(
            got,
            [
                ("h1-s1", "s1-eth1"),
                ("h2-s4", "s4-eth1"),
                ("s1-s2", "s1-eth2"),
                ("s1-s3", "s1-eth3"),
                ("s2-s4", "s2-eth2"),
                ("s3-s4", "s3-eth2"),
            ],
        )

    def test_owned_interfaces_and_conflicts(self):
        owned = owned_interface_names(self.plan)
        self.assertIn("h1-eth0", owned)
        self.assertIn("s4-eth3", owned)
        self.assertEqual(find_name_conflicts(self.plan, [], ["lo", "eth0", "ovs-system"]), ())
        self.assertEqual(find_name_conflicts(self.plan, ["s2"], ["s1-eth1", "eth0"]), ("s1-eth1", "s2"))

    def test_isolation(self):
        validate_plan_isolation(self.plan, "127.0.0.1")
        with self.assertRaises(ValueError):
            validate_plan_isolation(self.plan, "192.168.1.10")
        with self.assertRaises(ValueError):
            validate_plan_isolation(self.plan, "localhost")

    def test_controller_command_and_env(self):
        argv = build_controller_command(["/venv/bin/osken-manager"])
        self.assertEqual(
            argv,
            ["/venv/bin/osken-manager", "--ofp-listen-host", "127.0.0.1",
             "--ofp-tcp-listen-port", "6653", "mapleleaf.controller"],
        )
        argv = build_controller_command(
            ["/usr/bin/python3", "/repo/scripts/osken_launcher.py"], "127.0.0.1", 6653
        )
        self.assertEqual(
            argv,
            ["/usr/bin/python3", "/repo/scripts/osken_launcher.py",
             "--ofp-listen-host", "127.0.0.1",
             "--ofp-tcp-listen-port", "6653", "mapleleaf.controller"],
        )
        env = build_controller_env(
            {"PATH": "/bin", "PYTHONPATH": "/x"},
            plan_path="/t/plan.json", events_path="/t/ev.jsonl", ready_path="/t/ready.json",
            repo_root="/repo",
        )
        self.assertEqual(env["MAPLELEAF_CONTROLLER_PLAN"], "/t/plan.json")
        self.assertEqual(env["MAPLELEAF_CONTROLLER_EVENTS"], "/t/ev.jsonl")
        self.assertEqual(env["MAPLELEAF_CONTROLLER_READY"], "/t/ready.json")
        self.assertEqual(env["PYTHONPATH"], "/repo" + os.pathsep + "/x")
        self.assertEqual(env["PATH"], "/bin")

    def test_controller_launcher_resolution(self):
        # os-ken >= 4.0: no osken-manager binary -> in-repo launcher via python.
        launcher = resolve_controller_launcher(
            None, python_bin="/venv/bin/python3", launcher_path="/repo/scripts/osken_launcher.py"
        )
        self.assertEqual(launcher, ["/venv/bin/python3", "/repo/scripts/osken_launcher.py"])
        # Legacy os-ken: osken-manager binary is preferred when it exists.
        launcher = resolve_controller_launcher(
            "/venv/bin/osken-manager", python_bin="/venv/bin/python3"
        )
        self.assertEqual(launcher, ["/venv/bin/osken-manager"])
        self.assertEqual(resolve_osken_bin("/opt/osken-manager"), "/opt/osken-manager")

    def test_smoke_topology_plan(self):
        plan = build_route_plan(smoke_test_topology())
        self.assertEqual(dict(plan.switch_dpids), {"s1": 1})
        self.assertEqual(
            plan.flow_rules,
            (
                _rule("s1", 1, 1, H2_MAC, H2_IP, 2, "h1", "h2"),
                _rule("s1", 1, 2, H1_MAC, H1_IP, 1, "h2", "h1"),
            ),
        )
        # table-miss + (IPv4 + ARP) x 2 rules
        self.assertEqual(BaselineRuleEngine(plan).expected_flow_mod_count(1), 5)


class ParserTest(unittest.TestCase):
    def test_sysfs_counters(self):
        raw = {"tx_bytes": "1200\n", "rx_bytes": "34\n", "tx_packets": "10\n",
               "rx_packets": "1\n", "tx_dropped": "0\n", "rx_dropped": "2\n"}
        self.assertEqual(
            parse_sysfs_counters(raw),
            {"tx_bytes": 1200, "rx_bytes": 34, "tx_packets": 10,
             "rx_packets": 1, "tx_dropped": 0, "rx_dropped": 2},
        )
        with self.assertRaises(ValueError):
            parse_sysfs_counters({k: v for k, v in raw.items() if k != "rx_dropped"})
        with self.assertRaises(ValueError):
            parse_sysfs_counters(dict(raw, tx_bytes="-1"))

    def test_ping_iputils(self):
        text = (
            "PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data.\n"
            "64 bytes from 10.10.0.2: icmp_seq=1 ttl=64 time=2.31 ms\n\n"
            "--- 10.10.0.2 ping statistics ---\n"
            "3 packets transmitted, 3 received, 0% packet loss, time 2003ms\n"
            "rtt min/avg/max/mdev = 2.105/2.234/2.310/0.091 ms\n"
        )
        s = parse_ping_output(text)
        self.assertEqual((s.transmitted, s.received, s.loss_pct), (3, 3, 0.0))
        self.assertEqual((s.rtt_min_ms, s.rtt_avg_ms, s.rtt_max_ms), (2.105, 2.234, 2.31))

    def test_ping_total_loss_with_errors(self):
        text = "3 packets transmitted, 0 received, +3 errors, 100% packet loss, time 2040ms\n"
        s = parse_ping_output(text)
        self.assertEqual((s.transmitted, s.received, s.loss_pct, s.rtt_avg_ms), (3, 0, 100.0, None))

    def test_ping_busybox(self):
        text = ("3 packets transmitted, 3 packets received, 0% packet loss\n"
                "round-trip min/avg/max = 0.1/0.2/0.3 ms\n")
        s = parse_ping_output(text)
        self.assertEqual((s.received, s.rtt_avg_ms), (3, 0.2))

    def test_ping_garbage(self):
        with self.assertRaises(ValueError):
            parse_ping_output("connect: Network is unreachable\n")

    def test_ovs_list_br(self):
        self.assertEqual(parse_ovs_list_br("s2\ns1\n\n"), ("s1", "s2"))
        self.assertEqual(parse_ovs_list_br(""), ())

    def test_teardown_hygiene(self):
        clean = check_teardown_hygiene(["s1", "s2"], ["s1-eth1"], ["br-other"], ["lo", "eth0"])
        self.assertEqual(clean, TeardownReport(True, (), (), ()))
        dirty = check_teardown_hygiene(
            ["s1", "s2"], ["s1-eth1", "h1-eth0"], ["s2", "br-other"], ["s1-eth1", "s1", "eth0"]
        )
        self.assertFalse(dirty.clean)
        self.assertEqual(dirty.leftover_bridges, ("s2",))
        self.assertEqual(dirty.leftover_interfaces, ("s1", "s1-eth1"))
        errored = check_teardown_hygiene(["s1"], [], [], [], ["boom"])
        self.assertFalse(errored.clean)
        self.assertEqual(errored.errors, ("boom",))


class _FakeNet:
    def __init__(self):
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1


class _FakeProc:
    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class FakeBackendTest(unittest.TestCase):
    """Exercises MininetBackend logic with fakes; no live emulation runs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sysfs = Path(self.tmp.name) / "net"
        self.sysfs.mkdir()
        self.plan = build_route_plan(load_topology(DIAMOND))
        self.bridges = set()
        self.commands = []

        def runner(argv, timeout):
            self.commands.append(list(argv))
            if argv[:2] == ["ovs-vsctl", "list-br"]:
                return 0, "\n".join(sorted(self.bridges)) + "\n", ""
            if argv[:3] == ["ovs-vsctl", "--if-exists", "del-br"]:
                self.bridges.discard(argv[3])
                return 0, "", ""
            if argv[:3] == ["ip", "link", "delete"]:
                (self.sysfs / argv[3]).rmdir()
                return 0, "", ""
            return 1, "", "unexpected"

        def popen_factory(host_id, command):
            return subprocess.Popen(
                list(command), stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

        self.backend = MininetBackend(
            sysfs_net_root=self.sysfs, command_runner=runner, popen_factory=popen_factory
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _pretend_started(self):
        b = self.backend
        b._active = True
        b.plan = self.plan
        b.net = _FakeNet()
        b.controller_process = _FakeProc()
        b._owned_bridges = tuple(sorted(self.plan.switch_dpids))
        b._owned_interfaces = owned_interface_names(self.plan)
        self.bridges.update(b._owned_bridges)
        return b.net, b.controller_process

    def test_protocol_conformance(self):
        self.assertIsInstance(self.backend, EmulationBackend)

    def test_stop_before_start_is_clean_noop(self):
        self.assertEqual(self.backend.stop(), TeardownReport(True, (), (), ()))
        self.assertEqual(self.commands, [])

    def test_stop_cleans_and_is_idempotent(self):
        net, ctl = self._pretend_started()
        (self.sysfs / "s1-eth1").mkdir()  # leaked interface to be deleted
        (self.sysfs / "eth0").mkdir()  # physical NIC must be left alone
        report = self.backend.stop()
        self.assertTrue(report.clean, report)
        self.assertEqual(net.stop_calls, 1)
        self.assertTrue(ctl.terminated)
        self.assertEqual(self.bridges, set())
        self.assertIn(["ip", "link", "delete", "s1-eth1"], self.commands)
        self.assertNotIn(["ip", "link", "delete", "eth0"], self.commands)
        self.assertTrue((self.sysfs / "eth0").exists())
        n = len(self.commands)
        self.assertEqual(self.backend.stop(), report)
        self.assertEqual(net.stop_calls, 1)
        self.assertEqual(len(self.commands), n)

    def test_stop_reports_leftovers(self):
        self._pretend_started()

        def stubborn(argv, timeout):
            if argv[:2] == ["ovs-vsctl", "list-br"]:
                return 0, "s3\n", ""
            return 0, "", ""

        self.backend._run = stubborn
        report = self.backend.stop()
        self.assertFalse(report.clean)
        self.assertEqual(report.leftover_bridges, ("s3",))

    def test_stop_records_net_stop_failure(self):
        net, _ = self._pretend_started()

        def boom():
            raise RuntimeError("mininet exploded")

        net.stop = boom
        report = self.backend.stop()
        self.assertFalse(report.clean)
        self.assertTrue(any("mininet exploded" in e for e in report.errors))
        self.assertEqual(self.bridges, set())  # bridges still removed

    def test_read_link_counters(self):
        self._pretend_started()
        for i, b in enumerate(canonical_link_interfaces(self.plan)):
            d = self.sysfs / b.interface_name / "statistics"
            d.mkdir(parents=True)
            for j, name in enumerate(("tx_bytes", "rx_bytes", "tx_packets",
                                      "rx_packets", "tx_dropped", "rx_dropped")):
                (d / name).write_text(f"{i * 100 + j}\n")
        samples = self.backend.read_link_counters(2.5)
        self.assertEqual([s.link_id for s in samples],
                         ["h1-s1", "h2-s4", "s1-s2", "s1-s3", "s2-s4", "s3-s4"])
        s = samples[4]
        self.assertEqual((s.interface_name, s.capacity_bps, s.elapsed_s), ("s2-eth2", 10_000_000, 2.5))
        self.assertEqual((s.tx_bytes, s.rx_dropped), (400, 405))
        self.assertEqual(read_sysfs_counters("s2-eth2", self.sysfs)["tx_packets"], 402)

    def test_host_command_and_process(self):
        self._pretend_started()
        res = self.backend.run_host_command("h1", [sys.executable, "-c", "print('hi')"], timeout_s=30)
        self.assertEqual((res.host_id, res.returncode, res.stdout.strip()), ("h1", 0, "hi"))
        self.assertLessEqual(res.started_s, res.ended_s)
        slow = self.backend.run_host_command(
            "h1", [sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=0.2
        )
        self.assertNotEqual(slow.returncode, 0)
        self.assertIn("timed out", slow.stderr)
        proc = self.backend.start_host_process("h2", [sys.executable, "-c", "import time; time.sleep(30)"])
        self.assertIsInstance(proc, PopenManagedProcess)
        self.backend.stop()  # must terminate tracked host processes
        self.assertIsNotNone(proc.poll())

    def test_start_rejects_non_loopback_controller(self):
        with self.assertRaises(ValueError):
            self.backend.start(
                self.plan,
                controller_events_path=Path(self.tmp.name) / "ev.jsonl",
                controller_ready_path=Path(self.tmp.name) / "ready.json",
                controller_host="10.0.0.5",
            )
        self.assertEqual(self.commands, [])

    def test_wait_for_switches_requires_start(self):
        with self.assertRaises(RuntimeError):
            self.backend.wait_for_switches(0.1)

    def test_wait_for_switches_reads_controller_events(self):
        from mapleleaf.controller import ControllerEventLog

        self._pretend_started()
        events = Path(self.tmp.name) / "events.jsonl"
        log = ControllerEventLog(events)
        log.emit("switch_connected", 1, "s1")  # stale event before start offset
        self.backend._events_path = events
        self.backend._events_offset = events.stat().st_size
        for dpid in (1, 2, 3):
            log.emit("switch_connected", dpid, None)
            log.emit("barrier_reply", dpid, None)
        with self.assertRaisesRegex(TimeoutError, r"\[4\]"):
            self.backend.wait_for_switches(0.05)
        log.emit("switch_connected", 4, "s4")
        log.emit("barrier_reply", 4, "s4")
        self.assertEqual(self.backend.wait_for_switches(1.0), (1, 2, 3, 4))
        self.backend.controller_process.returncode = 1
        self.backend._events_offset = events.stat().st_size
        with self.assertRaisesRegex(RuntimeError, "controller exited"):
            self.backend.wait_for_switches(1.0)
        self.backend.stop()

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "would attempt live run as root")
    def test_smoke_test_fails_gracefully_without_root(self):
        result = self.backend.smoke_test(
            controller_events_path=Path(self.tmp.name) / "ev.jsonl",
            controller_ready_path=Path(self.tmp.name) / "ready.json",
        )
        self.assertFalse(result.passed)
        self.assertIn("PermissionError", result.detail)
        self.assertEqual(result.controller_connected_switches, ())
        self.assertTrue(result.teardown_clean)

    def test_module_does_not_import_mininet(self):
        self.assertNotIn("mininet", sys.modules)


if __name__ == "__main__":
    unittest.main()
