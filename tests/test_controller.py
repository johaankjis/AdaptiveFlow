"""Offline tests for mapleleaf.controller.

Standard library only.  OS-Ken is never required: the OS-Ken application is
exercised against an in-memory *stub* of the ``os_ken`` package, which checks
the flow-mod logic but is not a live OpenFlow session.
"""

import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import mapleleaf.controller as controller
from mapleleaf.controller import (
    BaselineRuleEngine,
    ControllerEventLog,
    ControllerPlanError,
    append_controller_event,
    build_ready_payload,
    make_controller_event,
    parse_proc_net_tcp_listeners,
    read_controller_events,
    read_ready_marker,
    summarize_controller_events,
    table_miss_drop_spec,
    write_ready_marker,
)
from mapleleaf.emulation_contracts import (
    ENV_CONTROLLER_EVENTS,
    ENV_CONTROLLER_PLAN,
    ENV_CONTROLLER_READY,
    ControllerEvent,
    RoutePlan,
)
from mapleleaf.mininet_adapter import build_route_plan
from mapleleaf.topology import load_topology

DIAMOND = Path(__file__).resolve().parents[1] / "scenarios" / "diamond-v1.json"
CONTROLLER_FILE = Path(controller.__file__)


def _plan():
    return build_route_plan(load_topology(DIAMOND))


def _mutate(plan, **changes):
    data = plan.to_dict()
    for key, fn in changes.items():
        fn(data[key])
    return RoutePlan.from_dict(data)


class RuleEngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.plan = _plan()
        self.plan_path = Path(self.tmp.name) / "plan.json"
        self.plan_path.write_text(json.dumps(self.plan.to_dict()))

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_from_path_and_env(self):
        e1 = BaselineRuleEngine.from_path(self.plan_path)
        e2 = BaselineRuleEngine.from_env({ENV_CONTROLLER_PLAN: str(self.plan_path)})
        self.assertEqual(e1.plan.to_dict(), self.plan.to_dict())
        self.assertEqual(e2.dpids(), (1, 2, 3, 4))
        with self.assertRaises(ControllerPlanError):
            BaselineRuleEngine.from_env({})

    def test_dpid_lookup_and_grouping(self):
        e = BaselineRuleEngine(self.plan)
        self.assertEqual(e.dpids(), (1, 2, 3, 4))
        self.assertEqual(e.switch_id_for_dpid(4), "s4")
        self.assertIsNone(e.switch_id_for_dpid(99))
        self.assertFalse(e.has_dpid(99))
        self.assertEqual([len(e.rules_for_dpid(d)) for d in e.dpids()], [2, 2, 0, 2])
        self.assertTrue(all(r.switch_id == "s2" for r in e.rules_for_dpid(2)))
        self.assertEqual(e.rule_count, 6)

    def test_flow_specs_s1(self):
        specs = BaselineRuleEngine(self.plan).flow_specs_for_dpid(1)
        self.assertEqual(specs[0], table_miss_drop_spec())
        self.assertEqual(
            [(s["kind"], s["priority"], s["match"], s["actions"]) for s in specs[1:]],
            [
                ("ipv4_unicast", 100,
                 {"in_port": 1, "eth_type": 0x0800, "eth_dst": "00:00:00:00:00:02", "ipv4_dst": "10.10.0.2"},
                 [{"type": "output", "port": 2}]),
                ("arp_unicast", 100,
                 {"in_port": 1, "eth_type": 0x0806, "eth_dst": "00:00:00:00:00:02"},
                 [{"type": "output", "port": 2}]),
                ("ipv4_unicast", 100,
                 {"in_port": 2, "eth_type": 0x0800, "eth_dst": "00:00:00:00:00:01", "ipv4_dst": "10.10.0.1"},
                 [{"type": "output", "port": 1}]),
                ("arp_unicast", 100,
                 {"in_port": 2, "eth_type": 0x0806, "eth_dst": "00:00:00:00:00:01"},
                 [{"type": "output", "port": 1}]),
            ],
        )

    def test_table_miss_never_floods(self):
        e = BaselineRuleEngine(self.plan)
        miss = table_miss_drop_spec()
        self.assertEqual((miss["priority"], miss["match"], miss["actions"]), (0, {}, []))
        # Unused s3 and unknown DPIDs get only the drop rule.
        self.assertEqual(e.flow_specs_for_dpid(3), [miss])
        self.assertEqual(e.flow_specs_for_dpid(77), [miss])
        for dpid in e.dpids():
            for spec in e.flow_specs_for_dpid(dpid):
                for action in spec["actions"]:
                    self.assertEqual(action["type"], "output")
                    self.assertIsInstance(action["port"], int)
                    self.assertGreater(action["port"], 0)  # no FLOOD/ALL/CONTROLLER
                if spec["priority"] > 0:
                    self.assertIn("in_port", spec["match"])
                    self.assertIn("eth_dst", spec["match"])

    def test_validation_rejects_bad_dpid(self):
        def bad(rules):
            rules[0]["dpid"] = 9
        with self.assertRaisesRegex(ControllerPlanError, "dpid"):
            BaselineRuleEngine(_mutate(self.plan, flow_rules=bad))

    def test_validation_rejects_unbound_port(self):
        def bad(rules):
            rules[0]["out_port"] = 42
        with self.assertRaisesRegex(ControllerPlanError, "not a bound port"):
            BaselineRuleEngine(_mutate(self.plan, flow_rules=bad))

    def test_validation_rejects_wrong_mac_and_ip(self):
        def bad_mac(rules):
            rules[0]["eth_dst"] = "00:00:00:00:00:09"
        with self.assertRaisesRegex(ControllerPlanError, "eth_dst"):
            BaselineRuleEngine(_mutate(self.plan, flow_rules=bad_mac))

        def bad_ip(rules):
            rules[0]["ipv4_dst"] = "10.10.0.99"
        with self.assertRaisesRegex(ControllerPlanError, "ipv4_dst"):
            BaselineRuleEngine(_mutate(self.plan, flow_rules=bad_ip))

        def bad_host_mac(hosts):
            hosts["h1"]["mac"] = "ZZ:00:00:00:00:01"
        with self.assertRaisesRegex(ControllerPlanError, "MAC"):
            BaselineRuleEngine(_mutate(self.plan, hosts=bad_host_mac))

    def test_validation_rejects_conflicting_rules(self):
        def dup(rules):
            clone = dict(rules[0])
            clone["out_port"] = 3
            rules.append(clone)
        with self.assertRaisesRegex(ControllerPlanError, "conflicting"):
            BaselineRuleEngine(_mutate(self.plan, flow_rules=dup))

    def test_validation_rejects_hairpin_and_binding_dpid(self):
        def hairpin(rules):
            rules[0]["out_port"] = rules[0]["in_port"]
        with self.assertRaises(ControllerPlanError):
            BaselineRuleEngine(_mutate(self.plan, flow_rules=hairpin))

        def bad_binding(bindings):
            bindings[0]["dpid"] = 3
        with self.assertRaises(ControllerPlanError):
            BaselineRuleEngine(_mutate(self.plan, port_bindings=bad_binding))


class EventIpcTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_jsonl_append_and_read(self):
        path = self.dir / "events.jsonl"
        log = ControllerEventLog(path, clock=lambda: 100.0, monotonic=lambda: 5.0)
        log.emit("switch_connected", 1, "s1", {"known": True})
        log.emit("flow_mod_install", 1, "s1", {"priority": 0})
        lines = path.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        first = json.loads(lines[0])
        self.assertEqual(
            first,
            {"timestamp_s": 100.0, "monotonic_s": 5.0, "event_type": "switch_connected",
             "dpid": 1, "switch_id": "s1", "detail": {"known": True}},
        )
        events, offset = read_controller_events(path)
        self.assertEqual([e.event_type for e in events], ["switch_connected", "flow_mod_install"])
        self.assertEqual(offset, path.stat().st_size)
        # Partial trailing line is not consumed until completed.
        with open(path, "a") as fh:
            fh.write('{"partial": ')
        more, offset2 = read_controller_events(path, offset)
        self.assertEqual((more, offset2), ([], offset))
        self.assertEqual(read_controller_events(self.dir / "missing.jsonl"), ([], 0))

    def test_append_round_trips_contract_event(self):
        path = self.dir / "e.jsonl"
        ev = make_controller_event("barrier_reply", 4, "s4", {"installed": True},
                                   clock=lambda: 1.5, monotonic=lambda: 2.5)
        append_controller_event(path, ev)
        self.assertEqual(read_controller_events(path)[0], [ev])

    def test_null_log_path_is_noop(self):
        ev = ControllerEventLog(None).emit("controller_ready", 0, None)
        self.assertIsInstance(ev, ControllerEvent)

    def test_summary(self):
        ev = lambda t, d: make_controller_event(t, d, None)  # noqa: E731
        s = summarize_controller_events([
            ev("controller_ready", 0),
            ev("switch_connected", 1), ev("flow_mod_install", 1), ev("flow_mod_install", 1),
            ev("barrier_reply", 1),
            ev("switch_connected", 2), ev("flow_mod_install", 2),
            ev("switch_unknown", 9),
            ev("switch_connected", 3), ev("barrier_reply", 3), ev("switch_disconnected", 3),
        ])
        self.assertTrue(s.ready)
        self.assertEqual(s.connected_dpids, (1, 2))
        self.assertEqual(s.confirmed_dpids, (1,))
        self.assertEqual(s.unknown_dpids, (9,))
        self.assertEqual(dict(s.flow_mods_by_dpid), {1: 2, 2: 1})
        self.assertEqual(s.total_flow_mods, 3)

    def test_ready_marker(self):
        engine = BaselineRuleEngine(_plan())
        payload = build_ready_payload(engine, controller_host="127.0.0.1", controller_port=6653,
                                      listen_verified=True, pid=42, clock=lambda: 7.0)
        path = self.dir / "sub" / "ready.json"
        self.assertIsNone(read_ready_marker(path))
        write_ready_marker(path, payload)
        got = read_ready_marker(path)
        self.assertEqual(got["dpids"], [1, 2, 3, 4])
        self.assertEqual(got["rule_count"], 6)
        self.assertEqual(got["controller_host"], "127.0.0.1")
        self.assertEqual(got["controller_port"], 6653)
        self.assertEqual(got["pid"], 42)
        self.assertTrue(got["listen_verified"])
        self.assertEqual(sorted(os.listdir(path.parent)), ["ready.json"])  # no temp left

    def test_proc_net_tcp_parser(self):
        text = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
            "   0: 0100007F:19FD 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0\n"
            "   1: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0\n"
            "   2: 0100007F:19FD 0100007F:A000 01 00000000:00000000 00:00000000 00000000     0\n"
        )
        self.assertEqual(
            parse_proc_net_tcp_listeners(text), {("127.0.0.1", 6653), ("0.0.0.0", 22)}
        )
        tcp = self.dir / "tcp"
        tcp.write_text(text)
        self.assertTrue(controller.is_listening("127.0.0.1", 6653, tcp))
        self.assertFalse(controller.is_listening("127.0.0.1", 6654, tcp))
        self.assertFalse(controller.is_listening("127.0.0.1", 6653, self.dir / "nope"))


def _load_controller_copy(name, extra_modules):
    """Import controller.py fresh under ``name`` with sys.modules patched."""
    with mock.patch.dict(sys.modules, extra_modules):
        spec = importlib.util.spec_from_file_location(name, CONTROLLER_FILE)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # dataclasses need the module registered
        spec.loader.exec_module(module)
    return module


_OSKEN_NAMES = (
    "os_ken", "os_ken.base", "os_ken.base.app_manager", "os_ken.controller",
    "os_ken.controller.ofp_event", "os_ken.controller.handler", "os_ken.lib",
    "os_ken.lib.hub", "os_ken.ofproto", "os_ken.ofproto.ofproto_v1_3", "os_ken.cfg",
)


class OfflineImportTest(unittest.TestCase):
    def test_import_without_os_ken(self):
        blocked = {name: None for name in _OSKEN_NAMES}
        mod = _load_controller_copy("mapleleaf._controller_offline_probe", blocked)
        self.assertFalse(mod.OSKEN_AVAILABLE)
        self.assertRegex(mod.OSKEN_IMPORT_ERROR, r"(ModuleNotFound|Import)Error")
        self.assertFalse(hasattr(mod, "BaselineOpenFlow13Controller"))
        self.assertNotIn("BaselineOpenFlow13Controller", mod.__all__)
        # The pure engine still works.
        self.assertEqual(mod.BaselineRuleEngine(_plan()).dpids(), (1, 2, 3, 4))


# ---------------------------------------------------------------------------
# Stub os_ken package (NOT real OS-Ken): enough surface to drive the app.
# ---------------------------------------------------------------------------


def _build_osken_stub():
    m = {name: types.ModuleType(name) for name in _OSKEN_NAMES}

    class OSKenApp:
        def __init__(self, *args, **kwargs):
            self.started = False

        def start(self):
            self.started = True
            return None

    m["os_ken.base.app_manager"].OSKenApp = OSKenApp
    m["os_ken.base"].app_manager = m["os_ken.base.app_manager"]

    ev_mod = m["os_ken.controller.ofp_event"]
    for cls in ("EventOFPSwitchFeatures", "EventOFPBarrierReply", "EventOFPStateChange"):
        setattr(ev_mod, cls, type(cls, (), {}))
    handler = m["os_ken.controller.handler"]
    handler.CONFIG_DISPATCHER, handler.MAIN_DISPATCHER, handler.DEAD_DISPATCHER = "config", "main", "dead"

    def set_ev_cls(ev_cls, dispatchers=None):
        def deco(fn):
            fn.stub_ev = (ev_cls, dispatchers)
            return fn
        return deco

    handler.set_ev_cls = set_ev_cls
    m["os_ken.controller"].ofp_event = ev_mod
    m["os_ken.controller"].handler = handler

    hub = m["os_ken.lib.hub"]
    hub.spawned = []
    hub.spawn = lambda fn, *a, **k: hub.spawned.append(fn)
    hub.sleep = lambda s: None
    m["os_ken.lib"].hub = hub

    of13 = m["os_ken.ofproto.ofproto_v1_3"]
    of13.OFP_VERSION = 4
    m["os_ken.ofproto"].ofproto_v1_3 = of13

    m["os_ken.cfg"].CONF = types.SimpleNamespace(ofp_listen_host="127.0.0.1", ofp_tcp_listen_port=6653)
    m["os_ken"].cfg = m["os_ken.cfg"]
    return m


class _Parser:
    @staticmethod
    def OFPMatch(**kw):
        return ("match", kw)

    @staticmethod
    def OFPActionOutput(port):
        return ("output", port)

    @staticmethod
    def OFPInstructionActions(kind, actions):
        return ("apply", kind, tuple(actions))

    @staticmethod
    def OFPFlowMod(**kw):
        return ("flow_mod", kw)

    @staticmethod
    def OFPBarrierRequest(dp):
        return ("barrier",)


class _Datapath:
    ofproto = types.SimpleNamespace(OFPIT_APPLY_ACTIONS=4, OFPFC_ADD=0)
    ofproto_parser = _Parser

    def __init__(self, dpid):
        self.id = dpid
        self.sent = []

    def send_msg(self, msg):
        self.sent.append(msg)


class StubOsKenAppTest(unittest.TestCase):
    """Drives BaselineOpenFlow13Controller against a stub os_ken (not live)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.plan_path = d / "plan.json"
        self.plan_path.write_text(json.dumps(_plan().to_dict()))
        self.events = d / "events.jsonl"
        self.ready = d / "ready.json"
        self.stub = _build_osken_stub()
        self.mod = _load_controller_copy("mapleleaf._controller_stub_probe", self.stub)
        env = {
            ENV_CONTROLLER_PLAN: str(self.plan_path),
            ENV_CONTROLLER_EVENTS: str(self.events),
            ENV_CONTROLLER_READY: str(self.ready),
        }
        with mock.patch.dict(os.environ, env):
            self.app = self.mod.BaselineOpenFlow13Controller()

    def tearDown(self):
        self.tmp.cleanup()

    def test_class_shape(self):
        self.assertTrue(self.mod.OSKEN_AVAILABLE)
        self.assertEqual(self.mod.BaselineOpenFlow13Controller.OFP_VERSIONS, [4])
        cls = self.mod.BaselineOpenFlow13Controller
        self.assertEqual(cls.switch_features_handler.stub_ev[1], "config")

    def test_switch_features_installs_rules(self):
        dp = _Datapath(1)
        ev = types.SimpleNamespace(msg=types.SimpleNamespace(datapath=dp))
        self.app.switch_features_handler(ev)
        flow_mods = [m[1] for m in dp.sent if m[0] == "flow_mod"]
        self.assertEqual(len(flow_mods), 5)
        self.assertEqual(dp.sent[-1], ("barrier",))
        miss = flow_mods[0]
        self.assertEqual((miss["priority"], miss["match"], miss["instructions"]), (0, ("match", {}), []))
        first = flow_mods[1]
        self.assertEqual(first["priority"], 100)
        self.assertEqual(
            first["match"],
            ("match", {"in_port": 1, "eth_type": 0x0800, "eth_dst": "00:00:00:00:00:02", "ipv4_dst": "10.10.0.2"}),
        )
        self.assertEqual(first["instructions"], [("apply", 4, (("output", 2),))])
        self.assertTrue(all(fm["idle_timeout"] == 0 and fm["hard_timeout"] == 0 for fm in flow_mods))

        events, _ = read_controller_events(self.events)
        types_ = [e.event_type for e in events]
        self.assertEqual(types_, ["switch_connected"] + ["flow_mod_install"] * 5)
        self.assertEqual(events[0].switch_id, "s1")

        self.app.barrier_reply_handler(ev)
        s = summarize_controller_events(read_controller_events(self.events)[0])
        self.assertEqual((s.connected_dpids, s.confirmed_dpids), ((1,), (1,)))

    def test_unknown_switch_gets_only_drop(self):
        dp = _Datapath(99)
        self.app.switch_features_handler(types.SimpleNamespace(msg=types.SimpleNamespace(datapath=dp)))
        flow_mods = [m[1] for m in dp.sent if m[0] == "flow_mod"]
        self.assertEqual(len(flow_mods), 1)
        self.assertEqual(flow_mods[0]["instructions"], [])
        events, _ = read_controller_events(self.events)
        self.assertEqual(events[0].event_type, "switch_unknown")

    def test_ready_marker_written_on_start(self):
        with mock.patch.object(self.mod, "is_listening", return_value=True):
            self.app.start()
            for fn in self.stub["os_ken.lib.hub"].spawned:
                fn()
        marker = read_ready_marker(self.ready)
        self.assertIsNotNone(marker)
        self.assertTrue(marker["listen_verified"])
        self.assertEqual(marker["controller_port"], 6653)
        events, _ = read_controller_events(self.events)
        self.assertEqual(events[-1].event_type, "controller_ready")

    def test_disconnect_event(self):
        ev = types.SimpleNamespace(state="dead", datapath=types.SimpleNamespace(id=2))
        self.app.state_change_handler(ev)
        events, _ = read_controller_events(self.events)
        self.assertEqual((events[0].event_type, events[0].switch_id), ("switch_disconnected", "s2"))


if __name__ == "__main__":
    unittest.main()
