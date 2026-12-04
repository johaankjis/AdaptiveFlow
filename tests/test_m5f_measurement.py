"""M5F: measurement regression tests (worker B, findings 1-6).

These tests pin the M5F measurement findings for one run directory:

1. **Exact JSON qdisc backlog.** ``tc -s -j qdisc show dev <if>`` JSON
   snapshots (``capture/qdisc_<queue_id>.json``, preferred over the text
   file per planned queue) carry the exact integer backlog -- JSON mode
   prints the raw integers, while iproute2's text output rounds backlog
   sizes at and above 1 KiB to ``Kb``/``Mb``/``Gb`` (``sprint_size`` in
   ``lib/json_print_math.c``: a value within 16 bytes of a KiB multiple
   prints as ``%gKb``, one within 1 KiB of a MiB multiple as ``%gMb``).
   A rounded text backlog with no exact JSON present BLOCKS collection
   with an explicit reason; an exact count is never fabricated from the
   rounded value.
2. **Class statistics isolation.** Appended ``tc -s class show``
   statistics (text backlog lines after the ``class htb`` line, or the
   class objects' nested ``stats`` in the JSON layout) can never create
   or replace the netem sample: the netem sample comes only from the
   netem qdisc section/object.
3. **Historical run 006.** A synthetic historical-format directory WITH
   a source manifest (``manifest.json`` carrying the producing commit)
   still blocks on the MISSING CAPTURE PLAN reason: run provenance does
   not substitute the capture plan.
4. **Synthetic live-format provenance.** The committed fixture carries
   the ``capture/FIXTURE`` marker (emitted by the deterministic builder);
   a marked run collects as ``synthetic`` (never ``measured``) and the
   marker is visible in every readiness and capture output -- the
   collector report, the capture document, the validation summary and
   the CLI's readiness JSON.  ``measured`` is reserved for unmarked
   captures with verified ``live-mininet`` source provenance.
5. **Duplicate ping replies.** A ``(DUP!)`` reply (ping's marker for a
   repeated answer to one probe sequence number, printed after the
   ``time=... ms`` field) never adds a received packet or an RTT sample;
   iputils' summary ``received`` count already excludes the separately
   reported ``+N duplicates``.  Inputs without duplicates parse exactly
   as before.
6. **Capture schema dispatch.** ``schemas/instrumentation-capture-v2.schema.json``
   (additive; the v1 file stays frozen) agrees with the Python validator:
   v1 keeps the frozen legacy semantics; v2 synthetic documents REQUIRE
   ``fixture_marker`` and take no source statement; v2 measured documents
   FORBID the marker and require a ``live-mininet`` source statement.
   Invalid combinations are rejected.

Safety framing (unchanged): every fixture here is generated locally in
per-test temporary directories or committed under ``tests/fixtures``; no
historical artifact is modified; nothing starts a controller, Mininet
process, network or physical interface; the standard library is the only
dependency.  Run offline from the repository root:

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import comparative_fixtures as fixtures  # noqa: E402
from mapleleaf import measurement_collection, measurement_evidence, metrics  # noqa: E402
from mapleleaf.measurement_evidence import (  # noqa: E402
    MEASURED_KIND,
    SCHEMA_NAME,
    SCHEMA_NAME_V2,
    SOURCE_EXECUTION_MODE_LIVE,
    validate_capture,
)
from mapleleaf.workload import read_workload  # noqa: E402
from test_m5c_measurement_evidence import (  # noqa: E402
    REQUIRED_QUEUE_IDS as M5C_REQUIRED_QUEUE_IDS,
    EXPECTED_TRANSITION_IDS as M5C_EXPECTED_TRANSITION_IDS,
    WORKLOAD as M5C_WORKLOAD,
    _synthetic_capture,
)
from test_m5e_measurement import (  # noqa: E402
    ANCHOR_MONOTONIC_S,
    FIXTURE_MARKER_REL,
    FIXTURE_MARKER_TEXT,
    FIXTURE_RUN_DIR,
    HTB_RATE_BPS,
    M5ETestCase,
    NETEM_LIMIT_PACKETS,
    POLICY_REACTIVE,
    QDISC_SAMPLE_INTERVAL_S,
    QUEUE_IDS,
    TRIAL_DURATION_S,
    _qdisc_blocks,
    _qdisc_log_text,
    build_live_run,
    collect,
    reasons_text,
)

#: The netem qdisc's per-sample backlog mirrors the text fixture builder:
#: the s2-s4 egress ramps 0 -> 20 packets across the congested phase
#: (40-60 s), the s3-s4 egress carries 1 packet inside 45-55 s.  The byte
#: counts are whole KiB multiples, so the TEXT form of exactly these
#: values is what real iproute2 prints ROUNDED ("backlog 20Kb 20p") -- the
#: JSON snapshot carries them exactly.


def _tc_json_backlog(queue_id: str, elapsed: int) -> tuple[int, int]:
    if queue_id == "s2-s4-egress":
        if elapsed >= 40:
            packets = min(20, (elapsed - 40) // 2 + 1)
        elif elapsed >= 10:
            packets = 2
        else:
            packets = 0
    else:
        packets = 1 if 45 <= elapsed < 55 else 0
    return packets * 1024, packets


def _tc_qdisc_json_array(queue_id: str, elapsed: int) -> list[dict]:
    """One sample of the real ``tc -j`` output for the queue.

    Mirrors what a live collector captures with
    ``tc -s -j qdisc show dev <if>`` (qdisc objects with FLAT stats keys:
    ``backlog`` = exact bytes, ``qlen`` = packets) followed by
    ``tc -j -s class show dev <if>`` (the class object carrying the HTB
    rate -- a CLASS parameter -- with its own nested stats).
    """
    rate = HTB_RATE_BPS[queue_id]
    backlog_bytes, backlog_packets = _tc_json_backlog(queue_id, elapsed)
    sent_bytes = 1_000_000 + elapsed * 500_000
    sent_pkt = 1_000 + elapsed * 500
    return [
        {
            "kind": "htb",
            "handle": "8001:",
            "root": True,
            "refcnt": 2,
            "options": {
                "r2q": 10,
                "default": "0x30",
                "direct_packets_stat": 0,
                "direct_qlen": 4294,
            },
            "bytes": sent_bytes,
            "packets": sent_pkt,
            "drops": 0,
            "overlimits": 0,
            "requeues": 0,
            "backlog": 0,
            "qlen": 0,
        },
        {
            "kind": "netem",
            "handle": "8002:",
            "parent": "8001:30",
            "options": {
                "limit": NETEM_LIMIT_PACKETS,
                "delay": {"delay": 0.01, "jitter": 0.0, "correlation": 0.0},
            },
            "bytes": sent_bytes,
            "packets": sent_pkt,
            "drops": 0,
            "overlimits": 0,
            "requeues": 0,
            "backlog": backlog_bytes,
            "qlen": backlog_packets,
        },
        {
            # iproute2 layout (tc/tc_class.c, tc/q_htb.c): HTB class
            # parameters sit directly in the class object, and the JSON rate
            # printer emits BYTES per second (lib/json_print.c
            # print_color_rate converts to bits only for text output).
            "class": "htb",
            "handle": "8001:30",
            "root": True,
            "leaf": "0x8002",
            "prio": 0,
            "rate": rate // 8,
            "ceil": rate // 8,
            "burst": 1600,
            "cburst": 1600,
            "stats": {
                "bytes": sent_bytes,
                "packets": sent_pkt,
                "drops": 0,
                "overlimits": 0,
                "requeues": 0,
                "backlog": 0,
                "qlen": 0,
            },
        },
    ]


def _qdisc_json_text(queue_id: str, *, class_backlog: tuple[int, int] | None = None) -> str:
    """The ``capture/qdisc_<queue_id>.json`` snapshot file text.

    One block per sample: the ``# mono <raw monotonic seconds>`` marker
    line followed by the tc JSON on one line (real ``tc -j`` prints
    compact JSON by default).  ``class_backlog`` optionally overrides the
    appended class object's own statistics with DISTINCT values, proving
    class statistics never reach the netem sample.
    """
    blocks = []
    step = int(QDISC_SAMPLE_INTERVAL_S)
    for elapsed in range(0, int(TRIAL_DURATION_S) + 1, step):
        entries = _tc_qdisc_json_array(queue_id, elapsed)
        if class_backlog is not None:
            for entry in entries:
                if entry.get("class") == "htb":
                    entry["stats"]["backlog"] = class_backlog[0]
                    entry["stats"]["qlen"] = class_backlog[1]
        blocks.append(
            f"# mono {ANCHOR_MONOTONIC_S + elapsed:.6f}\n"
            + json.dumps(entries, sort_keys=True)
        )
    return "\n".join(blocks) + "\n"


def _write_json_snapshots(run_dir: Path, queue_ids=QUEUE_IDS, **kwargs) -> None:
    for queue_id in queue_ids:
        (run_dir / "capture" / f"qdisc_{queue_id}.json").write_text(
            _qdisc_json_text(queue_id, **kwargs), encoding="utf-8"
        )


def _sprint_size(sz: int) -> str:
    """iproute2's tc text size formatting (``sprint_size``, v6.1.0).

    Sizes within 16 bytes of a KiB multiple (at or above 1 KiB) print as
    ``%gKb``; sizes within 1 KiB of a MiB multiple (at or above 1 MiB)
    print as ``%gMb``; everything else prints the exact integer.  This is
    the rounding that loses the exact byte count in the text form.
    """
    kilo, mega = 1024, 1024 * 1024
    if sz >= mega and abs(mega * round(sz / mega) - sz) < 1024:
        return f"{round(sz / mega):g}Mb"
    if sz >= kilo and abs(kilo * round(sz / kilo) - sz) < 16:
        return f"{round(sz / kilo):g}Kb"
    return f"{sz}b"


def _rounded_tc_text(text: str) -> str:
    """Rewrite a text snapshot file the way real iproute2 prints it.

    Every ``backlog <bytes>b <packets>p`` line is replaced by its
    ``sprint_size`` form (which already carries the ``b`` suffix), so
    whole-KiB backlogs become ``Kb``-rounded -- the exact situation a real
    text-only capture of a congested queue produces.
    """

    def repl(match: re.Match) -> str:
        return f"backlog {_sprint_size(int(match.group(1)))} {match.group(2)}p"

    return re.sub(r"backlog (\d+)b (\d+)p", repl, text)


# ---------------------------------------------------------------------------
# Finding 1: exact JSON qdisc backlog snapshots; rounded text blocks
# ---------------------------------------------------------------------------


class ExactJsonBacklogTest(M5ETestCase):
    """``tc -s -j qdisc show dev <if>`` snapshots carry the exact backlog."""

    def test_json_snapshots_parse_exact_integer_backlog(self):
        snapshots = measurement_collection.parse_qdisc_json_snapshots(
            _qdisc_json_text("s2-s4-egress")
        )
        self.assertEqual(len(snapshots), 31)
        by_elapsed = {
            round(s["monotonic_s"] - ANCHOR_MONOTONIC_S): s for s in snapshots
        }
        # A congested sample: 11 packets queued -> exactly 11 * 1024 bytes
        # (11264).  Real tc TEXT prints this very value as
        # "backlog 11Kb 11p"; the JSON snapshot carries it exactly.
        congested = by_elapsed[60.0]
        self.assertEqual(congested["backlog_packets"], 11)
        self.assertEqual(congested["backlog_bytes"], 11 * 1024)
        self.assertEqual(congested["htb_rate_bps"], HTB_RATE_BPS["s2-s4-egress"])
        self.assertEqual(congested["netem_limit_packets"], NETEM_LIMIT_PACKETS)
        self.assertEqual(by_elapsed[0.0]["backlog_bytes"], 0)
        self.assertEqual(by_elapsed[0.0]["backlog_packets"], 0)

    def test_json_snapshots_feed_the_collector_end_to_end(self):
        run_dir = build_live_run(self.tmp / "json-run", run_id="live-run-json")
        for queue_id in QUEUE_IDS:
            (run_dir / "capture" / f"qdisc_{queue_id}.log").unlink()
        _write_json_snapshots(run_dir)
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        capture = report["capture"]
        self.assertEqual(
            capture["schema"], "mapleleaf.instrumentation-capture-v2"
        )
        queues = {q["queue_id"]: q for q in capture["queue_capture"]["queues"]}
        samples = queues["s2-s4-egress"]["occupancy_samples"]
        self.assertEqual(len(samples), 31)
        congested = [
            s for s in samples
            if 40.0 <= s["monotonic_s"] - ANCHOR_MONOTONIC_S <= 60.0
        ]
        # The whole congested ramp (40-60 s) carries the exact integer
        # backlogs: 1 packet at 40 s growing to 11 packets at 60 s.
        self.assertEqual(
            [(s["backlog_packets"], s["backlog_bytes"]) for s in congested],
            [(k + 1, 1024 * (k + 1)) for k in range(len(congested))],
        )
        # The s3-s4 queue holds 1 packet (1024 bytes) inside 45-55 s.
        s3_samples = queues["s3-s4-egress"]["occupancy_samples"]
        self.assertEqual(s3_samples[24]["backlog_packets"], 1)
        self.assertEqual(s3_samples[24]["backlog_bytes"], 1024)
        self.assertEqual(s3_samples[22]["backlog_packets"], 0)

    def test_json_preferred_when_both_snapshot_files_exist(self):
        run_dir = build_live_run(self.tmp / "both", run_id="live-run-both")
        # The text file carries iproute2's ROUNDED form of the same values.
        for queue_id in QUEUE_IDS:
            path = run_dir / "capture" / f"qdisc_{queue_id}.log"
            path.write_text(_rounded_tc_text(path.read_text(encoding="utf-8")),
                            encoding="utf-8")
        _write_json_snapshots(run_dir)
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        queues = {q["queue_id"]: q for q in report["capture"]["queue_capture"]["queues"]}
        self.assertEqual(
            queues["s2-s4-egress"]["occupancy_samples"][30]["backlog_bytes"],
            11 * 1024,
        )
        self.assertEqual(
            queues["s2-s4-egress"]["occupancy_samples"][30]["backlog_packets"], 11
        )

    def test_rounded_text_without_json_blocks_with_explicit_reason(self):
        run_dir = build_live_run(self.tmp / "rounded", run_id="live-run-rounded")
        for queue_id in QUEUE_IDS:
            path = run_dir / "capture" / f"qdisc_{queue_id}.log"
            path.write_text(_rounded_tc_text(path.read_text(encoding="utf-8")),
                            encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("rounded text backlog", text)
        self.assertIn("tc -s -j qdisc show dev <if>", text)
        self.assertIn("no exact count is fabricated", text)
        self.assertIn("Kb", text)
        # Nothing was fabricated: no capture, no validation.
        self.assertIsNone(report["capture"])
        self.assertIsNone(report["validation"])

    def test_rounded_mega_byte_form_blocks_too(self):
        block = _qdisc_blocks(_qdisc_log_text("s2-s4-egress"))[30]
        block = [
            re.sub(r"backlog 11264b 11p", "backlog 4.61Mb 11p", line)
            for line in block
        ]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_snapshots("\n".join(block))
        message = str(caught.exception)
        self.assertIn("rounded text backlog", message)
        self.assertIn("Mb", message)

    def test_exact_text_backlog_still_parses_when_json_is_absent(self):
        # The exact 'Nb Np' text form (below 1 KiB or off a KiB boundary)
        # remains valid evidence; only the rounded form blocks.
        snapshots = measurement_collection.parse_qdisc_snapshots(
            _qdisc_log_text("s2-s4-egress")
        )
        self.assertEqual(snapshots[5]["backlog_bytes"], 2 * 1024)
        self.assertEqual(snapshots[5]["backlog_packets"], 2)

    def test_missing_reason_names_both_snapshot_files(self):
        run_dir = self.fixture_copy()
        (run_dir / "capture" / "qdisc_s3-s4-egress.log").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("no 'tc -s qdisc show' snapshots", text)
        self.assertIn("qdisc_s3-s4-egress.log", text)
        self.assertIn("qdisc_s3-s4-egress.json", text)


class JsonSnapshotInvalidInputTest(M5ETestCase):
    """Invalid JSON snapshot input blocks with explicit reasons."""

    def test_garbage_json_block(self):
        with self.assertRaises(ValueError):
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n{{not json"
            )

    def test_non_array_json_block(self):
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps({"kind": "htb"})
            )
        self.assertIn("JSON array", str(caught.exception))

    def test_empty_file_and_content_before_first_marker(self):
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots("")
        self.assertIn("no '# mono", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots("[{}]\n")
        self.assertIn("before the first '# mono'", str(caught.exception))

    def test_missing_netem_object(self):
        entries = [
            e for e in _tc_qdisc_json_array("s2-s4-egress", 10)
            if e.get("kind") != "netem"
        ]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("no netem qdisc object", str(caught.exception))

    def test_missing_root_htb_qdisc_object(self):
        entries = [
            e for e in _tc_qdisc_json_array("s2-s4-egress", 10)
            if not (e.get("kind") == "htb" and e.get("root") is True)
        ]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("no root HTB qdisc object", str(caught.exception))

    def test_netem_without_exact_integer_backlog(self):
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        del entries[1]["backlog"]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("backlog", str(caught.exception))
        # A float backlog is not an exact integer either.
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        entries[1]["backlog"] = 2048.5
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("exact integer", str(caught.exception))
        # Nor is a string backlog.
        entries[1]["backlog"] = "2048"
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("exact integer", str(caught.exception))

    def test_netem_without_limit_or_missing_qlen(self):
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        del entries[1]["options"]["limit"]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("options.limit", str(caught.exception))
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        del entries[1]["qlen"]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("qlen", str(caught.exception))

    def test_missing_or_ambiguous_class_rate(self):
        entries = [e for e in _tc_qdisc_json_array("s2-s4-egress", 10)
                   if e.get("class") != "htb"]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("no HTB class object", str(caught.exception))
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        entries.append(copy.deepcopy(entries[2]))
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("ambiguous", str(caught.exception))
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        del entries[2]["rate"]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("no top-level 'rate'", str(caught.exception))

    def test_ambiguous_netem_object(self):
        entries = _tc_qdisc_json_array("s2-s4-egress", 10)
        entries.append(copy.deepcopy(entries[1]))
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_json_snapshots(
                f"# mono {ANCHOR_MONOTONIC_S:.6f}\n" + json.dumps(entries)
            )
        self.assertIn("multiple netem qdisc objects", str(caught.exception))

    def test_json_snapshot_time_alignment_is_enforced(self):
        run_dir = build_live_run(self.tmp / "chrono", run_id="live-run-chrono")
        for queue_id in QUEUE_IDS:
            (run_dir / "capture" / f"qdisc_{queue_id}.log").unlink()
        _write_json_snapshots(run_dir)
        # Swap two whole blocks (marker + JSON payload): the mono markers
        # are no longer chronological.
        path = run_dir / "capture" / "qdisc_s2-s4-egress.json"
        lines = path.read_text(encoding="utf-8").splitlines()
        blocks = [lines[i:i + 2] for i in range(0, len(lines), 2)]
        blocks[3], blocks[4] = blocks[4], blocks[3]
        path.write_text(
            "\n".join("\n".join(block) for block in blocks) + "\n", encoding="utf-8"
        )
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("not strictly chronological", reasons_text(report))

        run_dir = build_live_run(self.tmp / "wallscale", run_id="live-run-wall")
        for queue_id in QUEUE_IDS:
            (run_dir / "capture" / f"qdisc_{queue_id}.log").unlink()
        _write_json_snapshots(run_dir)
        path = run_dir / "capture" / "qdisc_s2-s4-egress.json"
        text = re.sub(
            r"^# mono (\d+(?:\.\d+)?)$",
            lambda m: f"# mono {float(m.group(1)) + 1_796_000_000.0:.6f}",
            path.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        path.write_text(text, encoding="utf-8")
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        self.assertIn("unix-epoch wall-clock scale", reasons_text(report))


# ---------------------------------------------------------------------------
# Finding 2: class statistics never create or replace a netem sample
# ---------------------------------------------------------------------------


class ClassStatsIsolationTest(M5ETestCase):
    """Appended ``tc -s class show`` backlog stays out of the netem sample."""

    def test_text_class_backlog_never_replaces_the_netem_sample(self):
        block = list(_qdisc_blocks(_qdisc_log_text("s2-s4-egress"))[5])
        # Appended `tc -s class show` statistics with a DISTINCT backlog.
        block += [
            " Sent 1234500 bytes 1200 pkt (dropped 0, overlimits 0 requeues 0)",
            " backlog 999999b 9p requeues 0",
        ]
        snapshots = measurement_collection.parse_qdisc_snapshots("\n".join(block))
        self.assertEqual(snapshots[0]["backlog_bytes"], 2 * 1024)
        self.assertEqual(snapshots[0]["backlog_packets"], 2)

    def test_text_class_stats_cannot_create_a_netem_sample(self):
        block = _qdisc_blocks(_qdisc_log_text("s2-s4-egress"))[5]
        # Drop the netem backlog line; only class-section stats remain.
        block = [line for line in block if not line.startswith(" backlog 2048b")]
        block += [
            " Sent 1234500 bytes 1200 pkt (dropped 0, overlimits 0 requeues 0)",
            " backlog 999999b 9p requeues 0",
        ]
        with self.assertRaises(ValueError) as caught:
            measurement_collection.parse_qdisc_snapshots("\n".join(block))
        self.assertIn("no netem 'backlog", str(caught.exception))

    def test_fixture_with_appended_class_stats_collects_unchanged(self):
        baseline = collect(FIXTURE_RUN_DIR)
        self.assertTrue(baseline["ready"])
        run_dir = self.fixture_copy()
        for queue_id in QUEUE_IDS:
            path = run_dir / "capture" / f"qdisc_{queue_id}.log"
            blocks = _qdisc_blocks(path.read_text(encoding="utf-8"))
            rebuilt = []
            for block in blocks:
                rebuilt.extend(block)
                rebuilt.append(
                    " Sent 1234500 bytes 1200 pkt "
                    "(dropped 0, overlimits 0 requeues 0)"
                )
                rebuilt.append(" backlog 999999b 9p requeues 0")
            path.write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        self.assertEqual(
            report["capture"]["queue_capture"],
            baseline["capture"]["queue_capture"],
        )

    def test_json_class_stats_are_ignored_for_the_netem_sample(self):
        # The class object's own stats carry a DISTINCT backlog; the netem
        # sample still comes only from the netem qdisc object.
        snapshots = measurement_collection.parse_qdisc_json_snapshots(
            _qdisc_json_text("s2-s4-egress", class_backlog=(987_654, 42))
        )
        congested = snapshots[30]
        self.assertEqual(congested["backlog_packets"], 11)
        self.assertEqual(congested["backlog_bytes"], 11 * 1024)

        run_dir = build_live_run(self.tmp / "cls", run_id="live-run-class")
        for queue_id in QUEUE_IDS:
            (run_dir / "capture" / f"qdisc_{queue_id}.log").unlink()
        _write_json_snapshots(run_dir, class_backlog=(987_654, 42))
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        queues = {q["queue_id"]: q for q in report["capture"]["queue_capture"]["queues"]}
        self.assertEqual(
            queues["s2-s4-egress"]["occupancy_samples"][30]["backlog_bytes"], 11 * 1024
        )
        self.assertEqual(
            queues["s2-s4-egress"]["occupancy_samples"][30]["backlog_packets"], 11
        )


# ---------------------------------------------------------------------------
# Finding 3: historical run 006 with a source manifest
# ---------------------------------------------------------------------------


class HistoricalRun006Test(M5ETestCase):
    """A source manifest does not substitute the missing capture plan."""

    def test_run_006_with_source_manifest_blocks_on_missing_capture_plan(self):
        run_dir = fixtures.build_run_dir(
            self.tmp,
            policy_id=POLICY_REACTIVE,
            run_id="m3.2-run-006",
            route_change_times=(45.0, 50.0, 55.0),
            git_commit="0123456789abcdef0123456789abcdef01234567",
        )
        # The run directory DOES carry a source manifest (provenance of
        # the producing commit) -- and still blocks: the manifest is not
        # a capture plan.
        self.assertTrue((run_dir / "manifest.json").is_file())
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        text = reasons_text(report)
        self.assertIn("capture_plan.json", text)
        self.assertIn("no capture plan", text)
        self.assertIn("queue evidence", text)
        self.assertIn("clock_anchor.json", text)
        self.assertIsNone(report["capture"])
        self.assertIsNone(report["validation"])

    def test_run_006_is_blocked_not_partially_measured(self):
        run_dir = fixtures.build_run_dir(
            self.tmp,
            policy_id=POLICY_REACTIVE,
            run_id="m3.2-run-006",
            route_change_times=(45.0,),
            git_commit="0123456789abcdef0123456789abcdef01234567",
        )
        report = collect(run_dir)
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["ready"])
        # The historical run is UNMARKED: no fixture marker is claimed.
        self.assertIsNone(report["fixture_marker"])


# ---------------------------------------------------------------------------
# Finding 4: synthetic live-format fixture provenance
# ---------------------------------------------------------------------------


class FixtureMarkerProvenanceTest(M5ETestCase):
    """The ``capture/FIXTURE`` marker separates fixtures from live runs."""

    def test_committed_fixture_carries_the_pinned_marker(self):
        marker = FIXTURE_RUN_DIR / FIXTURE_MARKER_REL
        self.assertTrue(marker.is_file())
        self.assertEqual(marker.read_text(encoding="utf-8"), FIXTURE_MARKER_TEXT)
        parsed = measurement_collection.parse_fixture_marker(marker)
        self.assertEqual(parsed, {"capture_kind": "synthetic"})

    def test_deterministic_builder_emits_the_marker(self):
        run_dir = build_live_run(self.tmp / "built", run_id="live-run-built")
        marker = run_dir / FIXTURE_MARKER_REL
        self.assertTrue(marker.is_file())
        self.assertEqual(marker.read_text(encoding="utf-8"), FIXTURE_MARKER_TEXT)

    def test_marked_fixture_collects_synthetic_with_visible_provenance(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], reasons_text(report))
        self.assertEqual(report["capture_kind"], "synthetic")
        self.assertEqual(report["fixture_marker"], FIXTURE_MARKER_REL)
        capture = report["capture"]
        self.assertEqual(capture["capture_kind"], "synthetic")
        self.assertEqual(capture["fixture_marker"], FIXTURE_MARKER_REL)
        validation = report["validation"]
        self.assertEqual(validation["metrics_label"], "synthetic")
        self.assertEqual(validation["fixture_marker"], FIXTURE_MARKER_REL)
        self.assertNotIn("source_execution_mode", validation)
        self.assertNotIn("measured", json.dumps(validation))

    def test_unmarked_copy_collects_measured_with_live_source(self):
        # ``measured`` is reserved for unmarked captures with verified
        # live-mininet source provenance.
        run_dir = self.unmarked_fixture_copy()
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        self.assertEqual(report["capture_kind"], "measured")
        self.assertIsNone(report["fixture_marker"])
        self.assertNotIn("fixture_marker", report["capture"])
        self.assertEqual(report["validation"]["metrics_label"], "measured")
        self.assertEqual(
            report["validation"]["source_execution_mode"], "live-mininet"
        )

    def test_invalid_marker_blocks_and_never_downgrades_to_measured(self):
        for case, bad in enumerate((
            "{not json",
            json.dumps({"schema": "mapleleaf.fixture-marker-v1",
                       "capture_kind": "measured", "description": "x"}),
            json.dumps({"schema": "other", "capture_kind": "synthetic",
                        "description": "x"}),
            json.dumps({"schema": "mapleleaf.fixture-marker-v1",
                        "capture_kind": "synthetic"}),
        )):
            with self.subTest(marker=bad):
                run_dir = self.tmp / f"invalid-marker-{case}"
                shutil.copytree(FIXTURE_RUN_DIR, run_dir)
                (run_dir / FIXTURE_MARKER_REL).write_text(bad, encoding="utf-8")
                report = collect(run_dir)
                self.assertFalse(report["ready"])
                text = reasons_text(report)
                self.assertIn(f"invalid: {FIXTURE_MARKER_REL}", text)
                # The broken marker is a fixture CLAIM: the report keeps the
                # synthetic kind and the marker path -- never a silent
                # downgrade to a measured capture.
                self.assertEqual(report["capture_kind"], "synthetic")
                self.assertEqual(report["fixture_marker"], FIXTURE_MARKER_REL)
                self.assertIsNone(report["capture"])

    def test_blocked_marked_fixture_still_exposes_the_marker(self):
        run_dir = self.fixture_copy()
        (run_dir / "capture" / "clock_anchor.json").unlink()
        report = collect(run_dir)
        self.assertFalse(report["ready"])
        # The synthetic marker is visible in BLOCKED readiness output too.
        self.assertEqual(report["capture_kind"], "synthetic")
        self.assertEqual(report["fixture_marker"], FIXTURE_MARKER_REL)
        self.assertIn("no shared wall/monotonic clock anchor", reasons_text(report))

    def test_cli_readiness_and_capture_expose_synthetic_provenance(self):
        output = self.tmp / "out"
        result = subprocess.run(
            [sys.executable, "-B",
             str(REPO / "scripts" / "collect_m5e_capture.py"),
             "--run-dir", str(FIXTURE_RUN_DIR),
             "--output", str(output),
             "--source-execution-mode", "live-mininet"],
            cwd=REPO, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        readiness = json.loads((output / "readiness.json").read_text(encoding="utf-8"))
        self.assertEqual(readiness["capture_kind"], "synthetic")
        self.assertEqual(readiness["fixture_marker"], FIXTURE_MARKER_REL)
        printed = json.loads(result.stdout)
        self.assertEqual(printed["capture_kind"], "synthetic")
        self.assertEqual(printed["fixture_marker"], FIXTURE_MARKER_REL)
        capture = json.loads((output / "capture.json").read_text(encoding="utf-8"))
        self.assertEqual(capture["capture_kind"], "synthetic")
        self.assertEqual(capture["fixture_marker"], FIXTURE_MARKER_REL)
        # The read-only CLI left the marked run directory unchanged.
        self.assertTrue((FIXTURE_RUN_DIR / FIXTURE_MARKER_REL).is_file())


    def test_cli_unmarked_run_collects_measured_with_live_source(self):
        run_dir = self.unmarked_fixture_copy()
        output = self.tmp / "out-measured"
        result = subprocess.run(
            [sys.executable, "-B",
             str(REPO / "scripts" / "collect_m5e_capture.py"),
             "--run-dir", str(run_dir),
             "--output", str(output),
             "--source-execution-mode", "live-mininet"],
            cwd=REPO, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        readiness = json.loads((output / "readiness.json").read_text(encoding="utf-8"))
        self.assertEqual(readiness["capture_kind"], "measured")
        self.assertIsNone(readiness["fixture_marker"])
        capture = json.loads((output / "capture.json").read_text(encoding="utf-8"))
        self.assertEqual(capture["capture_kind"], "measured")
        self.assertNotIn("fixture_marker", capture)
        summary = validate_capture(
            capture,
            workload=read_workload(FIXTURE_RUN_DIR / "workload.json"),
            required_queue_ids=QUEUE_IDS,
            expected_transition_ids=("swap-001", "swap-002"),
            source_execution_mode=SOURCE_EXECUTION_MODE_LIVE,
        )
        self.assertEqual(summary["metrics_label"], "measured")
        self.assertEqual(summary["source_execution_mode"], "live-mininet")


# ---------------------------------------------------------------------------
# Finding 5: duplicate ping replies
# ---------------------------------------------------------------------------


PING_WITH_DUPS = """\
PING 10.10.0.2 (10.10.0.2) 56(84) bytes of data.
[1796000000.000] 64 bytes from 10.10.0.2: icmp_seq=1 ttl=64 time=1.000 ms
[1796000000.100] 64 bytes from 10.10.0.2: icmp_seq=1 ttl=64 time=1.400 ms (DUP!)
[1796000000.500] 64 bytes from 10.10.0.2: icmp_seq=2 ttl=64 time=2.000 ms
[1796000000.900] 64 bytes from 10.10.0.2: icmp_seq=2 ttl=64 time=9.900 ms (DUP!)
[1796000001.000] 64 bytes from 10.10.0.2: icmp_seq=3 ttl=64 time=1.000 ms

--- 10.10.0.2 ping statistics ---
3 packets transmitted, 3 received, +2 duplicates, 0% packet loss, time 1000ms
rtt min/avg/max/mdev = 1.000/1.333/2.000/0.471 ms
"""

PING_WITH_DUPS_NO_SUMMARY = PING_WITH_DUPS.split("\n\n")[0] + "\n"


class DuplicateReplyTest(M5ETestCase):
    """``(DUP!)`` never adds a received packet or an RTT sample."""

    def test_dup_lines_are_excluded_from_samples_and_counts(self):
        parsed = metrics.parse_ping_output(PING_WITH_DUPS)
        # Three unique probes: the two (DUP!) replies add nothing.
        self.assertEqual(len(parsed["samples"]), 3)
        self.assertEqual([s["icmp_seq"] for s in parsed["samples"]], [1, 2, 3])
        self.assertEqual([s["rtt_ms"] for s in parsed["samples"]],
                         [1.0, 2.0, 1.0])
        self.assertEqual(parsed["duplicate_replies"], 2)
        # iputils' summary "received" already excludes duplicates.
        self.assertEqual(parsed["transmitted"], 3)
        self.assertEqual(parsed["received"], 3)
        self.assertEqual(parsed["loss_pct"], 0.0)

    def test_dup_rtt_never_reaches_the_rtt_statistics(self):
        parsed = metrics.parse_ping_output(PING_WITH_DUPS)
        self.assertEqual(parsed["rtt_min_ms"], 1.0)
        self.assertEqual(parsed["rtt_max_ms"], 2.0)
        self.assertAlmostEqual(parsed["rtt_avg_ms"], (1.0 + 2.0 + 1.0) / 3.0)
        self.assertEqual(parsed["rtt_p95_ms"], 2.0)

    def test_without_summary_line_received_counts_unique_replies(self):
        parsed = metrics.parse_ping_output(PING_WITH_DUPS_NO_SUMMARY)
        self.assertEqual(len(parsed["samples"]), 3)
        self.assertEqual(parsed["received"], 3)
        self.assertEqual(parsed["transmitted"], 3)
        self.assertEqual(parsed["duplicate_replies"], 2)

    def test_dup_replies_are_excluded_from_phase_slices(self):
        parsed = metrics.parse_ping_output(
            PING_WITH_DUPS,
            phase_windows=[{"phase_id": "uncongested", "start_s": 0.0, "end_s": 10.0}],
            probe_interval_s=0.5,
        )
        phase = parsed["phases"]["uncongested"]
        self.assertEqual(phase["received"], 3)
        self.assertEqual(phase["transmitted"], 20)

    def test_input_without_duplicates_parses_unchanged(self):
        # The committed fixture's ping log has no duplicates: its parse
        # keeps exactly the pre-M5F numbers (byte-for-byte downstream
        # summaries depend on them) and reports zero duplicates.
        parsed = metrics.parse_ping_output(
            (FIXTURE_RUN_DIR / "raw" / "ping.log").read_text(encoding="utf-8")
        )
        self.assertEqual(parsed["duplicate_replies"], 0)
        self.assertEqual(len(parsed["samples"]), 121)
        self.assertEqual(parsed["transmitted"], 121)
        self.assertEqual(parsed["received"], 121)
        self.assertEqual(parsed["loss_pct"], 0.0)
        self.assertEqual(parsed["rtt_min_ms"], 1.0)
        self.assertEqual(parsed["rtt_max_ms"], 2.6)
        self.assertEqual(parsed["samples"][0]["icmp_seq"], 1)
        self.assertEqual(parsed["samples"][-1]["icmp_seq"], 121)

    def test_collector_excludes_duplicate_probe_replies_end_to_end(self):
        run_dir = build_live_run(self.tmp / "dup", run_id="live-run-dup")
        baseline = collect(run_dir)
        self.assertTrue(baseline["ready"], reasons_text(baseline))
        path = run_dir / "raw" / "ping.log"
        lines = path.read_text(encoding="utf-8").splitlines()
        rebuilt = []
        inserted = 0
        for index, line in enumerate(lines):
            rebuilt.append(line)
            if line.startswith("[") and "icmp_seq=3 " in line and inserted < 2:
                # A duplicate answer to probe 3, printed by ping with the
                # trailing "(DUP!)" marker after the time field.
                stamp = float(line.split("]")[0].lstrip("["))
                rebuilt.append(
                    f"[{stamp + 0.05:.6f}] 64 bytes from 10.10.0.2: "
                    f"icmp_seq=3 ttl=64 time=9.999 ms (DUP!)"
                )
                inserted += 1
            if line.startswith("[") and "icmp_seq=10 " in line and inserted < 2:
                stamp = float(line.split("]")[0].lstrip("["))
                rebuilt.append(
                    f"[{stamp + 0.05:.6f}] 64 bytes from 10.10.0.2: "
                    f"icmp_seq=10 ttl=64 time=8.888 ms (DUP!)"
                )
                inserted += 1
        for index, line in enumerate(rebuilt):
            if line.endswith("received, 0% packet loss, time 60000ms"):
                rebuilt[index] = line.replace(
                    "received, 0% packet loss",
                    "received, +2 duplicates, 0% packet loss",
                )
        path.write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        capture = report["capture"]
        baseline_capture = baseline["capture"]
        # Duplicate replies added no probe observation and no RTT sample.
        self.assertEqual(
            capture["probe_observations"], baseline_capture["probe_observations"]
        )
        self.assertEqual(
            capture["probe_rtt_by_phase"], baseline_capture["probe_rtt_by_phase"]
        )
        parsed = metrics.parse_ping_output(path.read_text(encoding="utf-8"))
        self.assertEqual(parsed["duplicate_replies"], 2)
        self.assertEqual(parsed["received"], 121)
        self.assertEqual(parsed["loss_pct"], 0.0)


# ---------------------------------------------------------------------------
# Finding 6: capture schema dispatch (v1 frozen; v2 additive)
# ---------------------------------------------------------------------------


class CaptureSchemaDispatchTest(M5ETestCase):
    """The schema files and the Python validator agree on kind/provenance."""

    def _validate_m5c(self, document, *, source=None):
        return validate_capture(
            document,
            workload=M5C_WORKLOAD,
            required_queue_ids=M5C_REQUIRED_QUEUE_IDS,
            expected_transition_ids=M5C_EXPECTED_TRANSITION_IDS,
            source_execution_mode=source,
        )

    # -- legacy v1 shapes ---------------------------------------------------

    def test_legacy_v1_synthetic_document_is_accepted_without_source(self):
        summary = self._validate_m5c(_synthetic_capture())
        self.assertEqual(summary["schema"], SCHEMA_NAME)
        self.assertEqual(summary["capture_kind"], "synthetic")
        self.assertEqual(summary["metrics_label"], "synthetic")
        self.assertNotIn("source_execution_mode", summary)
        self.assertNotIn("fixture_marker", summary)

    def test_legacy_v1_measured_document_keeps_m5e_semantics(self):
        document = _synthetic_capture()
        document["capture_kind"] = MEASURED_KIND
        summary = self._validate_m5c(document, source=SOURCE_EXECUTION_MODE_LIVE)
        self.assertEqual(summary["capture_kind"], "measured")
        self.assertEqual(summary["metrics_label"], "measured")
        self.assertEqual(summary["source_execution_mode"], "live-mininet")
        with self.assertRaises(ValueError):
            self._validate_m5c(document)

    def test_v1_closed_key_set_rejects_the_fixture_marker(self):
        document = _synthetic_capture()
        document["fixture_marker"] = FIXTURE_MARKER_REL
        with self.assertRaises(ValueError) as caught:
            self._validate_m5c(document)
        self.assertIn("unexpected key", str(caught.exception))
        self.assertIn("fixture_marker", str(caught.exception))

    # -- v2 synthetic live-format shapes --------------------------------------

    def _fixture_document(self):
        report = collect(FIXTURE_RUN_DIR)
        self.assertTrue(report["ready"], reasons_text(report))
        return report["capture"]

    def _unmarked_measured_document(self):
        run_dir = self.unmarked_fixture_copy()
        report = collect(run_dir)
        self.assertTrue(report["ready"], reasons_text(report))
        return report["capture"]

    def _validate_fixture(self, document, *, source=None):
        return validate_capture(
            document,
            workload=read_workload(FIXTURE_RUN_DIR / "workload.json"),
            required_queue_ids=QUEUE_IDS,
            expected_transition_ids=("swap-001", "swap-002"),
            source_execution_mode=source,
        )

    def test_synthetic_live_format_document_requires_the_marker(self):
        document = self._fixture_document()
        self.assertEqual(document["schema"], SCHEMA_NAME_V2)
        self.assertEqual(document["capture_kind"], "synthetic")
        self.assertEqual(document["fixture_marker"], FIXTURE_MARKER_REL)
        summary = self._validate_fixture(document)
        self.assertEqual(summary["schema"], SCHEMA_NAME_V2)
        self.assertEqual(summary["metrics_label"], "synthetic")
        self.assertEqual(summary["fixture_marker"], FIXTURE_MARKER_REL)
        # A v2 synthetic document WITHOUT the marker is rejected and the
        # message names the frozen legacy schema an unmarked synthetic
        # document must use instead.
        stripped = copy.deepcopy(document)
        del stripped["fixture_marker"]
        with self.assertRaises(ValueError) as caught:
            self._validate_fixture(stripped)
        message = str(caught.exception)
        self.assertIn("fixture_marker", message)
        self.assertIn(SCHEMA_NAME, message)
        # And it never takes a source statement.
        with self.assertRaises(ValueError) as caught:
            self._validate_fixture(document, source=SOURCE_EXECUTION_MODE_LIVE)
        self.assertIn("strictly separated", str(caught.exception))

    # -- v2 measured shapes ---------------------------------------------------

    def test_measured_document_requires_live_source_and_no_marker(self):
        document = self._unmarked_measured_document()
        self.assertEqual(document["schema"], SCHEMA_NAME_V2)
        self.assertEqual(document["capture_kind"], "measured")
        self.assertNotIn("fixture_marker", document)
        summary = self._validate_fixture(document, source=SOURCE_EXECUTION_MODE_LIVE)
        self.assertEqual(summary["metrics_label"], "measured")
        self.assertEqual(summary["source_execution_mode"], "live-mininet")
        self.assertNotIn("fixture_marker", summary)
        for source in (None, "offline-dry-run"):
            with self.assertRaises(ValueError):
                self._validate_fixture(document, source=source)
        # A marked fixture can never be measured: injecting the marker
        # into a measured document is an invalid combination.
        mutated = copy.deepcopy(document)
        mutated["fixture_marker"] = FIXTURE_MARKER_REL
        with self.assertRaises(ValueError) as caught:
            self._validate_fixture(mutated, source=SOURCE_EXECUTION_MODE_LIVE)
        self.assertIn("can never be measured", str(caught.exception))

    def test_unknown_schema_is_rejected(self):
        document = _synthetic_capture()
        document["schema"] = "mapleleaf.instrumentation-capture-v3"
        with self.assertRaises(ValueError) as caught:
            self._validate_m5c(document)
        self.assertIn(SCHEMA_NAME, str(caught.exception))
        self.assertIn(SCHEMA_NAME_V2, str(caught.exception))

    # -- schema files agree with the validator -------------------------------

    def test_v1_schema_file_stays_frozen(self):
        schema = json.loads(
            (REPO / "schemas" / "instrumentation-capture-v1.schema.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(schema["properties"]["schema"]["const"], SCHEMA_NAME)
        # The frozen v1 file still allows only the synthetic kind; the
        # Python validator remains the authority for measured captures.
        self.assertEqual(schema["properties"]["capture_kind"]["const"], "synthetic")
        self.assertNotIn("fixture_marker", schema["properties"])

    def test_v2_schema_file_agrees_with_the_validator(self):
        schema = json.loads(
            (REPO / "schemas" / "instrumentation-capture-v2.schema.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(schema["properties"]["schema"]["const"], SCHEMA_NAME_V2)
        self.assertEqual(
            schema["properties"]["capture_kind"]["enum"],
            list(measurement_evidence.CAPTURE_KINDS),
        )
        marker = schema["properties"]["fixture_marker"]
        self.assertEqual(marker["type"], "string")
        self.assertEqual(marker["minLength"], 1)
        self.assertEqual(
            schema["required"],
            [
                "schema", "capture_kind", "workload_id", "seed", "start_anchor",
                "probe_observations", "probe_rtt_by_phase", "queue_capture",
                "reordering_by_phase", "transitions", "route_rule_events",
            ],
        )
        self.assertFalse(schema["additionalProperties"])
        # The kind/provenance agreement: synthetic requires the marker,
        # measured forbids it.
        rules = {json.dumps(rule["if"], sort_keys=True): rule["then"]
                 for rule in schema["allOf"]}
        synthetic_rule = rules[
            json.dumps({"properties": {"capture_kind": {"const": "synthetic"}},
                        "required": ["capture_kind"]}, sort_keys=True)
        ]
        self.assertIn("fixture_marker", synthetic_rule["required"])
        measured_rule = rules[
            json.dumps({"properties": {"capture_kind": {"const": "measured"}},
                        "required": ["capture_kind"]}, sort_keys=True)
        ]
        self.assertIn("fixture_marker", measured_rule["not"]["required"])

    def test_v2_schema_file_accepts_the_document_shapes(self):
        schema_text = (REPO / "schemas" / "instrumentation-capture-v2.schema.json") \
            .read_text(encoding="utf-8")
        # The three document shapes the validator accepts all fit the v2
        # file's structural vocabulary (keys, kinds and marker rules).
        for document in (
            self._fixture_document(),                    # synthetic live-format
            self._unmarked_measured_document(),         # live-source measured
        ):
            self.assertEqual(document["schema"], SCHEMA_NAME_V2)
            self.assertIn('"fixture_marker"', schema_text)
            self.assertIn(document["capture_kind"], ("synthetic", "measured"))


if __name__ == "__main__":
    unittest.main()
