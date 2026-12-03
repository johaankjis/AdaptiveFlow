"""M5B: contract tests for the measurement audit ``mapleleaf.measurement_audit``.

These tests are written from the manager's shared public contract alone:

* ``audit_trial(run_dir, topology)`` audits one run directory against the
  supplied :class:`mapleleaf.topology.Topology` and always returns a
  JSON-native dict with ``run_id`` (``None`` when unknown),
  ``source_execution_mode`` (the summary's execution mode, ``None`` when the
  summary is unreadable), ``ready`` and ``checks``.
* Every check is ``{"status": ..., "detail": str}`` with a status from
  ``verified``, ``missing``, ``invalid``, ``unverified`` and
  ``unavailable``.
* The required check names are ``manifest``, ``trial``, ``link_counters``,
  ``goodput``, ``packet_loss``, ``rtt``, ``queue_occupancy``,
  ``queue_limits``, ``route_changes``, ``flow_mods``,
  ``packet_reordering`` and ``route_transition_interruption``.
* ``queue_occupancy``, ``queue_limits``, ``packet_reordering`` and
  ``route_transition_interruption`` are always ``unavailable``: the
  existing recorder has no audited queue, reordering or route-swap-outage
  instrumentation, and model data must never pass any of them.
* ``ready`` is ``False`` whenever any required evidence is not verified or
  the source is not ``live-mininet``.  With four checks permanently
  unavailable nothing can be ready at this milestone: the audit never
  labels a fixture (or a run) as measured or live, and
  ``source_execution_mode`` is input provenance only.

Audited evidence rules pinned here: the historical workload and summary
must be present and well-formed (else ``trial`` is missing/invalid and
nothing passes); link counters must cover both workload phases for all
topology links with strictly increasing finite timestamps and
nondecreasing cumulative counters per link/interface, no gap above twice
the nominal poll cadence (duplicate timestamps across distinct interfaces
are allowed); goodput and packet loss need raw receiver-side
``iperf3_<phase>_<flow>.json`` reports per workload flow (``end.sum_received``,
or ``end.sum`` carrying receiver markers) with finite nonnegative goodput
and loss in ``[0, 100]`` - a sender-side fallback cannot pass; RTT needs
finite summary mean/p95 plus a timestamped reply log, and stays
``unverified`` without a shared time origin; dynamic route changes need
controller AND decision evidence, a zero-switch reactive trial passes with
a valid nonempty decision log, and a conventional static zero needs valid
controller evidence.

The audit is READ ONLY: run directories are snapshotted before and after
auditing here, and no historical artifact is modified.  All fixtures are
SYNTHETIC: run directories come from ``tests/comparative_fixtures.py``
(``offline-dry-run`` synthetic data, or the same synthetic data relabelled
``live-mininet``), and the raw iperf3 receiver reports and the full
experiment manifest are written by this file.  Nothing here is a measured
result, no controller, Mininet or host process is started, and no live
experiment is run.

The adapter module is imported unconditionally: this is a contract suite
that must run (and pass) once the manager combines the adapter commit with
this one.  In a checkout where ``mapleleaf.measurement_audit`` does not
exist the import fails by design - the adapter is never skipped, stubbed
or approximated here, and integration verification stays pending until
the commits are combined (the same approach as the M5A evaluation
contract tests).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from mapleleaf import manifest as ml_manifest
from mapleleaf import measurement_audit
from mapleleaf.mininet_adapter import build_route_plan
from mapleleaf.topology import load_topology

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:  # allow running this file directly
    sys.path.insert(0, str(TESTS_DIR))

import comparative_fixtures as fixtures  # noqa: E402

REPO = Path(__file__).resolve().parents[1]

#: The audited topology: the canonical diamond loaded by the production loader.
TOPOLOGY = load_topology(REPO / "scenarios" / "diamond-v1.json")

#: The audit result's required check names (manager's shared contract).
REQUIRED_CHECKS = (
    "manifest",
    "trial",
    "link_counters",
    "goodput",
    "packet_loss",
    "rtt",
    "queue_occupancy",
    "queue_limits",
    "route_changes",
    "flow_mods",
    "packet_reordering",
    "route_transition_interruption",
)

#: The closed status vocabulary of every check entry.
STATUSES = ("verified", "missing", "invalid", "unverified", "unavailable")

#: Checks that are always ``unavailable``: the existing recorder has no
#: audited instrumentation for them, and model data must never pass any.
ALWAYS_UNAVAILABLE = (
    "queue_occupancy",
    "queue_limits",
    "packet_reordering",
    "route_transition_interruption",
)

#: The checks that CAN be verified from recorded evidence at this milestone.
AUDITABLE_CHECKS = tuple(name for name in REQUIRED_CHECKS
                         if name not in ALWAYS_UNAVAILABLE and name != "rtt")

#: Synthetic provenance written into fixture manifests (the M5B milestone
#: commit under audit; a fixture value, never a measurement claim).
FIXTURE_GIT_COMMIT = "3bf6e880c6969df2b32a984fe36859c919fc60d5"

#: Interface of the fixture's s2-s4 bottleneck link used for targeted edits.
BOTTLENECK_INTERFACE = "s2-eth2"


# ---------------------------------------------------------------------------
# Fixture assembly (all synthetic; per-test temporary roots only)
# ---------------------------------------------------------------------------


def audit(run_dir, topology=TOPOLOGY):
    """Call the audit under test exactly as the contract spells it."""
    return measurement_audit.audit_trial(run_dir, topology)


def _load_jsonl(path):
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_jsonl(path, records):
    Path(path).write_text(
        "\n".join(json.dumps(record, sort_keys=True) for record in records) + "\n",
        encoding="utf-8",
    )


IPERF3_LOSS_BY_PHASE = {"uncongested": 0.5, "congested": 12.0}


def _iperf3_document(mode: str, phase: dict, flow: dict) -> dict:
    """One synthetic raw iperf3 UDP JSON report for a single workload flow.

    ``mode`` selects which evidence the document carries:

    * ``receiver``            - full receiver report (``sum`` + ``sum_received``
                               + ``sum_sent``), receiver evidence everywhere.
    * ``receiver-bytes-duration`` - receiver block without ``bits_per_second``
                               (goodput must come from bytes/duration).
    * ``sum-markers``        - only ``end.sum`` carrying receiver markers.
    * ``sum-no-markers``     - only ``end.sum`` without receiver markers
                               (sender-side fallback evidence).
    * ``sender-only``        - only ``end.sum_sent``.
    * ``receiver-no-loss``   - receiver block without ``lost_percent``.
    * ``loss-no-goodput``    - receiver block with loss but no goodput fields.
    * ``loss-high`` / ``loss-negative`` - receiver block with out-of-range loss.
    * ``null-goodput``       - receiver block with ``null`` goodput fields.
    * ``negative-goodput``   - receiver block with negative bits_per_second.
    * ``nan-goodput``        - receiver block with a NaN rate (invalid JSON
                               number written by Python; unparseable by any
                               strict reader, non-finite for any lenient one).
    * ``out-of-order``       - receiver report carrying iperf3 ``out_of_order``
                               counts (must not verify packet_reordering).
    """
    duration_s = float(phase["duration_s"])
    offered_bps = flow["offered_rate_bps"]
    packet_size = flow["packet_size_bytes"]
    goodput_bps = offered_bps * 0.95
    loss_pct = IPERF3_LOSS_BY_PHASE[phase["phase_id"]]
    core = {
        "bytes": int(goodput_bps * duration_s / 8),
        "packets": max(1, int(goodput_bps * duration_s / 8 / packet_size)),
        "seconds": duration_s,
    }
    sender = {
        "bits_per_second": float(offered_bps),
        "bytes": int(offered_bps * duration_s / 8),
        "packets": max(1, int(offered_bps * duration_s / 8 / packet_size)),
        "seconds": duration_s,
    }

    if mode in ("receiver", "client-role-flag"):
        receiver = {**core, "bits_per_second": goodput_bps, "jitter_ms": 0.25,
                    "lost_percent": loss_pct}
        end = {"sum": dict(receiver), "sum_received": dict(receiver), "sum_sent": sender}
        if mode == "client-role-flag":
            for block in end.values():
                block["sender"] = True
    elif mode == "receiver-bytes-duration":
        end = {"sum_received": {**core, "jitter_ms": 0.25, "lost_percent": loss_pct}}
    elif mode == "sum-markers":
        end = {"sum": {**core, "bits_per_second": goodput_bps, "jitter_ms": 0.25,
                       "lost_percent": loss_pct}}
    elif mode == "sum-no-markers":
        end = {"sum": {**core, "bits_per_second": goodput_bps}}
    elif mode == "sender-only":
        end = {"sum_sent": sender}
    elif mode == "receiver-no-loss":
        end = {"sum_received": {**core, "bits_per_second": goodput_bps}}
    elif mode == "loss-no-goodput":
        end = {"sum_received": {"packets": 100, "jitter_ms": 0.25,
                                "lost_percent": loss_pct}}
    elif mode == "loss-high":
        end = {"sum_received": {**core, "bits_per_second": goodput_bps,
                                 "jitter_ms": 0.25, "lost_percent": 120.0}}
    elif mode == "loss-negative":
        end = {"sum_received": {**core, "bits_per_second": goodput_bps,
                                 "jitter_ms": 0.25, "lost_percent": -3.0}}
    elif mode == "null-goodput":
        end = {"sum_received": {"bits_per_second": None, "bytes": None,
                                "seconds": duration_s, "jitter_ms": 0.25,
                                "lost_percent": loss_pct}}
    elif mode == "negative-goodput":
        end = {"sum_received": {**core, "bits_per_second": -1000.0,
                                 "jitter_ms": 0.25, "lost_percent": loss_pct}}
    elif mode == "nan-goodput":
        end = {"sum_received": {**core, "bits_per_second": float("nan"),
                                 "jitter_ms": 0.25, "lost_percent": loss_pct}}
    elif mode == "out-of-order":
        receiver = {**core, "bits_per_second": goodput_bps, "jitter_ms": 0.25,
                    "lost_percent": loss_pct, "out_of_order": 7}
        end = {
            "sum": dict(receiver),
            "sum_received": dict(receiver),
            "sum_sent": sender,
            "streams": [{"udp": {"out_of_order": 7, "packets": core["packets"]}}],
        }
    else:
        raise ValueError(f"unknown iperf3 fixture mode {mode!r}")

    return {
        "start": {"test_start": {
            "protocol": "UDP",
            "duration": int(duration_s),
            "target_bitrate": offered_bps,
            "blksize": packet_size,
        }},
        "end": end,
    }


def write_iperf3_files(run_dir, mode: str = "receiver", *,
                       skip=(), corrupt=(), empty=()) -> Path:
    """Write ``raw/iperf3_<phase>_<flow>.json`` for every workload flow.

    ``skip``/``corrupt``/``empty`` name ``(phase_id, flow_id)`` pairs that are
    left out, written as broken JSON text, or written as empty files.
    """
    run_dir = Path(run_dir)
    workload = json.loads((run_dir / "workload.json").read_text(encoding="utf-8"))
    for phase in workload["phases"]:
        for flow in phase["flows"]:
            key = (phase["phase_id"], flow["flow_id"])
            path = run_dir / "raw" / f"iperf3_{key[0]}_{key[1]}.json"
            if key in skip:
                continue
            if key in corrupt:
                path.write_text('{"end": {"sum_received": ', encoding="utf-8")
                continue
            if key in empty:
                path.write_text("", encoding="utf-8")
                continue
            path.write_text(
                json.dumps(_iperf3_document(mode, phase, flow), indent=2,
                           sort_keys=True) + "\n",
                encoding="utf-8",
            )
    return run_dir


def write_valid_manifest(run_dir, *, policy_id: str, observed_route_changes: int,
                        execution_verified: bool = True) -> Path:
    """Write a full ``mapleleaf.experiment-manifest-v1`` over the run's files.

    Mirrors what the runner writes: the manifest is built after every other
    artifact so its digests describe the actual files on disk.
    """
    run_dir = Path(run_dir)
    workload = json.loads((run_dir / "workload.json").read_text(encoding="utf-8"))
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    plan_path = run_dir / "route_plan.json"
    plan_path.write_text(json.dumps(build_route_plan(TOPOLOGY).to_dict()) + "\n", encoding="utf-8")
    artifacts = [run_dir / "workload.json", run_dir / "summary.json", plan_path]
    artifacts += sorted(path for path in (run_dir / "raw").iterdir() if path.is_file())
    document = ml_manifest.build_manifest(
        experiment_id=summary["experiment_id"],
        run_id=summary["run_id"],
        trial_index=summary["trial_index"],
        git_commit=FIXTURE_GIT_COMMIT,
        git_dirty=False,
        topology_id=fixtures.TOPOLOGY_ID,
        topology_version=1,
        topology_path=REPO / "scenarios" / "diamond-v1.json",
        workload=workload,
        workload_path=run_dir / "workload.json",
        policy_id=policy_id,
        policy_version=1,
        observed_route_changes=observed_route_changes,
        execution_verified=execution_verified,
        runner="mapleleaf-runner:m5b-audit-fixture",
        config_paths=(),
        artifact_paths=artifacts,
    )
    ml_manifest.validate_manifest(document)
    (run_dir / "manifest.json").write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return run_dir


def build_complete_run(testcase: unittest.TestCase, *,
                       policy_id: str = fixtures.POLICY_CONVENTIONAL,
                       run_id: str = "m5b-audit-run",
                       execution_mode: str = "offline-dry-run",
                       route_change_times: tuple = (),
                       iperf3_mode: str = "receiver",
                       with_iperf3: bool = True,
                       with_manifest: bool = True,
                       teardown_error: bool = False,
                       seed: int = 42,
                       root: Path | None = None) -> Path:
    """A complete synthetic run: fixture artifacts + raw receiver reports
    + a full valid manifest.  Every auditable check's evidence is present."""
    run_dir = fixtures.build_run_dir(
        Path(root) if root is not None else Path(testcase.tmp),
        policy_id=policy_id,
        run_id=run_id,
        execution_mode=execution_mode,
        route_change_times=route_change_times,
        teardown_error=teardown_error,
        seed=seed,
    )
    # The summary fixture predates raw receiver reports. Align the synthetic
    # summary to the reports so consistency checks verify known good evidence.
    summary_path = run_dir / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    for phase_id, phase in summary["phases"].items():
        loss_pct = IPERF3_LOSS_BY_PHASE[phase_id]
        for flow in phase["flows"]:
            flow["measured_goodput_bps"] = 0.95 * flow["offered_rate_bps"]
            flow["loss_pct"] = loss_pct
        phase["aggregate"]["goodput_bps"] = sum(
            flow["measured_goodput_bps"] for flow in phase["flows"])
        phase["aggregate"]["loss_pct"] = loss_pct
    summary_path.write_text(json.dumps(summary) + "\n", encoding="utf-8")
    if with_iperf3:
        write_iperf3_files(run_dir, iperf3_mode)
    if with_manifest:
        write_valid_manifest(
            run_dir,
            policy_id=policy_id,
            observed_route_changes=len(route_change_times),
            execution_verified=True,
        )
    return run_dir


def build_conventional_run(testcase: unittest.TestCase, **kwargs) -> Path:
    kwargs.setdefault("policy_id", fixtures.POLICY_CONVENTIONAL)
    return build_complete_run(testcase, **kwargs)


def build_reactive_run(testcase: unittest.TestCase, *,
                       route_change_times: tuple = (45.0, 50.0, 55.0),
                       **kwargs) -> Path:
    kwargs.setdefault("policy_id", fixtures.POLICY_REACTIVE)
    return build_complete_run(testcase, route_change_times=route_change_times, **kwargs)


# ---------------------------------------------------------------------------
# Targeted artifact edits (test setup only; the audit must never write)
# ---------------------------------------------------------------------------


def counters_path(run_dir) -> Path:
    return Path(run_dir) / "raw" / "link_counters.jsonl"


def load_counters(run_dir) -> list[dict]:
    return _load_jsonl(counters_path(run_dir))


def save_counters(run_dir, samples) -> Path:
    _write_jsonl(counters_path(run_dir), samples)
    return Path(run_dir)


def truncate_counters(run_dir, keep_through_s: float) -> Path:
    """Keep only samples at or before ``keep_through_s`` (a well-formed
    cumulative prefix; later workload phases lose coverage)."""
    samples = [s for s in load_counters(run_dir) if s["elapsed_s"] <= keep_through_s]
    return save_counters(run_dir, samples)


def drop_link(run_dir, link_id: str) -> Path:
    """Remove every sample of one topology link (incomplete link coverage)."""
    samples = [s for s in load_counters(run_dir) if s["link_id"] != link_id]
    return save_counters(run_dir, samples)


def drop_interface_window(run_dir, interface: str, low_s: float, high_s: float) -> Path:
    """Remove one interface's samples inside (low_s, high_s), leaving a poll
    gap of high_s - low_s between its surrounding samples."""
    samples = [
        s for s in load_counters(run_dir)
        if not (s["interface_name"] == interface and low_s < s["elapsed_s"] < high_s)
    ]
    return save_counters(run_dir, samples)


def reset_last_counter(run_dir, interface: str) -> Path:
    """Rewind one interface's final cumulative counter (a counter reset)."""
    samples = load_counters(run_dir)
    target = max(
        index for index, sample in enumerate(samples)
        if sample["interface_name"] == interface
    )
    samples[target]["tx_bytes"] = 0
    samples[target]["rx_bytes"] = 0
    samples[target]["tx_packets"] = 0
    samples[target]["rx_packets"] = 0
    return save_counters(run_dir, samples)


def duplicate_counter_timestamp(run_dir, interface: str) -> Path:
    """Duplicate one interface's sample (two samples at the same elapsed
    time for the SAME interface - unlike the legal duplicates across
    distinct interfaces)."""
    samples = load_counters(run_dir)
    index = next(
        i for i, sample in enumerate(samples)
        if sample["interface_name"] == interface and sample["elapsed_s"] == 10.0
    )
    samples.insert(index + 1, dict(samples[index]))
    return save_counters(run_dir, samples)


def nonfinite_counter_timestamp(run_dir, interface: str) -> Path:
    """Set one interface's elapsed timestamp to NaN (written as the JSON
    ``NaN`` literal: unparseable for a strict reader, non-finite for a
    lenient one)."""
    samples = load_counters(run_dir)
    target = next(
        sample for sample in samples
        if sample["interface_name"] == interface and sample["elapsed_s"] == 30.0
    )
    target["elapsed_s"] = float("nan")
    return save_counters(run_dir, samples)


def null_counter_field(run_dir, interface: str) -> Path:
    """Null one required counter field (``tx_bytes: null``)."""
    samples = load_counters(run_dir)
    target = next(
        sample for sample in samples
        if sample["interface_name"] == interface and sample["elapsed_s"] == 30.0
    )
    target["tx_bytes"] = None
    return save_counters(run_dir, samples)


def edit_summary(run_dir, mutate) -> Path:
    """Load ``summary.json``, apply ``mutate(document)``, and rewrite it."""
    path = Path(run_dir) / "summary.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return Path(run_dir)


def strip_ping_timestamps(run_dir) -> Path:
    """Rewrite ``raw/ping.log`` without the ``[epoch]`` stamps (plain ping
    replies: no shared time origin)."""
    path = Path(run_dir) / "raw" / "ping.log"
    stripped = re.sub(
        r"^\[\d+(?:\.\d+)?\]\s+", "",
        path.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    path.write_text(stripped, encoding="utf-8")
    return Path(run_dir)


#: Plausible-looking queue/reordering/outage "data" for a run dir.  The
#: existing recorder never writes any of these files; the audit must stay
#: ``unavailable`` regardless of what a fixture plants here (model data
#: must never pass an instrumentation check).
PLANTED_INSTRUMENTATION_FILES = {
    "raw/queue_occupancy.jsonl": (
        '{"elapsed_s": 1.0, "link_id": "s2-s4", "interface_name": "s2-eth2", '
        '"occupancy_bytes": 4096}\n'
    ),
    "raw/queue_limits.json": (
        '{"s2-eth2": 100000, "s4-eth2": 100000}\n'
    ),
    "raw/packet_reordering.jsonl": (
        '{"elapsed_s": 45.0, "link_id": "s2-s4", "reordered_packets": 3, '
        '"total_packets": 10000}\n'
    ),
    "raw/route_transition_interruption.jsonl": (
        '{"elapsed_s": 45.0, "interruption_s": 0.0, "lost_packets": 0}\n'
    ),
}


def plant_instrumentation_files(run_dir) -> Path:
    for name, text in PLANTED_INSTRUMENTATION_FILES.items():
        (Path(run_dir) / name).write_text(text, encoding="utf-8")
    return Path(run_dir)


def snapshot_tree(root) -> dict:
    """``{relative posix path: file digest or "<dir>"}`` of a run directory."""
    root = Path(root)
    snapshot = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_file():
            snapshot[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            snapshot[relative] = "<dir>"
    return snapshot


# ---------------------------------------------------------------------------
# Contract assertions
# ---------------------------------------------------------------------------


def assert_audit_contract(testcase: unittest.TestCase, result, *,
                          label: str = "audit result") -> None:
    """The full result shape: JSON-native dict, the four top-level fields,
    every required check present, and a closed status vocabulary with a
    string detail for every check (including any extra checks)."""
    if not isinstance(result, dict):
        testcase.fail(f"{label} must be a dict, got {type(result).__name__}")
    for key in ("run_id", "source_execution_mode", "ready", "checks"):
        testcase.assertIn(key, result, f"{label} is missing {key!r}")
    if result["run_id"] is not None:
        testcase.assertIsInstance(result["run_id"], str)
        testcase.assertTrue(result["run_id"], f"{label} run_id must be non-empty")
    if result["source_execution_mode"] is not None:
        testcase.assertIsInstance(result["source_execution_mode"], str)
        testcase.assertTrue(result["source_execution_mode"])
    testcase.assertIsInstance(result["ready"], bool)
    checks = result["checks"]
    testcase.assertIsInstance(checks, dict, f"{label} checks must be a dict")
    missing = [name for name in REQUIRED_CHECKS if name not in checks]
    testcase.assertEqual(missing, [], f"{label} is missing required checks")
    for name, check in checks.items():
        testcase.assertIsInstance(check, dict, f"{label} checks[{name!r}] must be a dict")
        testcase.assertIn("status", check, f"{label} checks[{name!r}] needs a status")
        testcase.assertIn("detail", check, f"{label} checks[{name!r}] needs a detail")
        testcase.assertIn(
            check["status"], STATUSES,
            f"{label} checks[{name!r}] has status {check['status']!r} "
            f"outside the vocabulary",
        )
        testcase.assertIsInstance(check["detail"], str)
        testcase.assertTrue(
            check["detail"], f"{label} checks[{name!r}] detail must be non-empty"
        )
    try:
        encoded = json.dumps(result, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError) as error:
        testcase.fail(f"{label} is not JSON-native: {error!r}")
    testcase.assertEqual(
        json.loads(encoded), result, f"{label} must round-trip through JSON"
    )


def assert_not_verified(testcase, result, *names) -> None:
    """Each named check exists and is not ``verified``."""
    for name in names:
        testcase.assertIn(name, result["checks"])
        testcase.assertNotEqual(
            result["checks"][name]["status"], "verified",
            f"check {name!r} must not pass",
        )


def assert_unavailable(testcase, result) -> None:
    """The four instrumentation-gated checks are always ``unavailable``."""
    for name in ALWAYS_UNAVAILABLE:
        testcase.assertIn(name, result["checks"])
        testcase.assertEqual(
            result["checks"][name]["status"], "unavailable",
            f"check {name!r} must always be unavailable at this milestone",
        )


class MeasurementAuditTestCase(unittest.TestCase):
    """Shared per-test temporary directory for synthetic fixtures."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="m5b-measurement-audit-")
        self.addCleanup(shutil.rmtree, self.tmp, True)


# ---------------------------------------------------------------------------
# Result contract: shape, JSON-native output, read-only, determinism
# ---------------------------------------------------------------------------


class ResultContractTest(MeasurementAuditTestCase):
    def test_complete_run_reports_the_full_audit_contract(self):
        run = build_conventional_run(self, run_id="m5b-shape-001")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["run_id"], "m5b-shape-001")
        self.assertEqual(result["source_execution_mode"], "offline-dry-run")
        self.assertIsInstance(result["ready"], bool)

    def test_every_auditable_check_verifies_on_complete_evidence(self):
        # The seven supported checks pass. Missing clock alignment and
        # prospective captures still prevent readiness.
        run = build_conventional_run(self, run_id="m5b-complete-001")
        result = audit(run)
        assert_audit_contract(self, result)
        for name in AUDITABLE_CHECKS:
            self.assertEqual(
                result["checks"][name]["status"], "verified",
                f"check {name!r} must verify on complete synthetic evidence",
            )
        assert_unavailable(self, result)
        self.assertEqual(result["checks"]["rtt"]["status"], "unverified")
        self.assertIs(result["ready"], False)

    def test_audit_is_read_only(self):
        run = build_conventional_run(self, run_id="m5b-readonly-001")
        before = snapshot_tree(run)
        audit(run)
        self.assertEqual(snapshot_tree(run), before, "audit must not write")

    def test_audit_is_read_only_on_malformed_inputs(self):
        run = build_reactive_run(self, run_id="m5b-readonly-002")
        (Path(run) / "summary.json").write_text("{ broken", encoding="utf-8")
        (Path(run) / "raw" / "link_counters.jsonl").write_text("{ broken\n", encoding="utf-8")
        before = snapshot_tree(run)
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(snapshot_tree(run), before, "audit must not write")

    def test_result_is_deterministic_and_path_independent(self):
        run = build_conventional_run(self, run_id="m5b-deterministic-001")
        first = audit(run)
        second = audit(str(run))  # str paths must work too
        self.assertEqual(first, second)
        # the same content at another location: identical findings, so no
        # absolute path or wall-clock value can be embedded in the result
        elsewhere = Path(self.tmp) / "elsewhere"
        elsewhere.mkdir()
        shutil.copytree(run, elsewhere / Path(run).name)
        third = audit(elsewhere / Path(run).name)
        self.assertEqual(first, third)

    def test_empty_run_directory_returns_a_full_audit(self):
        empty = Path(self.tmp) / "m5b-empty-run"
        empty.mkdir()
        result = audit(empty)
        assert_audit_contract(self, result)
        self.assertIsNone(result["run_id"])
        self.assertIsNone(result["source_execution_mode"])
        self.assertIs(result["ready"], False)
        assert_unavailable(self, result)
        for name, check in result["checks"].items():
            if name not in ALWAYS_UNAVAILABLE:
                self.assertNotEqual(
                    check["status"], "verified",
                    f"check {name!r} cannot verify without evidence",
                )

    def test_malformed_everything_still_returns_a_json_native_dict(self):
        run = build_reactive_run(self, run_id="m5b-malformed-001")
        broken = "{ broken json"
        (Path(run) / "summary.json").write_text(broken, encoding="utf-8")
        (Path(run) / "workload.json").write_text(broken, encoding="utf-8")
        (Path(run) / "manifest.json").write_text(broken, encoding="utf-8")
        for path in (Path(run) / "raw").iterdir():
            path.write_text(broken + "\n", encoding="utf-8")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertIsNone(result["run_id"])
        self.assertIsNone(result["source_execution_mode"])
        self.assertIs(result["ready"], False)
        assert_unavailable(self, result)
        self.assertEqual(
            [name for name, check in result["checks"].items()
             if check["status"] == "verified"],
            [],
            "no check may pass over malformed evidence",
        )

    def test_nonfinite_data_is_rejected_and_never_leaks_into_the_result(self):
        # NaN in the summary RTT stats, in a counter timestamp, and in an
        # iperf3 receiver rate: each check must reject the non-finite value
        # and the result must still be strictly JSON-native.
        run = build_conventional_run(self, run_id="m5b-nan-001")
        edit_summary(run, lambda doc: doc["phases"]["uncongested"]["probe_rtt"].update(
            {"rtt_avg_ms": float("nan"), "rtt_p95_ms": float("nan")}))
        nonfinite_counter_timestamp(run, BOTTLENECK_INTERFACE)
        write_iperf3_files(run, "nan-goodput")
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "rtt", "link_counters", "goodput")
        self.assertIs(result["ready"], False)


# ---------------------------------------------------------------------------
# Provenance: run_id / source_execution_mode, labels, readiness
# ---------------------------------------------------------------------------


class ProvenanceTest(MeasurementAuditTestCase):
    def test_source_execution_mode_mirrors_the_summary(self):
        for mode in ("offline-dry-run", "live-mininet"):
            with self.subTest(execution_mode=mode):
                run = build_conventional_run(
                    self, run_id=f"m5b-prov-{mode}", execution_mode=mode
                )
                result = audit(run)
                assert_audit_contract(self, result)
                self.assertEqual(result["source_execution_mode"], mode)

    def test_source_execution_mode_is_none_when_summary_is_unreadable(self):
        cases = {}
        run = build_conventional_run(self, run_id="m5b-prov-no-summary")
        (Path(run) / "summary.json").unlink()
        cases["missing"] = run
        run = build_conventional_run(self, run_id="m5b-prov-bad-summary")
        (Path(run) / "summary.json").write_text("{ broken", encoding="utf-8")
        cases["bad-json"] = run
        run = build_conventional_run(self, run_id="m5b-prov-bad-mode")
        edit_summary(run, lambda doc: doc.update(
            {"execution_mode": "monte-carlo-simulation"}))
        cases["schema-invalid"] = run
        for case, run_dir in cases.items():
            with self.subTest(case=case):
                result = audit(run_dir)
                assert_audit_contract(self, result)
                self.assertIsNone(result["source_execution_mode"])
                self.assertIs(result["ready"], False)

    def test_run_id_comes_from_the_summary_and_is_none_when_unknown(self):
        run = build_conventional_run(self, run_id="m5b-run-id-001")
        self.assertEqual(audit(run)["run_id"], "m5b-run-id-001")
        run = build_conventional_run(self, run_id="m5b-run-id-002")
        (Path(run) / "summary.json").unlink()
        self.assertIsNone(audit(run)["run_id"])
        run = build_conventional_run(self, run_id="m5b-run-id-003")
        (Path(run) / "summary.json").write_text("{ broken", encoding="utf-8")
        self.assertIsNone(audit(run)["run_id"])

    def test_checks_do_not_depend_on_the_source_label(self):
        # source_execution_mode is input provenance only: relabelling the
        # same synthetic evidence must not change any evidence finding.
        # The two runs carry the same run_id under separate roots, so the
        # summaries differ ONLY in execution_mode.
        offline = build_conventional_run(
            self, run_id="m5b-label-001", execution_mode="offline-dry-run",
            root=Path(self.tmp) / "offline-root",
        )
        live = build_conventional_run(
            self, run_id="m5b-label-001", execution_mode="live-mininet",
            root=Path(self.tmp) / "live-root",
        )
        offline_result = audit(offline)
        live_result = audit(live)
        self.assertEqual(offline_result["checks"], live_result["checks"])
        self.assertEqual(offline_result["source_execution_mode"], "offline-dry-run")
        self.assertEqual(live_result["source_execution_mode"], "live-mininet")

    def test_a_live_label_never_makes_a_fixture_ready(self):
        # Complete, live-labelled synthetic evidence: the audit still
        # refuses readiness, because the recorder cannot produce queue,
        # reordering or swap-outage measurements.  The audit never labels a
        # fixture as measured or live.
        run = build_conventional_run(
            self, run_id="m5b-live-001", execution_mode="live-mininet"
        )
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["source_execution_mode"], "live-mininet")
        self.assertIs(result["ready"], False)
        assert_unavailable(self, result)

    def test_offline_fixture_is_never_ready(self):
        run = build_conventional_run(
            self, run_id="m5b-offline-001", execution_mode="offline-dry-run"
        )
        result = audit(run)
        self.assertIs(result["ready"], False)

    def test_incomplete_evidence_is_never_ready(self):
        variants = {}
        variants["no-manifest"] = build_conventional_run(
            self, run_id="m5b-notready-001", with_manifest=False
        )
        variants["no-iperf3"] = build_conventional_run(
            self, run_id="m5b-notready-002", with_iperf3=False
        )
        run = build_conventional_run(self, run_id="m5b-notready-003")
        (Path(run) / "raw" / "ping.log").unlink()
        variants["no-ping"] = run
        for name, run_dir in variants.items():
            with self.subTest(variant=name):
                result = audit(run_dir)
                assert_audit_contract(self, result)
                self.assertIs(result["ready"], False)


# ---------------------------------------------------------------------------
# manifest check
# ---------------------------------------------------------------------------


class ManifestCheckTest(MeasurementAuditTestCase):
    def test_missing_manifest(self):
        run = build_conventional_run(self, run_id="m5b-manifest-001", with_manifest=False)
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["manifest"]["status"], "missing")
        self.assertIs(result["ready"], False)

    def test_malformed_manifest(self):
        run = build_conventional_run(self, run_id="m5b-manifest-002")
        (Path(run) / "manifest.json").write_text("{ broken", encoding="utf-8")
        result = audit(run)
        self.assertEqual(result["checks"]["manifest"]["status"], "invalid")
        self.assertIs(result["ready"], False)

    def test_non_schema_manifest_is_invalid(self):
        # The minimal two-field manifest some historical runs carry is not
        # an ``experiment-manifest-v1`` document.
        run = fixtures.build_run_dir(
            Path(self.tmp), policy_id=fixtures.POLICY_CONVENTIONAL,
            run_id="m5b-manifest-003", git_commit=FIXTURE_GIT_COMMIT,
        )
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["manifest"]["status"], "invalid")
        self.assertIs(result["ready"], False)

    def test_complete_valid_manifest_verifies(self):
        run = build_conventional_run(self, run_id="m5b-manifest-004")
        result = audit(run)
        self.assertEqual(result["checks"]["manifest"]["status"], "verified")


# ---------------------------------------------------------------------------
# trial check (historical workload + summary)
# ---------------------------------------------------------------------------


class TrialCheckTest(MeasurementAuditTestCase):
    def test_complete_trial_verifies(self):
        run = build_conventional_run(self, run_id="m5b-trial-001")
        result = audit(run)
        self.assertEqual(result["checks"]["trial"]["status"], "verified")

    def test_missing_workload_marks_trial_missing_and_blocks_dependents(self):
        run = build_conventional_run(self, run_id="m5b-trial-002")
        (Path(run) / "workload.json").unlink()
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["trial"]["status"], "missing")
        # per-workload-flow and phase-coverage requirements cannot be
        # established without the historical workload
        assert_not_verified(self, result, "goodput", "packet_loss", "link_counters")
        self.assertIs(result["ready"], False)

    def test_missing_summary_marks_trial_missing(self):
        run = build_conventional_run(self, run_id="m5b-trial-003")
        (Path(run) / "summary.json").unlink()
        result = audit(run)
        self.assertEqual(result["checks"]["trial"]["status"], "missing")
        self.assertIsNone(result["run_id"])
        self.assertIsNone(result["source_execution_mode"])
        self.assertIs(result["ready"], False)

    def test_malformed_workload_marks_trial_invalid(self):
        run = build_conventional_run(self, run_id="m5b-trial-004")
        (Path(run) / "workload.json").write_text("{ broken", encoding="utf-8")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["trial"]["status"], "invalid")
        self.assertIs(result["ready"], False)

    def test_malformed_summary_marks_trial_invalid(self):
        run = build_conventional_run(self, run_id="m5b-trial-005")
        (Path(run) / "summary.json").write_text("{ broken", encoding="utf-8")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["trial"]["status"], "invalid")
        self.assertIsNone(result["source_execution_mode"])
        self.assertIs(result["ready"], False)

    def test_schema_invalid_summary_marks_trial_invalid(self):
        run = build_conventional_run(self, run_id="m5b-trial-006")
        edit_summary(run, lambda doc: doc.update(
            {"execution_mode": "monte-carlo-simulation"}))
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["trial"]["status"], "invalid")
        self.assertIsNone(result["source_execution_mode"])
        self.assertIs(result["ready"], False)


# ---------------------------------------------------------------------------
# link_counters check
# ---------------------------------------------------------------------------


class LinkCountersCheckTest(MeasurementAuditTestCase):
    def test_pristine_counters_verify(self):
        # The fixture polls every second on ten interfaces sharing each
        # timestamp: this pins that duplicate timestamps across distinct
        # interfaces are allowed while both phases stay covered for every
        # topology link.
        run = build_conventional_run(self, run_id="m5b-counters-001")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["link_counters"]["status"], "verified")

    def test_missing_counters_file(self):
        run = build_conventional_run(self, run_id="m5b-counters-002")
        counters_path(run).unlink()
        result = audit(run)
        self.assertEqual(result["checks"]["link_counters"]["status"], "missing")
        self.assertIs(result["ready"], False)

    def test_malformed_counters_line(self):
        run = build_conventional_run(self, run_id="m5b-counters-003")
        path = counters_path(run)
        path.write_text('{"elapsed_s": 0.0\n', encoding="utf-8")
        result = audit(run)
        self.assertEqual(result["checks"]["link_counters"]["status"], "invalid")
        self.assertIs(result["ready"], False)

    def test_null_counter_field(self):
        run = build_conventional_run(self, run_id="m5b-counters-004")
        null_counter_field(run, BOTTLENECK_INTERFACE)
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["link_counters"]["status"], "invalid")

    def test_truncated_counters_lose_phase_coverage(self):
        # counters stop at 30 s: the congested phase (40-60 s) is uncovered.
        run = build_conventional_run(self, run_id="m5b-counters-005")
        truncate_counters(run, keep_through_s=30.0)
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "link_counters")
        self.assertIs(result["ready"], False)

    def test_missing_topology_link_fails_coverage(self):
        run = build_conventional_run(self, run_id="m5b-counters-006")
        drop_link(run, "s3-s4")
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "link_counters")

    def test_poll_gap_above_twice_the_cadence_fails(self):
        # nominal cadence 1.0 s (summary link_poll_interval_s); removing
        # one interface's 20 s and 21 s samples leaves a 3 s gap > 2 x 1.0 s.
        run = build_conventional_run(self, run_id="m5b-counters-007")
        drop_interface_window(run, BOTTLENECK_INTERFACE, low_s=19.5, high_s=21.5)
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "link_counters")

    def test_counter_reset_fails(self):
        run = build_conventional_run(self, run_id="m5b-counters-008")
        reset_last_counter(run, BOTTLENECK_INTERFACE)
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "link_counters")

    def test_duplicate_timestamp_on_one_interface_fails(self):
        # unlike the legal duplicates across distinct interfaces, two
        # samples at the same elapsed time for the SAME interface break the
        # strictly-increasing requirement.
        run = build_conventional_run(self, run_id="m5b-counters-009")
        duplicate_counter_timestamp(run, BOTTLENECK_INTERFACE)
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "link_counters")

    def test_nonfinite_timestamp_fails(self):
        run = build_conventional_run(self, run_id="m5b-counters-010")
        nonfinite_counter_timestamp(run, BOTTLENECK_INTERFACE)
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "link_counters")


# ---------------------------------------------------------------------------
# goodput / packet_loss checks (receiver evidence only)
# ---------------------------------------------------------------------------


class ReceiverEvidenceTest(MeasurementAuditTestCase):
    def _build(self, run_id, mode):
        return build_complete_run(self, run_id=run_id, iperf3_mode=mode)

    def test_receiver_reports_verify_goodput_and_loss(self):
        run = self._build("m5b-recv-001", "receiver")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["goodput"]["status"], "verified")
        self.assertEqual(result["checks"]["packet_loss"]["status"], "verified")

    def test_receiver_disagreement_cannot_be_hidden_by_a_complete_summary(self):
        run = self._build("m5b-recv-disagree", "receiver")
        path = run / "raw" / "iperf3_congested_f1.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        report["end"]["sum_received"].update(bits_per_second=1.0, lost_percent=0.0)
        path.write_text(json.dumps(report), encoding="utf-8")
        result = audit(run)
        for name in ("goodput", "packet_loss"):
            with self.subTest(metric=name):
                self.assertEqual(result["checks"][name]["status"], "invalid")
                self.assertIn("disagrees with summary", result["checks"][name]["detail"])

    def test_receiver_bytes_and_duration_verify_goodput(self):
        # no bits_per_second: goodput must be derivable from receiver bytes
        # and duration.
        run = self._build("m5b-recv-002", "receiver-bytes-duration")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["goodput"]["status"], "verified")
        self.assertEqual(result["checks"]["packet_loss"]["status"], "verified")

    def test_legacy_sum_verifies_loss_but_not_receiver_goodput(self):
        run = self._build("m5b-recv-003", "sum-markers")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["goodput"]["status"], "unverified")
        self.assertEqual(result["checks"]["packet_loss"]["status"], "verified")

    def test_client_role_flag_does_not_override_receiver_block(self):
        run = self._build("m5b-recv-client-flag", "client-role-flag")
        result = audit(run)
        self.assertEqual(result["checks"]["goodput"]["status"], "verified")
        self.assertEqual(result["checks"]["packet_loss"]["status"], "verified")

    def test_sender_fallback_cannot_pass(self):
        for mode in ("sender-only", "sum-no-markers"):
            with self.subTest(mode=mode):
                run = self._build(f"m5b-recv-{mode}", mode)
                result = audit(run)
                assert_audit_contract(self, result)
                assert_not_verified(self, result, "goodput", "packet_loss")
                self.assertIs(result["ready"], False)

    def test_missing_one_flow_report(self):
        run = build_conventional_run(self, run_id="m5b-recv-004", with_iperf3=False)
        write_iperf3_files(run, "receiver", skip=(("congested", "f3"),))
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["goodput"]["status"], "missing")
        assert_not_verified(self, result, "packet_loss")
        self.assertIs(result["ready"], False)

    def test_malformed_one_flow_report(self):
        run = build_conventional_run(self, run_id="m5b-recv-005")
        write_iperf3_files(run, "receiver", corrupt=(("uncongested", "f2"),))
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["goodput"]["status"], "invalid")
        assert_not_verified(self, result, "packet_loss")

    def test_truncated_flow_report(self):
        run = build_conventional_run(self, run_id="m5b-recv-006")
        write_iperf3_files(run, "receiver", empty=(("congested", "f1"),))
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["goodput"]["status"], "invalid")
        assert_not_verified(self, result, "packet_loss")

    def test_goodput_without_loss_still_verifies_goodput_only(self):
        run = self._build("m5b-recv-007", "receiver-no-loss")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["goodput"]["status"], "verified")
        assert_not_verified(self, result, "packet_loss")

    def test_loss_without_goodput_still_verifies_loss_only(self):
        run = self._build("m5b-recv-008", "loss-no-goodput")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["packet_loss"]["status"], "verified")
        assert_not_verified(self, result, "goodput")

    def test_loss_outside_zero_to_one_hundred_fails(self):
        for mode in ("loss-high", "loss-negative"):
            with self.subTest(mode=mode):
                run = self._build(f"m5b-recv-{mode}", mode)
                result = audit(run)
                assert_audit_contract(self, result)
                assert_not_verified(self, result, "packet_loss")
                self.assertIs(result["ready"], False)

    def test_null_goodput_fields_fail(self):
        run = self._build("m5b-recv-009", "null-goodput")
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "goodput")
        self.assertEqual(result["checks"]["packet_loss"]["status"], "verified")

    def test_negative_goodput_fails(self):
        run = self._build("m5b-recv-010", "negative-goodput")
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "goodput")


# ---------------------------------------------------------------------------
# rtt check
# ---------------------------------------------------------------------------


class RttCheckTest(MeasurementAuditTestCase):
    def test_timestamped_replies_without_run_start_stay_unverified(self):
        # Reply timestamps do not identify the shared trial start.
        run = build_conventional_run(self, run_id="m5b-rtt-001")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["rtt"]["status"], "unverified")
        self.assertIn("run-start", result["checks"]["rtt"]["detail"])

    def test_missing_ping_log(self):
        run = build_conventional_run(self, run_id="m5b-rtt-002")
        (Path(run) / "raw" / "ping.log").unlink()
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["rtt"]["status"], "missing")
        self.assertIs(result["ready"], False)

    def test_untimestamped_replies_stay_unverified(self):
        # plain ping replies carry no shared time origin with the trial
        # clock: the audit must stay ``unverified`` and must not invent an
        # RTT or sampling origin.
        run = build_conventional_run(self, run_id="m5b-rtt-003")
        strip_ping_timestamps(run)
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["rtt"]["status"], "unverified")
        self.assertIs(result["ready"], False)

    def test_empty_ping_log_fails(self):
        run = build_conventional_run(self, run_id="m5b-rtt-004")
        (Path(run) / "raw" / "ping.log").write_text("", encoding="utf-8")
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "rtt")

    def test_null_summary_rtt_stats_fail(self):
        run = build_conventional_run(self, run_id="m5b-rtt-005")
        edit_summary(run, lambda doc: doc["phases"]["uncongested"]["probe_rtt"].update(
            {"rtt_avg_ms": None, "rtt_p95_ms": None}))
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "rtt")

    def test_nonfinite_summary_rtt_stats_fail(self):
        run = build_conventional_run(self, run_id="m5b-rtt-006")
        edit_summary(run, lambda doc: doc["phases"]["congested"]["probe_rtt"].update(
            {"rtt_avg_ms": float("nan"), "rtt_p95_ms": float("inf")}))
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "rtt")


# ---------------------------------------------------------------------------
# the four instrumentation-gated checks
# ---------------------------------------------------------------------------


class UnavailableInstrumentationTest(MeasurementAuditTestCase):
    def test_always_unavailable_across_every_input(self):
        runs = {}
        runs["pristine-offline"] = build_conventional_run(
            self, run_id="m5b-unavail-001", execution_mode="offline-dry-run"
        )
        runs["pristine-live-label"] = build_conventional_run(
            self, run_id="m5b-unavail-002", execution_mode="live-mininet"
        )
        runs["reactive-with-changes"] = build_reactive_run(
            self, run_id="m5b-unavail-003"
        )
        runs["no-evidence"] = Path(self.tmp) / "m5b-unavail-004"
        runs["no-evidence"].mkdir()
        run = build_conventional_run(self, run_id="m5b-unavail-005")
        for path in (Path(run) / "raw").iterdir():
            path.write_text("{ broken\n", encoding="utf-8")
        (Path(run) / "summary.json").write_text("{ broken", encoding="utf-8")
        (Path(run) / "workload.json").write_text("{ broken", encoding="utf-8")
        runs["malformed-everything"] = run
        for name, run_dir in runs.items():
            with self.subTest(run=name):
                result = audit(run_dir)
                assert_audit_contract(self, result)
                assert_unavailable(self, result)
                self.assertIs(result["ready"], False)

    def test_planted_queue_and_outage_data_never_passes(self):
        # A run dir carrying plausible queue/reordering/outage "data" must
        # not flip any instrumentation check: the existing recorder has no
        # audited instrumentation, and model data never passes any of them.
        run = build_conventional_run(self, run_id="m5b-unavail-006")
        plant_instrumentation_files(run)
        result = audit(run)
        assert_audit_contract(self, result)
        assert_unavailable(self, result)
        self.assertIs(result["ready"], False)

    def test_iperf3_out_of_order_counts_never_verify_reordering(self):
        # iperf3 ``out_of_order`` counts inside otherwise valid receiver
        # reports are not audited reordering evidence: the metric's stream
        # coverage and denominator are not captured by the recorder.
        run = build_conventional_run(self, run_id="m5b-unavail-007")
        write_iperf3_files(run, "out-of-order")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["packet_reordering"]["status"], "unavailable")
        # the receiver evidence itself is unaffected
        self.assertEqual(result["checks"]["goodput"]["status"], "verified")
        self.assertEqual(result["checks"]["packet_loss"]["status"], "verified")


# ---------------------------------------------------------------------------
# route_changes / flow_mods checks (controller and decision evidence)
# ---------------------------------------------------------------------------


class RouteEvidenceTest(MeasurementAuditTestCase):
    def test_reactive_route_changes_verify(self):
        # dynamic route changes: a valid decision log AND controller events.
        run = build_reactive_run(self, run_id="m5b-route-001",
                                  route_change_times=(45.0, 50.0, 55.0))
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["route_changes"]["status"], "verified")
        self.assertEqual(result["checks"]["flow_mods"]["status"], "verified")

    def test_zero_switch_reactive_trial_verifies_with_valid_decision_log(self):
        # keep-route records only: a healthy zero-switch trial is allowed
        # with a valid nonempty decision log.
        run = build_reactive_run(self, run_id="m5b-route-002", route_change_times=())
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["route_changes"]["status"], "verified")
        self.assertEqual(result["checks"]["flow_mods"]["status"], "verified")

    def test_conventional_static_zero_verifies_with_controller_evidence(self):
        # the conventional trial has no decision log at all (the runner
        # writes one only for reactive trials): controller evidence alone
        # verifies the conventional static zero.
        run = build_conventional_run(self, run_id="m5b-route-003")
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["route_changes"]["status"], "verified")
        self.assertEqual(result["checks"]["flow_mods"]["status"], "verified")
        self.assertFalse((Path(run) / "raw" / "decision_log.jsonl").exists())

    def test_dynamic_changes_without_decision_log(self):
        # controller events show mid-trial rule changes and the summary
        # counts three changes, but the decision log is gone: dynamic route
        # changes need controller AND decision evidence.
        run = build_reactive_run(self, run_id="m5b-route-004",
                                 route_change_times=(45.0, 50.0, 55.0))
        (Path(run) / "raw" / "decision_log.jsonl").unlink()
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["route_changes"]["status"], "missing")
        self.assertIs(result["ready"], False)

    def test_malformed_decision_log(self):
        run = build_reactive_run(self, run_id="m5b-route-005")
        (Path(run) / "raw" / "decision_log.jsonl").write_text(
            '{"schema": "mapleleaf.decision-log-v1", broken\n', encoding="utf-8"
        )
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["route_changes"]["status"], "invalid")

    def test_zero_switch_without_decision_log_fails(self):
        # the zero-switch allowance explicitly requires the decision log.
        run = build_reactive_run(self, run_id="m5b-route-006", route_change_times=())
        (Path(run) / "raw" / "decision_log.jsonl").unlink()
        result = audit(run)
        assert_audit_contract(self, result)
        assert_not_verified(self, result, "route_changes")

    def test_missing_controller_events_fail_route_evidence(self):
        for policy_run, label in (
            (build_conventional_run(self, run_id="m5b-route-007"), "conventional"),
            (build_reactive_run(self, run_id="m5b-route-008"), "reactive"),
        ):
            with self.subTest(policy=label):
                (Path(policy_run) / "raw" / "controller_events.jsonl").unlink()
                result = audit(policy_run)
                assert_audit_contract(self, result)
                assert_not_verified(self, result, "route_changes", "flow_mods")
                self.assertEqual(result["checks"]["flow_mods"]["status"], "missing")
                self.assertIs(result["ready"], False)

    def test_malformed_controller_events(self):
        run = build_conventional_run(self, run_id="m5b-route-009")
        (Path(run) / "raw" / "controller_events.jsonl").write_text(
            'not json at all\n', encoding="utf-8"
        )
        result = audit(run)
        assert_audit_contract(self, result)
        self.assertEqual(result["checks"]["flow_mods"]["status"], "invalid")
        assert_not_verified(self, result, "route_changes")


if __name__ == "__main__":
    unittest.main()
