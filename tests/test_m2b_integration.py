"""Cross-worker M2B offline integration tests.

Verifies the seams between:
- Worker 1: mapleleaf.mininet_adapter + mapleleaf.controller
- Worker 2: mapleleaf.metrics + mapleleaf.runner + schemas/summary-v1.schema.json
- Worker 3: scripts/verify_ubuntu_env.py + scripts/setup_ubuntu.sh + docs/ubuntu-m2b-runbook.md

All tests in this module are strictly OFFLINE (stdlib only, no root, no
Mininet, no Open vSwitch, no OS-Ken, no live emulation claims).
"""

from __future__ import annotations

import json
import shlex
import tempfile
import unittest
from pathlib import Path

import mapleleaf
from mapleleaf import controller, metrics, mininet_adapter, runner
from mapleleaf.emulation_contracts import (
    EmulationBackend,
    HostCommandResult,
    LinkCounterSample,
    RoutePlan,
    TeardownReport,
)
from mapleleaf.manifest import read_manifest, validate_manifest
from mapleleaf.topology import load_topology

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAMOND_PATH = REPO_ROOT / "scenarios" / "diamond-v1.json"
RUNBOOK_PATH = REPO_ROOT / "docs" / "ubuntu-m2b-runbook.md"
SAMPLE_COMMIT = "081fba08f91700145f7ee973280ca4ba9d359697"


class _StepClock:
    def __init__(self, start: float = 500.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class _StepSleeper:
    def __init__(self, clock: _StepClock, jitter_s: float = 0.0) -> None:
        self.clock = clock
        self.jitter_s = jitter_s

    def __call__(self, seconds: float) -> None:
        self.clock.now += max(0.0, seconds) + self.jitter_s


class _RecordingProc:
    def __init__(self, host_id: str, command: tuple[str, ...], stdout: str) -> None:
        self.host_id = host_id
        self.command = command
        self.stdout = stdout
        self.terminated = False

    def wait(self, timeout_s: float | None = None) -> HostCommandResult:
        return HostCommandResult(
            host_id=self.host_id,
            command=self.command,
            returncode=0,
            stdout=self.stdout,
            stderr="",
            started_s=0.0,
            ended_s=0.0,
        )

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True


class _CrossWorkerFakeBackend:
    """Fake backend emitting real Worker 1 controller events and tracking command order."""

    def __init__(self, clock: _StepClock, t0_epoch: float = 1700000000.0) -> None:
        self.clock = clock
        self.t0_epoch = t0_epoch
        self.plan: RoutePlan | None = None
        self.started_commands: list[tuple[float, str, tuple[str, ...]]] = []
        self.stop_count = 0

    def start(
        self,
        plan: RoutePlan,
        *,
        controller_events_path: Path,
        controller_ready_path: Path,
        controller_host: str = "127.0.0.1",
        controller_port: int = 6653,
    ) -> None:
        self.plan = plan
        # Emit real Worker 1 controller events using Worker 1's BaselineRuleEngine
        # and ControllerEventLog so Worker 2's parser is tested against the exact schema.
        engine = controller.BaselineRuleEngine(plan)
        log = controller.ControllerEventLog(
            controller_events_path,
            clock=lambda: self.t0_epoch,
            monotonic=self.clock,
        )
        payload = controller.build_ready_payload(
            engine,
            controller_host=controller_host,
            controller_port=controller_port,
            listen_verified=True,
        )
        log.emit(controller.EVENT_CONTROLLER_READY, 0, None, payload)
        controller.write_ready_marker(controller_ready_path, payload)
        for dpid in engine.dpids():
            sw = engine.switch_id_for_dpid(dpid)
            specs = engine.flow_specs_for_dpid(dpid)
            log.emit(
                controller.EVENT_SWITCH_CONNECTED,
                dpid,
                sw,
                {"known": True, "flow_mods_planned": len(specs)},
            )
            for spec in specs:
                log.emit(
                    controller.EVENT_FLOW_MOD_INSTALL,
                    dpid,
                    sw,
                    {"kind": spec["kind"], "priority": spec["priority"]},
                )
            log.emit(controller.EVENT_BARRIER_REPLY, dpid, sw, {"installed": True})
        self.clock.now += 0.25

    def wait_for_switches(self, timeout_s: float = 15.0) -> tuple[int, ...]:
        assert self.plan is not None
        return tuple(sorted(self.plan.switch_dpids.values()))

    def run_host_command(self, host_id, command, *, timeout_s=None):
        return HostCommandResult(host_id, tuple(command), 0, "", "", 0.0, 0.0)

    def start_host_process(self, host_id: str, command):
        cmd = tuple(command)
        self.started_commands.append((self.clock.now, host_id, cmd))
        if cmd[0] == "ping":
            interval = float(cmd[cmd.index("-i") + 1])
            dst_ip = cmd[-1]
            lines = [f"PING {dst_ip} 56(84) bytes of data."]
            for i in range(1, 121):
                stamp = self.t0_epoch + i * interval
                lines.append(
                    f"[{stamp:.6f}] 64 bytes from {dst_ip}: icmp_seq={i} ttl=64 time=12.4 ms"
                )
            lines.append("120 packets transmitted, 120 received, 0% packet loss")
            return _RecordingProc(host_id, cmd, "\n".join(lines) + "\n")
        if cmd[0] == "iperf3" and "-c" in cmd:
            rate = int(cmd[cmd.index("-b") + 1])
            dur = int(cmd[cmd.index("-t") + 1])
            pkt = int(cmd[cmd.index("-l") + 1])
            pkts = rate * dur // (8 * pkt)
            # Deliver full rate in uncongested (< 2.5 Mbps/flow), cap at 2.4 Mbps/flow in congested.
            achieved = rate if rate < 2_500_000 else 2_400_000
            lost_pct = 0.0 if achieved == rate else (rate - achieved) / rate * 100.0
            rx_pkts = int(pkts * (100.0 - lost_pct) / 100.0)
            payload = {
                "start": {"test_start": {"protocol": "UDP", "duration": dur, "target_bitrate": rate}},
                "end": {
                    "sum_sent": {"bits_per_second": float(rate), "bytes": rate * dur // 8, "packets": pkts, "seconds": float(dur)},
                    "sum_received": {
                        "bits_per_second": float(achieved),
                        "bytes": achieved * dur // 8,
                        "packets": rx_pkts,
                        "seconds": float(dur),
                        "jitter_ms": 0.25,
                        "lost_percent": lost_pct,
                    },
                },
            }
            return _RecordingProc(host_id, cmd, json.dumps(payload))
        return _RecordingProc(host_id, cmd, "")

    def read_link_counters(self, elapsed_s: float) -> tuple[LinkCounterSample, ...]:
        assert self.plan is not None
        route = self.plan.routes["h1->h2"]
        route_links = {f"{min(a, b)}-{max(a, b)}" for a, b in zip(route, route[1:])}
        samples = []
        for b in mininet_adapter.canonical_link_interfaces(self.plan):
            on_route = b.link_id in route_links
            # Integrate realistic bytes across uncongested (10-30s) and congested (40-60s).
            tx_bytes = 0
            if on_route:
                if elapsed_s > 10.0:
                    tx_bytes += int(min(elapsed_s, 30.0) - 10.0) * 750_000  # 6 Mbps
                if elapsed_s > 40.0:
                    tx_bytes += int(min(elapsed_s, 60.0) - 40.0) * 1_200_000  # 9.6 Mbps
            samples.append(
                LinkCounterSample(
                    elapsed_s=elapsed_s,
                    link_id=b.link_id,
                    endpoints=b.link_endpoints,
                    interface_name=b.interface_name,
                    capacity_bps=b.capacity_bps,
                    tx_bytes=tx_bytes,
                    rx_bytes=0,
                    tx_packets=tx_bytes // 1024,
                    rx_packets=0,
                    tx_dropped=0,
                    rx_dropped=0,
                )
            )
        return tuple(samples)

    def stop(self) -> TeardownReport:
        self.stop_count += 1
        return TeardownReport(clean=True, leftover_bridges=(), leftover_interfaces=())

    def smoke_test(self, *, controller_events_path, controller_ready_path):
        raise NotImplementedError


class M2BCrossWorkerIntegrationTest(unittest.TestCase):
    def test_top_level_exports_and_protocol_conformance(self):
        for symbol in (
            "EmulationBackend",
            "RoutePlan",
            "SmokeTestResult",
            "TeardownReport",
            "build_route_plan",
            "compare_summaries",
            "run_experiment",
            "run_smoke_test",
        ):
            self.assertTrue(hasattr(mapleleaf, symbol), f"missing export {symbol}")
        self.assertIsInstance(mininet_adapter.MininetBackend(), EmulationBackend)

    def test_controller_command_uses_verified_ofp_listen_host_flag(self):
        cmd = mininet_adapter.build_controller_command(
            ["/opt/venv/bin/python3", "/repo/scripts/osken_launcher.py"],
            "127.0.0.1",
            6653,
        )
        self.assertIn("--ofp-listen-host", cmd)
        self.assertNotIn("--ofp-tcp-listen-host", cmd)
        self.assertIn("--ofp-tcp-listen-port", cmd)
        self.assertEqual(cmd[-1], "mapleleaf.controller")

    def test_ping_d_timestamps_are_captured_on_real_ubuntu_format(self):
        base = 1700000000.0
        lines = [
            "PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data.",
            f"[{base + 12.5:.6f}] 64 bytes from 10.10.0.2: icmp_seq=1 ttl=64 time=11.2 ms",
            f"[{base + 45.0:.6f}] 64 bytes from 10.10.0.2: icmp_seq=2 ttl=64 time=28.7 ms",
            "2 packets transmitted, 2 received, 0% packet loss, time 32500ms",
        ]
        parsed = metrics.parse_ping_output(
            "\n".join(lines),
            phase_windows=[
                {"phase_id": "uncongested", "start_s": 10, "end_s": 30},
                {"phase_id": "congested", "start_s": 40, "end_s": 60},
            ],
            probe_interval_s=0.5,
            run_start_epoch_s=base,
        )
        self.assertAlmostEqual(parsed["samples"][0]["timestamp_s"], base + 12.5)
        self.assertAlmostEqual(parsed["samples"][1]["timestamp_s"], base + 45.0)
        # Even though icmp_seq is 1 and 2, epoch timestamps place them in separate phases.
        self.assertEqual(parsed["phases"]["uncongested"]["received"], 1)
        self.assertAlmostEqual(parsed["phases"]["uncongested"]["rtt_avg_ms"], 11.2)
        self.assertEqual(parsed["phases"]["congested"]["received"], 1)
        self.assertAlmostEqual(parsed["phases"]["congested"]["rtt_avg_ms"], 28.7)

    def test_link_utilization_handles_linux_sleep_jitter(self):
        samples = [
            LinkCounterSample(0.002, "s2-s4", ("s2", "s4"), "s2-eth2", 10_000_000, 0, 0, 0, 0, 0, 0),
            LinkCounterSample(10.004, "s2-s4", ("s2", "s4"), "s2-eth2", 10_000_000, 0, 0, 0, 0, 0, 0),
            LinkCounterSample(30.006, "s2-s4", ("s2", "s4"), "s2-eth2", 10_000_000, 15_000_000, 0, 0, 0, 0, 0),
        ]
        util = metrics.compute_link_utilization(
            samples, [{"phase_id": "uncongested", "start_s": 10, "end_s": 30}]
        )
        stats = util["uncongested"]["s2-s4"]
        self.assertEqual(stats["tx_bytes"], 15_000_000)
        self.assertAlmostEqual(stats["throughput_bps"], 6_000_000.0)
        self.assertAlmostEqual(stats["utilization_ratio"], 0.6)

    def test_worker1_worker2_end_to_end_pipeline_and_server_prepare_order(self):
        topo = load_topology(DIAMOND_PATH)
        plan = mininet_adapter.build_route_plan(topo)

        with tempfile.TemporaryDirectory() as tmp:
            run_a_dir = Path(tmp) / "run-a"
            run_b_dir = Path(tmp) / "run-b"

            clock_a = _StepClock()
            backend_a = _CrossWorkerFakeBackend(clock_a)
            res_a = runner.run_experiment(
                topology_path=str(DIAMOND_PATH),
                seed=42,
                experiment_id="m2b-conventional-baseline",
                run_id="m2b-run-001",
                trial_index=1,
                output_dir=str(run_a_dir),
                backend=backend_a,
                route_plan=plan,
                execution_mode="offline-dry-run",
                git_commit=SAMPLE_COMMIT,
                git_dirty=False,
                clock=clock_a,
                sleeper=_StepSleeper(clock_a, jitter_s=0.0005),
            )

            # Verify every iperf3 server starts strictly before its matching iperf3 client.
            first_server_by_port: dict[str, float] = {}
            first_client_by_port: dict[str, float] = {}
            for ts, host, cmd in backend_a.started_commands:
                if cmd[0] == "iperf3" and "-s" in cmd:
                    port = cmd[cmd.index("-p") + 1]
                    first_server_by_port.setdefault(port, ts)
                elif cmd[0] == "iperf3" and "-c" in cmd:
                    port = cmd[cmd.index("-p") + 1]
                    first_client_by_port.setdefault(port, ts)
            self.assertEqual(set(first_server_by_port), {"5001", "5002", "5003", "5004"})
            for port in first_server_by_port:
                self.assertLess(
                    first_server_by_port[port],
                    first_client_by_port[port],
                    f"iperf3 server on port {port} must start before client",
                )

            # Verify Worker 1 controller events were parsed cleanly by Worker 2.
            summary_a = res_a["summary"]
            metrics.validate_summary(summary_a)
            self.assertEqual(summary_a["controller"]["connected_switches"], 4)
            self.assertGreater(summary_a["controller"]["initial_rules_installed"], 0)
            self.assertEqual(summary_a["controller"]["mid_trial_rule_changes"], 0)
            self.assertTrue(summary_a["controller"]["static_route_retained"])
            self.assertTrue(summary_a["baseline_checks"]["uncongested_delivered"])
            self.assertTrue(summary_a["baseline_checks"]["congested_bottleneck_confirmed"])
            self.assertTrue(summary_a["baseline_checks"]["teardown_clean"])
            self.assertEqual(summary_a["phases"]["congested"]["links"]["s1-s3"]["tx_bytes"], 0)
            self.assertEqual(summary_a["phases"]["congested"]["links"]["s3-s4"]["tx_bytes"], 0)
            self.assertGreater(summary_a["phases"]["congested"]["links"]["s2-s4"]["tx_bytes"], 0)

            manifest_a = read_manifest(run_a_dir / "manifest.json")
            validate_manifest(manifest_a)
            self.assertEqual(manifest_a["provenance"]["runner"], "mapleleaf-runner:offline-dry-run")

            # Run a second matched trial and confirm compare_summaries succeeds.
            clock_b = _StepClock()
            backend_b = _CrossWorkerFakeBackend(clock_b)
            res_b = runner.run_experiment(
                topology_path=str(DIAMOND_PATH),
                seed=42,
                experiment_id="m2b-conventional-baseline",
                run_id="m2b-run-002",
                trial_index=2,
                output_dir=str(run_b_dir),
                backend=backend_b,
                route_plan=plan,
                execution_mode="offline-dry-run",
                git_commit=SAMPLE_COMMIT,
                git_dirty=False,
                clock=clock_b,
                sleeper=_StepSleeper(clock_b, jitter_s=0.0005),
            )
            comparison = metrics.compare_summaries(res_a["summary"], res_b["summary"])
            self.assertTrue(comparison["matches"])
            self.assertEqual(comparison["mismatches"], [])

    def test_runbook_cli_commands_parse_with_runner_arg_parser(self):
        parser = runner.build_arg_parser()
        # Verify the exact canonical invocations documented in docs/ubuntu-m2b-runbook.md.
        runbook_text = RUNBOOK_PATH.read_text(encoding="utf-8")
        self.assertIn("--mode live --smoke-test --output-dir artifacts/smoke", runbook_text)
        smoke_args = parser.parse_args(
            shlex.split("--mode live --smoke-test --output-dir artifacts/smoke")
        )
        self.assertEqual(smoke_args.mode, "live")
        self.assertTrue(smoke_args.smoke_test)

        trial_args = parser.parse_args(
            shlex.split(
                "--mode live --topology scenarios/diamond-v1.json --seed 42 "
                "--experiment-id m2b-conventional-baseline --run-id m2b-run-001 "
                "--trial-index 1 --output-dir artifacts/m2b-run-001"
            )
        )
        self.assertEqual(trial_args.seed, 42)
        self.assertEqual(trial_args.trial_index, 1)

        cmp_args = parser.parse_args(
            shlex.split("--compare artifacts/m2b-run-001/summary.json artifacts/m2b-run-002/summary.json")
        )
        self.assertEqual(len(cmp_args.compare), 2)


if __name__ == "__main__":
    unittest.main()
