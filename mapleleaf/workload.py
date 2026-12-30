"""Deterministic synthetic UDP workloads for MapleLeaf routing experiments.

Overview
========

This module generates the versioned, JSON-compatible workload documents used
by MapleLeaf experiments (schema family ``mapleleaf.workload-v1``, workload
identity ``diamond-baseline-udp-v1``).  A workload drives ``h1 -> h2`` traffic
through the diamond topology in two phases:

``uncongested``
    Every flow runs at a reduced offered rate, so the total offered ``h1 ->
    h2`` rate stays *below* the reference bottleneck rate and the phase
    delivers traffic end to end.

``congested``
    Every flow runs at a raised offered rate, so the total offered ``h1 ->
    h2`` rate is *above* the reference bottleneck rate and the phase
    exercises the bottleneck link.

The default reference bottleneck rate is 10,000,000 bit/s, the rate of the
selected ``s2-s4`` link on the ``diamond-v1`` topology used by the M2
baseline.  The workload document itself records only that reference rate; the
experiment manifest (``mapleleaf.manifest``) records the topology identity
(``diamond-v1``), endpoints, and routes.

Determinism
===========

``generate_workload(seed)`` is a pure function.  All derived values use an
explicitly stable derivation rather than a random stream, so workloads are
reproducible across processes, platforms, and Python versions::

    payload := ascii("mapleleaf.workload-v1|diamond-baseline-udp-v1|{seed}|{context}")
    value   := big-endian integer of the first 8 bytes of sha256(payload)
    index   := value % (span + 1)
    rate    := low + index * quantum

Only the offered rates are derived from the seed.  Timings, flow IDs, flow
endpoints, ports, and packet sizes are constants, so schedules overlay cleanly
across seeds and runs remain directly comparable.

Offered-rate bands
==================

Per-flow offered rates are drawn from bands written as exact fractions of the
reference bottleneck rate ``b``:

============ ========================== =========================== ========================
Phase        Per-flow band              Total (FLOW_COUNT flows)    Invariant
============ ========================== =========================== ========================
uncongested  ``[b/10, 2b/10]``          ``[0.4b, 0.8b]``            total ``< b`` for all seeds
congested    ``[3b/10, 4b/10]``         ``[1.2b, 1.6b]``            total ``> b`` for all seeds
============ ========================== =========================== ========================

Rates are quantised to ``max(1, b // 200)`` bit/s (50,000 bit/s at the default
``b = 10,000,000``), which yields round numbers that map directly onto
iperf3's ``-b`` flag.

Timeline
========

All times are integer seconds relative to run start (``time_origin`` is
``run-start``: the moment the runner starts the trial clock once the topology
is up and the controller has connected)::

    0s   .......... setup margin (controller connection, route installation)
    10s  ........ ..uncongested phase begins
    30s  .......... uncongested phase ends; drain gap
    40s  .......... congested phase begins
    60s  .......... congested phase ends; trial ends

Mininet mapping
===============

The representation maps directly onto future Mininet/iperf3 tooling.  One iperf3
UDP client runs per flow per phase, started ``start_s`` seconds after run
start (for example with ``sleep <start_s>`` in a runner script), against one
server per flow on ``h2``::

    h2:  iperf3 -s -p <dst_port> -1
    h1:  iperf3 -u -c <h2 address> -p <dst_port> -b <offered_rate_bps> \
              -l <packet_size_bytes> -t <duration_s>

UDP was chosen because its offered load is countable: the sender emits
fixed-size packets at the requested rate, so packets sent, packets received,
and loss are all directly countable, and the offered load is independent of
network state (unlike TCP, which self-clocks to congestion and would make
"offered load above the bottleneck rate" uncontrolled).  The expected packet
count per flow per phase is ``offered_rate_bps * duration_s / (8 *
packet_size_bytes)``.

Units
=====

- Times: integer seconds relative to run start (``time_unit: "second"``,
  ``time_origin: "run-start"``).
- Rates: integer bits per second (``rate_unit: "bit/s"``).
- Packet sizes: integer bytes (``packet_size_unit: "byte"``).
- Seeds: explicit integers in ``[MIN_SEED, MAX_SEED]`` (``0`` to ``2**63 - 1``).

Validation and I/O
=================

``validate_workload`` implements the same checks as
``schemas/workload-v1.schema.json`` (JSON Schema draft 2020-12) using only the
standard library, so workload documents can be validated offline with no
schema-validator dependency.  ``workload_json_text`` / ``write_workload`` /
``read_workload`` serialise documents deterministically (pretty-printed,
sorted keys, trailing newline) so files are diffable and their sha256 digests
are stable for manifest fingerprinting.

This module is part of the M2A offline baseline: standard library only, no
network access, no emulation, and no imports from the topology worker.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, NoReturn

__all__ = [
    "WorkloadValidationError",
    "generate_workload",
    "validate_workload",
    "workload_json_text",
    "write_workload",
    "read_workload",
    "BASE_UDP_PORT",
    "CONGESTED_END_S",
    "CONGESTED_START_S",
    "DEFAULT_BOTTLENECK_BPS",
    "DEFAULT_PACKET_SIZE_BYTES",
    "ENDPOINT_DST",
    "ENDPOINT_SRC",
    "FLOW_COUNT",
    "FLOW_IDS",
    "INTER_PHASE_GAP_S",
    "MAX_BOTTLENECK_BPS",
    "MAX_DST_PORT",
    "MAX_PACKET_SIZE_BYTES",
    "MAX_SEED",
    "MIN_BOTTLENECK_BPS",
    "MIN_DST_PORT",
    "MIN_PACKET_SIZE_BYTES",
    "MIN_SEED",
    "PACKET_SIZE_UNIT",
    "PHASE_DURATION_S",
    "PHASE_IDS",
    "PROTOCOL",
    "RATE_UNIT",
    "SCHEMA_NAME",
    "SETUP_MARGIN_S",
    "TIME_ORIGIN",
    "TIME_UNIT",
    "TRIAL_DURATION_S",
    "UNCONGESTED_END_S",
    "UNCONGESTED_START_S",
    "WORKLOAD_ID",
    "WORKLOAD_VERSION",
]

# --- Schema family and workload identity -------------------------------------

SCHEMA_NAME = "mapleleaf.workload-v1"
WORKLOAD_ID = "diamond-baseline-udp-v1"
WORKLOAD_VERSION = 1

# --- Protocol and units -------------------------------------------------------

PROTOCOL = "udp"
TIME_UNIT = "second"
TIME_ORIGIN = "run-start"
RATE_UNIT = "bit/s"
PACKET_SIZE_UNIT = "byte"

# --- Seeds ---------------------------------------------------------------------

MIN_SEED = 0
MAX_SEED = 2**63 - 1

# --- Trial timeline (integer seconds relative to run start) --------------------

SETUP_MARGIN_S = 10
PHASE_DURATION_S = 20
INTER_PHASE_GAP_S = 10
UNCONGESTED_START_S = SETUP_MARGIN_S
UNCONGESTED_END_S = UNCONGESTED_START_S + PHASE_DURATION_S
CONGESTED_START_S = UNCONGESTED_END_S + INTER_PHASE_GAP_S
CONGESTED_END_S = CONGESTED_START_S + PHASE_DURATION_S
TRIAL_DURATION_S = CONGESTED_END_S

PHASE_IDS = ("uncongested", "congested")
_PHASE_WINDOWS = (
    ("uncongested", UNCONGESTED_START_S, UNCONGESTED_END_S),
    ("congested", CONGESTED_START_S, CONGESTED_END_S),
)

# --- Flows ----------------------------------------------------------------------

ENDPOINT_SRC = "h1"
ENDPOINT_DST = "h2"
FLOW_COUNT = 4
FLOW_IDS = tuple(f"f{index}" for index in range(1, FLOW_COUNT + 1))
BASE_UDP_PORT = 5001

MIN_DST_PORT = 1
MAX_DST_PORT = 65535
MIN_PACKET_SIZE_BYTES = 8  # smallest UDP payload with a NTP-style header
MAX_PACKET_SIZE_BYTES = 65507  # 65535 - 20 (IPv4) - 8 (UDP)
DEFAULT_PACKET_SIZE_BYTES = 1024

# --- Reference bottleneck (design target from diamond-v1, link s2-s4) ----------

DEFAULT_BOTTLENECK_BPS = 10_000_000
MIN_BOTTLENECK_BPS = 100_000
MAX_BOTTLENECK_BPS = 10**12

# --- Deterministic derivation ---------------------------------------------------

_GENERATOR_RECORD = {
    "module": "mapleleaf.workload",
    "function": "generate_workload",
    "derivation": "sha256",
}

# Per-flow offered-rate bands, as exact integer fractions (numerator,
# denominator) of the reference bottleneck rate.
_PHASE_SHARES = {
    "uncongested": ((1, 10), (2, 10)),
    "congested": ((3, 10), (4, 10)),
}


class WorkloadValidationError(ValueError):
    """A workload document failed ``mapleleaf.workload-v1`` validation."""


def _fail(message: str) -> NoReturn:
    raise WorkloadValidationError(message)


def _type_name(value: Any) -> str:
    return type(value).__name__


def _require_mapping(value: Any, label: str) -> None:
    if not isinstance(value, dict):
        _fail(f"{label} must be a JSON object, got {_type_name(value)}")


def _require_str(value: Any, label: str, *, minimum_length: int = 1) -> None:
    if not isinstance(value, str):
        _fail(f"{label} must be a string, got {_type_name(value)}")
    if len(value) < minimum_length:
        _fail(f"{label} must be at least {minimum_length} character(s) long")


def _require_int(
    value: Any,
    label: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(f"{label} must be an integer, got {_type_name(value)}")
    if minimum is not None and value < minimum:
        _fail(f"{label} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        _fail(f"{label} must be <= {maximum}, got {value}")


def _check_seed(seed: Any) -> None:
    """Raise ``WorkloadValidationError`` unless ``seed`` is a supported seed."""
    if isinstance(seed, bool) or not isinstance(seed, int):
        _fail(f"seed must be an integer, got {_type_name(seed)}")
    if not MIN_SEED <= seed <= MAX_SEED:
        _fail(f"seed must be in [{MIN_SEED}, {MAX_SEED}], got {seed}")


def _check_bottleneck_bps(bottleneck_bps: Any) -> None:
    """Raise unless ``bottleneck_bps`` is a usable reference rate."""
    if isinstance(bottleneck_bps, bool) or not isinstance(bottleneck_bps, int):
        _fail(f"bottleneck_bps must be an integer, got {_type_name(bottleneck_bps)}")
    if not MIN_BOTTLENECK_BPS <= bottleneck_bps <= MAX_BOTTLENECK_BPS:
        _fail(
            f"bottleneck_bps must be in [{MIN_BOTTLENECK_BPS}, {MAX_BOTTLENECK_BPS}], "
            f"got {bottleneck_bps}"
        )


def _derive_index(seed: int, context: str, *, span: int) -> int:
    """Derive a stable integer in ``[0, span]`` for ``(seed, context)``.

    The derivation is fully explicit and documented so it can be reproduced by
    any SHA-256 implementation::

        payload = "mapleleaf.workload-v1|diamond-baseline-udp-v1|{seed}|{context}"
        value   = int.from_bytes(sha256(ascii(payload)).digest()[:8], "big")
        return  value % (span + 1)
    """
    payload = f"{SCHEMA_NAME}|{WORKLOAD_ID}|{seed}|{context}".encode("ascii")
    digest = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], "big") % (span + 1)


def _rate_quantum_bps(bottleneck_bps: int) -> int:
    """Rate granularity: ``max(1, bottleneck // 200)`` bit/s (50,000 at default)."""
    return max(1, bottleneck_bps // 200)


def _offered_rate_bps(
    seed: int, phase_id: str, flow_id: str, bottleneck_bps: int
) -> int:
    """Derive one flow's offered rate inside the phase band for ``bottleneck_bps``."""
    (low_num, low_den), (high_num, high_den) = _PHASE_SHARES[phase_id]
    low_bps = bottleneck_bps * low_num // low_den
    high_bps = bottleneck_bps * high_num // low_den
    quantum_bps = _rate_quantum_bps(bottleneck_bps)
    span = (high_bps - low_bps) // quantum_bps
    context = f"phase:{phase_id}:flow:{flow_id}:offered_rate_bps"
    index = _derive_index(seed, context, span=span)
    return low_bps + index * quantum_bps


def generate_workload(
    seed: int,
    *,
    bottleneck_bps: int = DEFAULT_BOTTLENECK_BPS,
) -> dict[str, Any]:
    """Return the deterministic workload document for ``seed``.

    Args:
        seed: Explicit workload seed. Any integer in ``[MIN_SEED, MAX_SEED]``
            (``0`` to ``2**63 - 1``) is supported; every supported seed yields
            phase totals below (``uncongested``) and above (``congested``) the
            reference bottleneck rate.
        bottleneck_bps: Reference bottleneck rate in bit/s that the phase bands
            are designed around. Defaults to ``DEFAULT_BOTTLENECK_BPS``
            (10,000,000 bit/s, the ``s2-s4`` bottleneck of ``diamond-v1``).

    Returns:
        A new JSON-compatible ``mapleleaf.workload-v1`` document. Every call
        with the same arguments returns an equal (but independent) document.

    Raises:
        WorkloadValidationError: If ``seed`` or ``bottleneck_bps`` is not
            supported.
    """
    _check_seed(seed)
    _check_bottleneck_bps(bottleneck_bps)

    phases: list[dict[str, Any]] = []
    for phase_id, start_s, end_s in _PHASE_WINDOWS:
        flows: list[dict[str, Any]] = []
        for position, flow_id in enumerate(FLOW_IDS):
            flows.append(
                {
                    "flow_id": flow_id,
                    "src": ENDPOINT_SRC,
                    "dst": ENDPOINT_DST,
                    "dst_port": BASE_UDP_PORT + position,
                    "packet_size_bytes": DEFAULT_PACKET_SIZE_BYTES,
                    "offered_rate_bps": _offered_rate_bps(
                        seed, phase_id, flow_id, bottleneck_bps
                    ),
                }
            )
        phases.append(
            {
                "phase_id": phase_id,
                "start_s": start_s,
                "end_s": end_s,
                "duration_s": end_s - start_s,
                "flows": flows,
                "total_offered_rate_bps": sum(
                    flow["offered_rate_bps"] for flow in flows
                ),
            }
        )

    return {
        "schema": SCHEMA_NAME,
        "workload_id": WORKLOAD_ID,
        "workload_version": WORKLOAD_VERSION,
        "seed": seed,
        "generator": dict(_GENERATOR_RECORD),
        "protocol": PROTOCOL,
        "time_unit": TIME_UNIT,
        "time_origin": TIME_ORIGIN,
        "rate_unit": RATE_UNIT,
        "packet_size_unit": PACKET_SIZE_UNIT,
        "trial_duration_s": TRIAL_DURATION_S,
        "reference_bottleneck_bps": bottleneck_bps,
        "phases": phases,
    }


# --- Validation -----------------------------------------------------------------

_REQUIRED_KEYS = (
    "schema",
    "workload_id",
    "workload_version",
    "seed",
    "generator",
    "protocol",
    "time_unit",
    "time_origin",
    "rate_unit",
    "packet_size_unit",
    "trial_duration_s",
    "reference_bottleneck_bps",
    "phases",
)
_UNIT_EXPECTATIONS = (
    ("time_unit", TIME_UNIT),
    ("time_origin", TIME_ORIGIN),
    ("rate_unit", RATE_UNIT),
    ("packet_size_unit", PACKET_SIZE_UNIT),
)
_GENERATOR_KEYS = ("module", "function", "derivation")
_PHASE_KEYS = (
    "phase_id",
    "start_s",
    "end_s",
    "duration_s",
    "flows",
    "total_offered_rate_bps",
)
_FLOW_KEYS = (
    "flow_id",
    "src",
    "dst",
    "dst_port",
    "packet_size_bytes",
    "offered_rate_bps",
)


def _report_missing_and_unknown(block: Any, label: str, keys: tuple[str, ...]) -> None:
    missing = [key for key in keys if key not in block]
    if missing:
        listed = ", ".join(repr(key) for key in missing)
        _fail(f"{label} is missing required key(s): {listed}")
    unknown = sorted(set(block) - set(keys))
    if unknown:
        _fail(f"{label} contains unexpected key(s): {', '.join(unknown)}")


def validate_workload(document: Any) -> None:
    """Validate a ``mapleleaf.workload-v1`` workload document.

    Checks the documented representation: schema and version identity, seed
    range, protocol and units, phase windows (ordering, no overlap, covered by
    the trial duration), per-flow fields and uniqueness, phase totals, and the
    phase rate invariants relative to ``reference_bottleneck_bps``.

    Raises:
        WorkloadValidationError: If ``document`` does not conform to the
            workload-v1 representation (mirrors
            ``schemas/workload-v1.schema.json``).
    """
    _require_mapping(document, "workload document")
    _report_missing_and_unknown(document, "workload document", _REQUIRED_KEYS)

    if document["schema"] != SCHEMA_NAME:
        _fail(f"workload document schema must be {SCHEMA_NAME!r}, got {document['schema']!r}")
    _require_str(document["workload_id"], "workload document workload_id")
    _require_int(document["workload_version"], "workload document workload_version", minimum=1)
    _check_seed(document["seed"])

    generator = document["generator"]
    _require_mapping(generator, "workload document generator")
    _report_missing_and_unknown(generator, "workload document generator", _GENERATOR_KEYS)
    for key in _GENERATOR_KEYS:
        _require_str(generator[key], f"workload document generator.{key}")

    if document["protocol"] != PROTOCOL:
        _fail(f"workload document protocol must be {PROTOCOL!r}, got {document['protocol']!r}")
    for key, expected in _UNIT_EXPECTATIONS:
        if document[key] != expected:
            _fail(f"workload document {key} must be {expected!r}, got {document[key]!r}")

    _require_int(document["trial_duration_s"], "workload document trial_duration_s", minimum=1)
    _check_bottleneck_bps(document["reference_bottleneck_bps"])

    phases = document["phases"]
    if not isinstance(phases, list) or len(phases) != len(_PHASE_WINDOWS):
        _fail(f"workload document phases must be a list of exactly {len(_PHASE_WINDOWS)} phases")
    for position, phase in enumerate(phases):
        _require_mapping(phase, f"workload document phases[{position}]")

    bottleneck_bps = document["reference_bottleneck_bps"]
    previous_end_s: int | None = None
    for position, (phase, (phase_id, _, _)) in enumerate(zip(phases, _PHASE_WINDOWS)):
        label = f"workload document phases[{position}]"
        _report_missing_and_unknown(phase, label, _PHASE_KEYS)
        if phase["phase_id"] != phase_id:
            _fail(f"{label}.phase_id must be {phase_id!r} at position {position}")
        _require_int(phase["start_s"], f"{label}.start_s", minimum=0)
        _require_int(phase["end_s"], f"{label}.end_s", minimum=1)
        _require_int(phase["duration_s"], f"{label}.duration_s", minimum=1)
        if phase["end_s"] <= phase["start_s"]:
            _fail(f"{label}.end_s must be greater than start_s")
        if phase["duration_s"] != phase["end_s"] - phase["start_s"]:
            _fail(f"{label}.duration_s must equal end_s - start_s")
        if previous_end_s is not None and phase["start_s"] < previous_end_s:
            _fail(
                f"{label}.start_s must not overlap the previous phase "
                f"(previous end_s={previous_end_s})"
            )
        previous_end_s = phase["end_s"]

        flows = phase["flows"]
        if not isinstance(flows, list) or not flows:
            _fail(f"{label}.flows must be a non-empty list")
        flow_ids: list[str] = []
        dst_ports: list[int] = []
        total_rate_bps = 0
        for flow_position, flow in enumerate(flows):
            flow_label = f"{label}.flows[{flow_position}]"
            _require_mapping(flow, f"workload document {flow_label}")
            _report_missing_and_unknown(flow, f"workload document {flow_label}", _FLOW_KEYS)
            _require_str(flow["flow_id"], f"workload document {flow_label}.flow_id")
            _require_str(flow["src"], f"workload document {flow_label}.src")
            _require_str(flow["dst"], f"workload document {flow_label}.dst")
            if flow["src"] == flow["dst"]:
                _fail(f"workload document {flow_label}.src and dst must differ")
            _require_int(
                flow["dst_port"],
                f"workload document {flow_label}.dst_port",
                minimum=MIN_DST_PORT,
                maximum=MAX_DST_PORT,
            )
            _require_int(
                flow["packet_size_bytes"],
                f"workload document {flow_label}.packet_size_bytes",
                minimum=MIN_PACKET_SIZE_BYTES,
                maximum=MAX_PACKET_SIZE_BYTES,
            )
            _require_int(
                flow["offered_rate_bps"],
                f"workload document {flow_label}.offered_rate_bps",
                minimum=1,
            )
            if flow["flow_id"] in flow_ids:
                _fail(
                    f"workload document {flow_label}.flow_id {flow['flow_id']!r} is "
                    f"duplicated within phase {phase_id!r}"
                )
            flow_ids.append(flow["flow_id"])
            if flow["dst_port"] in dst_ports:
                _fail(
                    f"workload document {flow_label}.dst_port {flow['dst_port']} is "
                    f"duplicated within phase {phase_id!r}"
                )
            dst_ports.append(flow["dst_port"])
            total_rate_bps += flow["offered_rate_bps"]

        _require_int(
            phase["total_offered_rate_bps"],
            f"{label}.total_offered_rate_bps",
            minimum=1,
        )
        if phase["total_offered_rate_bps"] != total_rate_bps:
            _fail(
                f"{label}.total_offered_rate_bps must equal the sum of per-flow "
                f"offered rates ({total_rate_bps}), got {phase['total_offered_rate_bps']}"
            )

    uncongested, congested = phases
    if uncongested["start_s"] >= congested["start_s"]:
        _fail(
            "workload document phases[0].start_s must precede phases[1].start_s: "
            "the uncongested phase runs first"
        )
    if uncongested["total_offered_rate_bps"] >= bottleneck_bps:
        _fail(
            f"workload document uncongested total offered rate "
            f"({uncongested['total_offered_rate_bps']}) must stay below the reference "
            f"bottleneck rate ({bottleneck_bps})"
        )
    if congested["total_offered_rate_bps"] <= bottleneck_bps:
        _fail(
            f"workload document congested total offered rate "
            f"({congested['total_offered_rate_bps']}) must exceed the reference "
            f"bottleneck rate ({bottleneck_bps})"
        )
    max_end_s = max(phase["end_s"] for phase in phases)
    if document["trial_duration_s"] < max_end_s:
        _fail(
            f"workload document trial_duration_s must cover all phase windows "
            f"(max end_s={max_end_s}), got {document['trial_duration_s']}"
        )


# --- Serialisation and I/O ---------------------------------------------------------

def workload_json_text(document: Any) -> str:
    """Return the deterministic JSON text for a validated workload document.

    The text is pretty-printed with sorted keys and a trailing newline, so
    written workload files are diffable across runs and their sha256 digests
    are stable for manifest fingerprinting.
    """
    validate_workload(document)
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def write_workload(path: str | os.PathLike[str], document: Any) -> None:
    """Validate ``document`` and write it as JSON text to ``path``."""
    Path(path).write_text(workload_json_text(document), encoding="utf-8")


def read_workload(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read, parse, and validate the workload document at ``path``.

    Raises:
        WorkloadValidationError: If the file is not valid JSON or does not
            conform to the workload-v1 representation.
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise WorkloadValidationError(
            f"workload file {os.fspath(path)!r} is not valid JSON: {error}"
        ) from error
    validate_workload(document)
    return document