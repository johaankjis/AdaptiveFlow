#!/usr/bin/env python3
"""Runtime STARTUP verification of the installed OS-Ken controller application.

What this is
------------
A fast (~10 s), unprivileged check that the real ``mapleleaf.controller``
OS-Ken application starts from the exact input document the runner writes,
for both routing policies.  It launches the controller exactly the way
``MininetBackend`` does (same launcher resolution, same command line, same
environment contract, same plan-document writer) on ``127.0.0.1`` and a free
TCP port, waits for the readiness marker, and tears the process down.

It needs no root, no Mininet, no Open vSwitch bridges and generates no
traffic.  It exists because Ubuntu attempt 005 died inside the controller's
``__init__`` (``KeyError: 'topology_id'``) and nothing short of a full
privileged trial could have shown that.

What this is NOT
----------------
This is **startup verification only**.  It never verifies reactive
*execution*: no switch connects, no telemetry is read, no route decision is
taken and no flow rule is swapped.  The report therefore always carries
``"scope": "startup-only"`` and ``"reactive_execution_verified": false``.

With no switch interfaces on the machine the reactive poll loop is expected
to stop on its first counter read with a ``reactive_loop_error`` event whose
message starts with ``missing telemetry``.  That event is reported as
``reactive_loop.status == "halted-missing-telemetry"``: evidence that startup
reached the poll loop, and explicitly *not* a successful reactive execution.
Any other ``reactive_loop_error`` fails the check.

Reactive execution is verified only by a full live trial
(``python3 -m mapleleaf.runner --mode live --policy reactive ...``) whose
``summary.json`` reports ``policy_execution.execution_verified: true``.

Usage::

    .venv/bin/python3 scripts/verify_controller_startup.py
    .venv/bin/python3 scripts/verify_controller_startup.py \\
        --output-dir artifacts/m3.2-startup-check-001

Exit status: 0 when startup is verified for every requested policy, 1
otherwise, 2 for usage errors (for example a non-empty ``--output-dir``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mapleleaf.controller import (  # noqa: E402
    EVENT_CONTROLLER_READY,
    EVENT_REACTIVE_LOOP_ERROR,
    MISSING_TELEMETRY_PREFIX,
    READY_MARKER_SCHEMA,
    BaselineRuleEngine,
    is_listening,
    read_controller_events,
    read_ready_marker,
)
from mapleleaf.emulation_contracts import (  # noqa: E402
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
    RoutePlan,
)
from mapleleaf.mininet_adapter import (  # noqa: E402
    CONTROLLER_PLAN_FILENAME,
    build_controller_command,
    build_controller_env,
    build_route_plan,
    resolve_controller_launcher,
    write_controller_plan_document,
)
from mapleleaf.topology import load_topology  # noqa: E402

REPORT_SCHEMA = "mapleleaf.controller-startup-check-v1"
SCOPE_STARTUP_ONLY = "startup-only"
REPORT_FILENAME = "startup_check.json"
DEFAULT_TOPOLOGY = REPO_ROOT / "scenarios" / "diamond-v1.json"
CONTROLLER_HOST = "127.0.0.1"

POLICIES: dict[str, str] = {
    "conventional": ROUTING_POLICY_CONVENTIONAL,
    "reactive": ROUTING_POLICY_REACTIVE,
}

LOOP_NOT_APPLICABLE = "not-applicable"
LOOP_NOT_REACHED = "not-reached"
LOOP_HALTED_MISSING_TELEMETRY = "halted-missing-telemetry"
LOOP_NO_ERROR_OBSERVED = "no-error-observed"
LOOP_FAILED = "failed"

EXECUTION_NOTE = (
    "Startup verification only. Reactive execution (telemetry, route "
    "decisions, flow-rule swaps) is NOT verified by this check; it requires "
    "a full live trial with policy_execution.execution_verified == true."
)


# ---------------------------------------------------------------------------
# Pure evaluation (unit-tested offline)
# ---------------------------------------------------------------------------


def classify_reactive_loop(
    routing_policy: str, events: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Classify what the events log says about the reactive poll loop.

    The result never claims reactive execution: the best outcome here is
    that the loop was *reached* (and, without switches, stopped on the
    expected missing-telemetry error).
    """
    if routing_policy != ROUTING_POLICY_REACTIVE:
        return {
            "status": LOOP_NOT_APPLICABLE,
            "expected_without_switches": True,
            "detail": "conventional policy has no reactive loop",
        }
    errors = [
        str(e.get("detail", {}).get("error", ""))
        for e in events
        if e.get("event_type") == EVENT_REACTIVE_LOOP_ERROR
    ]
    unexpected = [e for e in errors if not e.startswith(MISSING_TELEMETRY_PREFIX)]
    if unexpected:
        return {
            "status": LOOP_FAILED,
            "expected_without_switches": False,
            "detail": "unexpected reactive_loop_error: " + "; ".join(unexpected),
        }
    if errors:
        return {
            "status": LOOP_HALTED_MISSING_TELEMETRY,
            "expected_without_switches": True,
            "detail": (
                "poll loop was reached and stopped on its first counter read "
                "because no switch interfaces exist (expected here; this is "
                f"NOT a successful reactive execution): {errors[0]}"
            ),
        }
    return {
        "status": LOOP_NO_ERROR_OBSERVED,
        "expected_without_switches": False,
        "detail": (
            "no reactive_loop_error within the hold window; the plan's switch "
            "interfaces may already exist on this machine (leftover "
            "emulation?). Loop liveness is not established by this check."
        ),
    }


def evaluate_startup(
    policy: str,
    routing_policy: str,
    plan: RoutePlan,
    *,
    host: str,
    port: int,
    marker: Mapping[str, Any] | None,
    events: Sequence[Mapping[str, Any]],
    exit_code_before_ready: int | None,
    alive_at_ready: bool,
    alive_after_hold: bool,
) -> dict[str, Any]:
    """Turn raw observations into a startup verdict for one policy."""
    engine = BaselineRuleEngine(plan)
    failures: list[str] = []
    checks: dict[str, bool] = {}

    checks["process_started"] = exit_code_before_ready is None
    if exit_code_before_ready is not None:
        failures.append(
            f"controller exited before readiness (rc={exit_code_before_ready})"
        )

    checks["ready_marker"] = marker is not None
    if marker is None:
        failures.append("no readiness marker was written")
        marker = {}

    checks["ready_marker_schema"] = marker.get("schema") == READY_MARKER_SCHEMA
    checks["listen_verified"] = marker.get("listen_verified") is True
    checks["listen_address"] = (
        marker.get("controller_host") == host and marker.get("controller_port") == port
    )
    checks["plan_identity"] = (
        marker.get("topology_id") == plan.topology_id
        and marker.get("dpids") == list(engine.dpids())
        and marker.get("rule_count") == engine.rule_count
    )
    checks["ready_event"] = any(
        e.get("event_type") == EVENT_CONTROLLER_READY for e in events
    )
    checks["process_alive_at_ready"] = alive_at_ready
    if checks["ready_marker"]:
        for name, message in (
            ("ready_marker_schema", "readiness marker has an unexpected schema"),
            ("listen_verified", "controller did not confirm its OpenFlow listener"),
            ("listen_address", "readiness marker reports a different listen address"),
            ("plan_identity", "readiness marker does not match the plan it was given"),
            ("ready_event", "no controller_ready event in the events log"),
            ("process_alive_at_ready", "controller was not running at readiness"),
        ):
            if not checks[name]:
                failures.append(message)

    loop = (
        classify_reactive_loop(routing_policy, events)
        if checks["ready_marker"]
        else {
            "status": LOOP_NOT_APPLICABLE
            if routing_policy != ROUTING_POLICY_REACTIVE
            else LOOP_NOT_REACHED,
            "expected_without_switches": False,
            "detail": "controller never became ready",
        }
    )
    checks["no_unexpected_loop_error"] = loop["status"] != LOOP_FAILED
    if loop["status"] == LOOP_FAILED:
        failures.append(loop["detail"])

    # After the expected missing-telemetry stop the poll greenlet is gone;
    # whether the hub keeps the process up is runtime-specific, so liveness
    # after the hold is only required when the loop did not stop.
    liveness_required = loop["status"] != LOOP_HALTED_MISSING_TELEMETRY
    checks["process_alive_after_hold"] = alive_after_hold
    if checks["ready_marker"] and liveness_required and not alive_after_hold:
        failures.append("controller exited during the post-readiness hold")

    return {
        "policy": policy,
        "routing_policy": routing_policy,
        "scope": SCOPE_STARTUP_ONLY,
        "startup_verified": not failures,
        "reactive_execution_verified": False,
        "checks": checks,
        "reactive_loop": loop,
        "failures": failures,
    }


def build_report(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "schema": REPORT_SCHEMA,
        "scope": SCOPE_STARTUP_ONLY,
        "startup_verified": bool(results) and all(r["startup_verified"] for r in results),
        "reactive_execution_verified": False,
        "reactive_execution_note": EXECUTION_NOTE,
        "results": list(results),
    }


# ---------------------------------------------------------------------------
# Live process handling
# ---------------------------------------------------------------------------


def pick_free_port(host: str = CONTROLLER_HOST) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tail(path: Path, lines: int = 40) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-lines:]


def _events_as_dicts(path: Path) -> list[dict[str, Any]]:
    events, _ = read_controller_events(path)
    return [e.to_dict() for e in events]


def _terminate(process: Any, timeout_s: float = 5.0) -> None:
    if process.poll() is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                process.send_signal(sig)
            except ProcessLookupError:
                return
        try:
            process.wait(timeout=timeout_s)
            return
        except subprocess.TimeoutExpired:
            continue


def run_startup_check(
    policy: str,
    plan: RoutePlan,
    workdir: Path,
    *,
    base_env: Mapping[str, str] | None = None,
    python_bin: str | None = None,
    ready_timeout_s: float = 20.0,
    hold_s: float = 3.0,
    poll_s: float = 0.1,
) -> dict[str, Any]:
    """Launch the controller for ``policy``, observe startup, tear it down."""
    routing_policy = POLICIES[policy]
    workdir.mkdir(parents=True, exist_ok=True)
    plan_path = workdir / CONTROLLER_PLAN_FILENAME
    events_path = workdir / "controller_events.jsonl"
    ready_path = workdir / "controller_ready.json"
    decision_log_path = workdir / "decision_log.jsonl"
    log_path = workdir / "controller.log"

    write_controller_plan_document(plan_path, plan, routing_policy)
    port = pick_free_port()
    argv = build_controller_command(
        resolve_controller_launcher(python_bin=python_bin), CONTROLLER_HOST, port
    )
    env = build_controller_env(
        os.environ if base_env is None else base_env,
        plan_path=plan_path,
        events_path=events_path,
        ready_path=ready_path,
        routing_policy=routing_policy,
        decision_log_path=(
            decision_log_path if routing_policy == ROUTING_POLICY_REACTIVE else None
        ),
    )

    exit_code_before_ready: int | None = None
    marker: dict[str, Any] | None = None
    alive_at_ready = False
    alive_after_hold = False
    with open(log_path, "ab") as log_fh:
        process = subprocess.Popen(
            argv,
            env=env,
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + ready_timeout_s
            while time.monotonic() < deadline:
                marker = read_ready_marker(ready_path)
                if marker is not None:
                    break
                rc = process.poll()
                if rc is not None:
                    exit_code_before_ready = rc
                    break
                time.sleep(poll_s)
            if marker is not None:
                alive_at_ready = process.poll() is None
                hold_deadline = time.monotonic() + hold_s
                while time.monotonic() < hold_deadline:
                    if routing_policy == ROUTING_POLICY_REACTIVE and any(
                        e["event_type"] == EVENT_REACTIVE_LOOP_ERROR
                        for e in _events_as_dicts(events_path)
                    ):
                        break
                    if process.poll() is not None:
                        break
                    time.sleep(poll_s)
                alive_after_hold = process.poll() is None
        finally:
            _terminate(process)

    events = _events_as_dicts(events_path)
    result = evaluate_startup(
        policy,
        routing_policy,
        plan,
        host=CONTROLLER_HOST,
        port=port,
        marker=marker,
        events=events,
        exit_code_before_ready=exit_code_before_ready,
        alive_at_ready=alive_at_ready,
        alive_after_hold=alive_after_hold,
    )
    if marker is None and exit_code_before_ready is None:
        result["failures"].append(
            f"timed out after {ready_timeout_s:.0f}s waiting for readiness"
        )
        result["startup_verified"] = False
    port_released = not is_listening(CONTROLLER_HOST, port)
    result["checks"]["port_released_after_stop"] = port_released
    if not port_released:
        result["failures"].append(f"port {port} still listening after teardown")
        result["startup_verified"] = False
    result.update(
        {
            "command": argv,
            "controller_port": port,
            "controller_input_document": str(plan_path),
            "controller_input_sha256": _sha256(plan_path),
            "event_types": sorted({e["event_type"] for e in events}),
            "workdir": str(workdir),
        }
    )
    if not result["startup_verified"]:
        result["controller_log_tail"] = _tail(log_path)
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_controller_startup.py",
        description=(
            "Startup-only verification of the installed OS-Ken controller "
            "application (no root, no Mininet, no traffic). Does NOT verify "
            "reactive execution."
        ),
    )
    parser.add_argument("--topology", default=str(DEFAULT_TOPOLOGY))
    parser.add_argument(
        "--policy",
        choices=("all", *POLICIES),
        default="all",
        help="policy to check (default: all)",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help=(
            "keep the controller input documents, logs and the report here; "
            "must not exist or must be empty (default: a temporary directory "
            "that is removed afterwards)"
        ),
    )
    parser.add_argument("--ready-timeout", type=float, default=20.0)
    parser.add_argument("--hold", type=float, default=3.0)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    base_env: Mapping[str, str] | None = None,
    stdout: Any = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    args = build_arg_parser().parse_args(argv)
    policies = list(POLICIES) if args.policy == "all" else [args.policy]
    plan = build_route_plan(load_topology(args.topology))

    tmp: tempfile.TemporaryDirectory[str] | None = None
    if args.output_dir is None:
        tmp = tempfile.TemporaryDirectory(prefix="mapleleaf-startup-check-")
        output_dir = Path(tmp.name)
    else:
        output_dir = Path(args.output_dir).resolve()
        if output_dir.exists() and any(output_dir.iterdir()):
            print(
                f"refusing to write into non-empty directory {output_dir}; "
                "choose a new --output-dir so existing artifacts are preserved",
                file=sys.stderr,
            )
            return 2
        output_dir.mkdir(parents=True, exist_ok=True)

    try:
        results = [
            run_startup_check(
                policy,
                plan,
                output_dir / policy,
                base_env=base_env,
                ready_timeout_s=args.ready_timeout,
                hold_s=args.hold,
            )
            for policy in policies
        ]
        report = build_report(results)
        report["topology_id"] = plan.topology_id
        report["artifacts_kept"] = tmp is None
        text = json.dumps(report, indent=2, sort_keys=True) + "\n"
        if tmp is None:
            (output_dir / REPORT_FILENAME).write_text(text, encoding="utf-8")
        out.write(text)
    finally:
        if tmp is not None:
            tmp.cleanup()
    return 0 if report["startup_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
