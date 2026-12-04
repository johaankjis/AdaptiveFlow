"""Per-poll policy step shared by the live controller and the offline mock (M6A.1).

One code path runs every dynamic routing policy (contract decision 3):

* :class:`PolicyLoop` performs one poll per :meth:`PolicyLoop.step`: it reads
  a counter snapshot through an injected reader, reads the injected monotonic
  and wall clocks, asks the engine for a decision, validates the returned
  ``mapleleaf.decision-log-v1`` record (schema and configured ``policy_id``),
  appends it to the decision log and writes one ``mapleleaf.controller-poll-v1``
  line to the poll log.  Missing or unreadable counters raise; they are never
  read as idle.  A failed poll writes a ``"error"`` poll line and re-raises the
  original exception, and the loop refuses every later poll.
* :class:`ReactiveLoopAdapter` runs the unchanged
  :class:`~mapleleaf.reactive_execution.ReactiveExecutionEngine` through the
  same loop.  It consumes the core-link ``tx_bytes`` deltas exactly as the
  M3.1 controller loop did (``build_link_deltas`` semantics, nominal interval),
  so its decision records are byte-identical to that path.
* :func:`load_policy_engine` loads an external engine from a
  ``"package.module:factory"`` spec.  The controller reaches any engine other
  than the built-in reactive one only through such a spec.
* :func:`verify_dynamic_execution` is the runner's verification rule for
  dynamic arms (contract decision 2); see its docstring for the exact rule.

Nothing here reads a clock or the file system except through the arguments
it is given (paths to append to, injected readers and clocks).
"""

from __future__ import annotations

import importlib
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from mapleleaf.decision_log import (
    DecisionLogError,
    read_decision_log,
    validate_decision_record,
)
from mapleleaf.emulation_contracts import (
    CONTROLLER_POLL_LOG_FILENAME,
    DEFAULT_CONTROLLER_POLL_INTERVAL_S,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
    RoutePlan,
)
from mapleleaf.reactive_execution import write_decision_log

__all__ = [
    "COUNTER_FIELDS",
    "DYNAMIC_VERIFICATION_SCHEMA",
    "ENGINE_SPEC_PATTERN",
    "LOOP_ERROR_EVENT_TYPES",
    "MISSING_TELEMETRY_PREFIX",
    "POLL_SCHEMA",
    "POLL_STATUSES",
    "POLL_STATUS_DECIDED",
    "POLL_STATUS_ERROR",
    "POLL_STATUS_WARM_UP",
    "PolicyConfiguration",
    "PolicyEngineError",
    "PolicyLoop",
    "PolicyLoopError",
    "PollOutcome",
    "ReactiveLoopAdapter",
    "TelemetryReadError",
    "default_poll_log_path",
    "is_dynamic_policy",
    "load_policy_engine",
    "parse_engine_spec",
    "read_poll_log",
    "read_sysfs_snapshot",
    "resolve_policy_configuration",
    "SWITCH_WAIT_TIMEOUT_S",
    "snapshot_interfaces",
    "validate_snapshot",
    "verify_dynamic_execution",
    "wait_for_planned_switches",
]

POLL_SCHEMA = "mapleleaf.controller-poll-v1"
POLL_STATUS_WARM_UP = "warm-up"
POLL_STATUS_DECIDED = "decided"
POLL_STATUS_ERROR = "error"
POLL_STATUSES = (POLL_STATUS_WARM_UP, POLL_STATUS_DECIDED, POLL_STATUS_ERROR)
_POLL_KEYS = (
    "schema", "policy_id", "poll_index", "monotonic_s", "timestamp_s",
    "interval_s", "nominal_interval_s", "interfaces_read", "status",
)

#: Same prefix as ``mapleleaf.controller.MISSING_TELEMETRY_PREFIX``.
MISSING_TELEMETRY_PREFIX = "missing telemetry"
COUNTER_FIELDS = ("tx_bytes", "rx_bytes")

#: ``package.module:factory`` with Python identifiers only.
ENGINE_SPEC_PATTERN = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$"
)
_POLICY_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9.-]*$")

#: Controller event types that report a failed policy loop or configuration.
LOOP_ERROR_EVENT_TYPES = ("reactive_loop_error", "policy_loop_error", "policy_config_error")

DYNAMIC_VERIFICATION_SCHEMA = "mapleleaf.dynamic-verification-v1"
_ROUTE_EVENT_TYPES = ("flow_mod_install", "flow_mod_remove")
_EPS = 1e-9


class PolicyEngineError(ValueError):
    """A policy configuration or external engine cannot be used."""


class PolicyLoopError(RuntimeError):
    """A poll produced an invalid decision or the loop already failed."""


class TelemetryReadError(ValueError):
    """Counter telemetry is missing or unreadable (never treated as idle)."""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def is_dynamic_policy(policy_id: str) -> bool:
    """Every policy except the conventional control group decides at run time."""
    return policy_id != ROUTING_POLICY_CONVENTIONAL


def default_poll_log_path(decision_log_path: "str | os.PathLike[str]") -> Path:
    """The poll log beside a decision log (``raw/controller_polls.jsonl``)."""
    return Path(decision_log_path).parent / CONTROLLER_POLL_LOG_FILENAME


def parse_engine_spec(spec: Any) -> tuple[str, str]:
    """Split ``"package.module:factory"``; raises :class:`PolicyEngineError`."""
    if not isinstance(spec, str) or not ENGINE_SPEC_PATTERN.fullmatch(spec):
        raise PolicyEngineError(
            f"policy engine spec must look like 'package.module:factory', got {spec!r}"
        )
    module, _, factory = spec.partition(":")
    return module, factory


@dataclass(frozen=True)
class PolicyConfiguration:
    """The controller's routing-policy configuration (M6A.1)."""

    policy_id: str
    decision_log: "str | None" = None
    engine_spec: "str | None" = None
    poll_log: "str | None" = None

    @property
    def dynamic(self) -> bool:
        return is_dynamic_policy(self.policy_id)

    @property
    def external(self) -> bool:
        return self.policy_id not in (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE)


def resolve_policy_configuration(
    policy_id: Any,
    *,
    decision_log: "str | os.PathLike[str] | None" = None,
    engine_spec: "str | None" = None,
    poll_log: "str | os.PathLike[str] | None" = None,
) -> PolicyConfiguration:
    """Validate a routing-policy configuration; raises :class:`PolicyEngineError`.

    * conventional: no engine spec allowed; decision and poll logs ignored;
    * reactive: decision log required; no engine spec allowed (the built-in
      engine runs); the poll log defaults to the decision log's directory;
    * any other policy ID: an engine spec AND a decision log are required;
      the poll log defaults likewise.
    """
    if not isinstance(policy_id, str) or not _POLICY_ID_PATTERN.fullmatch(policy_id):
        raise PolicyEngineError(f"invalid routing policy id {policy_id!r}")
    if policy_id == ROUTING_POLICY_CONVENTIONAL:
        if engine_spec:
            raise PolicyEngineError(
                f"{policy_id!r} is the static control group; it takes no policy engine"
            )
        return PolicyConfiguration(policy_id)
    if policy_id == ROUTING_POLICY_REACTIVE and engine_spec:
        raise PolicyEngineError(
            f"{policy_id!r} runs the built-in reactive engine; it takes no policy engine spec"
        )
    if policy_id != ROUTING_POLICY_REACTIVE and not engine_spec:
        raise PolicyEngineError(
            f"routing policy {policy_id!r} is neither conventional nor reactive and "
            "no policy engine spec was given; refusing to run it as static forwarding"
        )
    if not decision_log:
        raise PolicyEngineError(
            f"routing policy {policy_id!r} needs a decision log target"
        )
    if engine_spec:
        parse_engine_spec(engine_spec)
    decision = os.fspath(decision_log)
    polls = os.fspath(poll_log) if poll_log else os.fspath(default_poll_log_path(decision))
    return PolicyConfiguration(policy_id, decision, engine_spec or None, polls)


def snapshot_interfaces(plan: RoutePlan) -> tuple[str, ...]:
    """Every port-binding interface of ``plan`` (access and core), plan order."""
    seen: dict[str, None] = {}
    for binding in plan.port_bindings:
        seen.setdefault(binding.interface_name, None)
    return tuple(seen)


#: Bound on the live policy loop's wait for every planned switch to connect
#: before its first poll (M6A.1 phase 2b: the controller startup race).
SWITCH_WAIT_TIMEOUT_S = 15.0


def wait_for_planned_switches(
    planned: Iterable[int],
    connected: Callable[[], Iterable[int]],
    *,
    sleep: Callable[[float], Any],
    monotonic: Callable[[], float],
    timeout_s: float = SWITCH_WAIT_TIMEOUT_S,
    poll_s: float = 0.1,
) -> tuple[int, ...]:
    """Wait until every planned DPID has connected; return those still missing.

    The policy loop must not poll before every planned switch has sent its
    features reply (its interfaces may not exist yet and its rules are not
    installed).  Returns ``()`` once all are connected, or the sorted missing
    DPIDs when ``timeout_s`` elapsed first.  When all switches are already
    connected nothing is read or slept: the loop starts exactly as before.
    """
    expected = set(int(d) for d in planned)
    missing = sorted(expected - set(connected()))
    if not missing:
        return ()
    deadline = monotonic() + float(timeout_s)
    while True:
        sleep(poll_s)
        missing = sorted(expected - set(connected()))
        if not missing:
            return ()
        if monotonic() >= deadline:
            return tuple(missing)


# ---------------------------------------------------------------------------
# Counter snapshots
# ---------------------------------------------------------------------------


def read_sysfs_snapshot(
    interfaces: Sequence[str],
    *,
    sysfs_net_root: str = "/sys/class/net",
    error_type: type[Exception] = TelemetryReadError,
) -> dict[str, dict[str, int]]:
    """Read ``tx_bytes`` and ``rx_bytes`` of every interface from sysfs.

    Any unreadable or malformed counter raises ``error_type`` with a message
    starting with :data:`MISSING_TELEMETRY_PREFIX`.
    """
    snapshot: dict[str, dict[str, int]] = {}
    for name in interfaces:
        values: dict[str, int] = {}
        for counter in COUNTER_FIELDS:
            path = f"{sysfs_net_root}/{name}/statistics/{counter}"
            try:
                with open(path) as handle:
                    text = handle.read().strip()
                value = int(text)
            except (OSError, ValueError) as exc:
                raise error_type(
                    f"{MISSING_TELEMETRY_PREFIX}: cannot read {counter} for "
                    f"interface {name!r}: {exc}"
                ) from exc
            if value < 0:
                raise error_type(
                    f"{MISSING_TELEMETRY_PREFIX}: negative {counter} for interface {name!r}"
                )
            values[counter] = value
        snapshot[name] = values
    return snapshot


def validate_snapshot(
    snapshot: Any,
    interfaces: Sequence[str],
    *,
    error_type: type[Exception] = TelemetryReadError,
) -> dict[str, dict[str, int]]:
    """Require ``tx_bytes``/``rx_bytes`` integers for every interface."""
    if not isinstance(snapshot, Mapping):
        raise error_type(
            f"{MISSING_TELEMETRY_PREFIX}: snapshot must be a mapping, "
            f"got {type(snapshot).__name__}"
        )
    checked: dict[str, dict[str, int]] = {}
    for name in interfaces:
        entry = snapshot.get(name)
        if not isinstance(entry, Mapping):
            raise error_type(
                f"{MISSING_TELEMETRY_PREFIX}: no counter sample for interface "
                f"{name!r}; refusing to treat it as idle"
            )
        values: dict[str, int] = {}
        for counter in COUNTER_FIELDS:
            value = entry.get(counter)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise error_type(
                    f"{MISSING_TELEMETRY_PREFIX}: interface {name!r} {counter} must be "
                    f"a non-negative integer, got {value!r}"
                )
            values[counter] = value
        checked[name] = values
    return checked


# ---------------------------------------------------------------------------
# Engines
# ---------------------------------------------------------------------------


def _check_engine(engine: Any, policy_id: str, plan: "RoutePlan | None") -> None:
    actual = getattr(engine, "policy_id", None)
    if actual != policy_id:
        raise PolicyEngineError(
            f"policy engine reports policy_id {actual!r}, but the configured "
            f"routing policy is {policy_id!r}; refusing to start"
        )
    if not callable(getattr(engine, "observe", None)):
        raise PolicyEngineError("policy engine has no callable observe()")
    for attribute in ("current_route", "required_interfaces"):
        if not hasattr(engine, attribute):
            raise PolicyEngineError(f"policy engine has no {attribute!r}")
    if plan is not None:
        available = set(snapshot_interfaces(plan))
        missing = sorted(set(engine.required_interfaces) - available)
        if missing:
            raise PolicyEngineError(
                "policy engine requires interfaces the plan does not bind: "
                + ", ".join(missing)
            )


def load_policy_engine(
    spec: str,
    plan: RoutePlan,
    policy_id: str,
    forwarding: Any,
    *,
    dt_s: float = DEFAULT_CONTROLLER_POLL_INTERVAL_S,
    importer: Callable[[str], Any] = importlib.import_module,
) -> Any:
    """Import ``spec`` and build the engine: ``factory(plan, policy_id, forwarding, dt_s=...)``.

    Raises :class:`PolicyEngineError` for a malformed spec, an import or
    factory failure, an engine without the required interface, an engine
    whose ``policy_id`` is not ``policy_id``, or required interfaces the plan
    does not bind.
    """
    module_name, factory_name = parse_engine_spec(spec)
    try:
        module = importer(module_name)
    except Exception as exc:
        raise PolicyEngineError(
            f"cannot import policy engine module {module_name!r}: {type(exc).__name__}: {exc}"
        ) from exc
    factory = getattr(module, factory_name, None)
    if not callable(factory):
        raise PolicyEngineError(f"{spec!r} does not name a callable factory")
    try:
        engine = factory(plan, policy_id, forwarding, dt_s=dt_s)
    except Exception as exc:
        raise PolicyEngineError(
            f"policy engine factory {spec!r} refused policy {policy_id!r}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    _check_engine(engine, policy_id, plan)
    return engine


class ReactiveLoopAdapter:
    """Runs the unchanged reactive execution engine through :class:`PolicyLoop`.

    The M3.1 controller loop semantics are preserved exactly: only the
    ``tx_bytes`` of switch-to-switch interfaces are used; the first poll only
    stores counters; later polls turn interface deltas into canonical link
    deltas with ``link_deltas`` (``mapleleaf.controller.build_link_deltas``)
    and pass them to the engine with the NOMINAL poll interval; the stored
    counters advance only after a successful decision.
    """

    policy_id = ROUTING_POLICY_REACTIVE

    def __init__(
        self,
        engine: Any,
        plan: RoutePlan,
        *,
        nominal_interval_s: float = DEFAULT_CONTROLLER_POLL_INTERVAL_S,
        link_deltas: "Callable[..., Mapping[str, int]] | None" = None,
    ) -> None:
        if link_deltas is None:
            from mapleleaf.controller import build_link_deltas as link_deltas
        self._engine = engine
        self._link_deltas = link_deltas
        self._nominal_interval_s = nominal_interval_s
        self._switch_bindings = [b for b in plan.port_bindings if b.peer_kind == "switch"]
        self._capacities = {
            f"{min(*b.link_endpoints)}-{max(*b.link_endpoints)}": b.capacity_bps
            for b in self._switch_bindings
        }
        self._previous: dict[str, int] = {}

    @property
    def engine(self) -> Any:
        return self._engine

    @property
    def current_route(self) -> tuple[str, ...]:
        return tuple(self._engine.current_route)

    @property
    def required_interfaces(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(b.interface_name for b in self._switch_bindings))

    def observe(
        self,
        snapshot: Mapping[str, Mapping[str, int]],
        monotonic_s: float,
        timestamp_s: "float | None" = None,
    ) -> "dict[str, Any] | None":
        from mapleleaf.reactive_execution import LinkCounterDelta

        current = {
            b.interface_name: snapshot[b.interface_name]["tx_bytes"]
            for b in self._switch_bindings
            if b.interface_name in snapshot
        }
        if not self._previous:
            self._previous = current
            return None
        link_deltas = self._link_deltas(self._switch_bindings, self._previous, current)
        records = self._engine.observe(
            [
                LinkCounterDelta(
                    link_id=link,
                    tx_bytes_delta=delta,
                    interval_s=self._nominal_interval_s,
                )
                for link, delta in link_deltas.items()
            ],
            self._capacities,
            monotonic_s,
            timestamp_s=timestamp_s,
        )
        if len(records) != 1:
            raise PolicyLoopError(
                f"reactive engine returned {len(records)} records for one poll"
            )
        self._previous = current
        return records[0]


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PollOutcome:
    poll_index: int
    status: str
    monotonic_s: float
    timestamp_s: float
    interval_s: "float | None"
    record: "Mapping[str, Any] | None"


def _append_jsonl(path: "str | os.PathLike[str]", document: Mapping[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(document), sort_keys=True) + "\n")
        handle.flush()


class PolicyLoop:
    """One dynamic policy's poll step (see the module docstring)."""

    def __init__(
        self,
        engine: Any,
        *,
        policy_id: str,
        read_snapshot: Callable[[], Mapping[str, Mapping[str, int]]],
        interfaces: Sequence[str],
        monotonic_clock: Callable[[], float],
        wall_clock: Callable[[], float],
        decision_log_path: "str | os.PathLike[str]",
        poll_log_path: "str | os.PathLike[str] | None",
        nominal_interval_s: float = DEFAULT_CONTROLLER_POLL_INTERVAL_S,
        telemetry_error: type[Exception] = TelemetryReadError,
    ) -> None:
        if not decision_log_path:
            raise PolicyEngineError("a dynamic policy loop needs a decision log path")
        if not (isinstance(nominal_interval_s, (int, float)) and nominal_interval_s > 0):
            raise PolicyEngineError(f"nominal interval must be positive, got {nominal_interval_s!r}")
        _check_engine(engine, policy_id, None)
        self.engine = engine
        self.policy_id = policy_id
        self._read = read_snapshot
        self._interfaces = tuple(interfaces)
        self._monotonic = monotonic_clock
        self._wall = wall_clock
        self.decision_log_path = os.fspath(decision_log_path)
        self.poll_log_path = None if poll_log_path is None else os.fspath(poll_log_path)
        self.nominal_interval_s = float(nominal_interval_s)
        self._telemetry_error = telemetry_error
        self._index = 0
        self._previous_monotonic: "float | None" = None
        self._decided = False
        self.failure: "str | None" = None

    @property
    def poll_count(self) -> int:
        return self._index

    def step(self) -> PollOutcome:
        """Run one poll; on failure write an error poll line and re-raise."""
        if self.failure is not None:
            raise PolicyLoopError(f"policy loop stopped after an error: {self.failure}")
        index = self._index
        monotonic_s: "float | None" = None
        timestamp_s: "float | None" = None
        interfaces_read: list[str] = []
        try:
            raw = self._read()
            snapshot = validate_snapshot(
                raw, self._interfaces, error_type=self._telemetry_error
            )
            interfaces_read = sorted(snapshot)
            monotonic_s = float(self._monotonic())
            timestamp_s = float(self._wall())
            record = self.engine.observe(snapshot, monotonic_s, timestamp_s=timestamp_s)
            if record is None:
                if self._decided:
                    raise PolicyLoopError(
                        f"engine {self.policy_id!r} returned no decision after warm-up "
                        f"(poll {index}); every post-warm-up poll must decide"
                    )
                status = POLL_STATUS_WARM_UP
            else:
                validate_decision_record(record)
                if record["policy_id"] != self.policy_id:
                    raise PolicyLoopError(
                        f"decision record names policy {record['policy_id']!r}, "
                        f"configured policy is {self.policy_id!r}"
                    )
                write_decision_log(self.decision_log_path, [record])
                self._decided = True
                status = POLL_STATUS_DECIDED
        except Exception as exc:
            self.failure = f"{type(exc).__name__}: {exc}"
            if monotonic_s is None:
                try:
                    monotonic_s = float(self._monotonic())
                    timestamp_s = float(self._wall())
                except Exception:  # noqa: BLE001 - the original error wins
                    monotonic_s = timestamp_s = None
            self._write_poll(index, monotonic_s, timestamp_s, interfaces_read,
                             POLL_STATUS_ERROR)
            self._index += 1
            raise
        interval = self._write_poll(index, monotonic_s, timestamp_s, interfaces_read, status)
        self._index += 1
        return PollOutcome(index, status, monotonic_s, timestamp_s, interval,
                           record if status == POLL_STATUS_DECIDED else None)

    def _write_poll(self, index, monotonic_s, timestamp_s, interfaces_read, status):
        interval = None
        if monotonic_s is not None and self._previous_monotonic is not None:
            interval = monotonic_s - self._previous_monotonic
        if monotonic_s is not None:
            self._previous_monotonic = monotonic_s
        if self.poll_log_path is not None:
            _append_jsonl(self.poll_log_path, {
                "schema": POLL_SCHEMA,
                "policy_id": self.policy_id,
                "poll_index": index,
                "monotonic_s": monotonic_s,
                "timestamp_s": timestamp_s,
                "interval_s": interval,
                "nominal_interval_s": self.nominal_interval_s,
                "interfaces_read": list(interfaces_read),
                "status": status,
            })
        return interval


# ---------------------------------------------------------------------------
# Poll log reading and the dynamic-arm verification rule
# ---------------------------------------------------------------------------


def _number(value: Any) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def read_poll_log(path: "str | os.PathLike[str]") -> list[dict[str, Any]]:
    """Read and validate a ``mapleleaf.controller-poll-v1`` JSONL file."""
    lines: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as handle:
        for number, text in enumerate(handle, start=1):
            if not text.strip():
                continue
            try:
                line = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"poll log line {number}: invalid JSON: {exc}") from exc
            if not isinstance(line, dict) or set(line) != set(_POLL_KEYS):
                raise ValueError(f"poll log line {number}: keys must be exactly {_POLL_KEYS}")
            if line["schema"] != POLL_SCHEMA:
                raise ValueError(f"poll log line {number}: schema must be {POLL_SCHEMA!r}")
            if line["status"] not in POLL_STATUSES:
                raise ValueError(f"poll log line {number}: unknown status {line['status']!r}")
            if isinstance(line["poll_index"], bool) or not isinstance(line["poll_index"], int):
                raise ValueError(f"poll log line {number}: poll_index must be an integer")
            if not _number(line["nominal_interval_s"]) or line["nominal_interval_s"] <= 0:
                raise ValueError(f"poll log line {number}: nominal_interval_s must be positive")
            if line["status"] != POLL_STATUS_ERROR:
                for key in ("monotonic_s", "timestamp_s"):
                    if not _number(line[key]):
                        raise ValueError(f"poll log line {number}: {key} must be a number")
            if not isinstance(line["interfaces_read"], list):
                raise ValueError(f"poll log line {number}: interfaces_read must be a list")
            lines.append(line)
    return lines


def _event_value(event: Any, key: str) -> Any:
    return event.get(key) if isinstance(event, Mapping) else getattr(event, key)


def verify_dynamic_execution(
    *,
    policy_id: str,
    decision_log_path: "str | os.PathLike[str]",
    poll_log_path: "str | os.PathLike[str]",
    controller_events: Iterable[Any],
    trial_start_monotonic_s: float,
    trial_duration_s: float,
    controller_policy_id: "str | None" = None,
) -> dict[str, Any]:
    """Verify one dynamic-arm trial (contract decision 2).

    Times are monotonic seconds on the controller's clock; ``t0`` is
    ``trial_start_monotonic_s``, ``E = t0 + trial_duration_s`` the trial end
    and ``I`` the poll log's ``nominal_interval_s``.  The trial is verified
    when every rule holds:

    1. **Decision log**: present, every line a valid
       ``mapleleaf.decision-log-v1`` record, at least one record, records in
       non-decreasing ``monotonic_s``; every record names ``policy_id``.
    2. **Poll log**: present and valid ``mapleleaf.controller-poll-v1``; every
       line names ``policy_id``; ``poll_index`` runs 0, 1, 2, ...; one
       ``nominal_interval_s`` throughout.  The ``decided`` poll lines and the
       decision records match one-to-one, in order, with equal
       ``monotonic_s``.
    3. **No failure inside the trial**: no ``error`` poll line and no
       policy-loop error controller event (:data:`LOOP_ERROR_EVENT_TYPES`) at
       or before ``E`` (an error line without a time counts as inside).
       Errors after ``E`` are the teardown telemetry exception (the backend
       removes the switch interfaces before it stops the controller) and are
       reported as notes only.
    4. **Coverage**: the first ``decided`` poll ``W`` is at most ``t0 + 2I``
       (warm-up plus one interval of tolerance).  With ``S = max(W, t0)``, take
       the last record at or before ``S``, every record in ``(S, E]``, then
       ``E``: each consecutive gap is at most ``2I`` (one record per poll
       interval, tolerance one interval).  So the trial is covered from its
       start to its end.
    5. **Switch corroboration** over in-trial switches, i.e. ``switch-route``
       records with ``0 < m - t0 < D``, and route-carrying flow-mods, i.e.
       ``flow_mod_install``/``flow_mod_remove`` events whose ``detail`` has a
       ``route``, with ``0 < e - t0 < D``.  Zero in-trial switches requires
       zero route-carrying flow-mods.  Otherwise, for switch ``i`` at ``m_i``
       with window ``[m_i, m_{i+1})`` (the next in-trial switch, or ``E``),
       the window holds at least one remove whose route is the record's
       ``previous_route`` and at least one install whose route is its
       ``route``; and every route-carrying flow-mod lies in some switch's
       window (no unexplained route change).
    6. **Controller configuration**: when the backend reports the policy it
       configured the controller with, it is ``policy_id``.
    """
    reasons: list[str] = []
    notes: list[str] = []
    t0 = float(trial_start_monotonic_s)
    duration = float(trial_duration_s)
    end = t0 + duration
    result: dict[str, Any] = {
        "schema": DYNAMIC_VERIFICATION_SCHEMA,
        "policy_id": policy_id,
        "trial_start_monotonic_s": t0,
        "trial_duration_s": duration,
        "decision_record_count": 0,
        "route_change_count": 0,
        "in_trial_switch_count": 0,
        "route_flow_mod_count": 0,
        "poll_count": 0,
        "nominal_interval_s": None,
        "controller_policy_id": controller_policy_id,
    }

    if controller_policy_id is not None and controller_policy_id != policy_id:
        reasons.append(
            f"controller was configured with policy {controller_policy_id!r}, "
            f"runner configured {policy_id!r}"
        )

    records: list[dict[str, Any]] = []
    decision_path = Path(decision_log_path)
    if not decision_path.is_file():
        reasons.append("decision log is missing")
    else:
        try:
            records = read_decision_log(decision_path)
        except (OSError, DecisionLogError) as exc:
            reasons.append(f"decision log is invalid: {exc}")
        else:
            if not records:
                reasons.append("decision log has no records")
    foreign = sorted({r["policy_id"] for r in records if r["policy_id"] != policy_id})
    if foreign:
        reasons.append(f"decision records name foreign policy id(s): {', '.join(foreign)}")
    times = [float(r["monotonic_s"]) for r in records]
    if any(b < a for a, b in zip(times, times[1:])):
        reasons.append("decision records are not in monotonic order")
    result["decision_record_count"] = len(records)
    result["route_change_count"] = sum(r["action"] == "switch-route" for r in records)

    polls: list[dict[str, Any]] = []
    poll_path = Path(poll_log_path)
    if not poll_path.is_file():
        reasons.append("controller poll log is missing")
    else:
        try:
            polls = read_poll_log(poll_path)
        except (OSError, ValueError) as exc:
            reasons.append(f"controller poll log is invalid: {exc}")
        else:
            if not polls:
                reasons.append("controller poll log has no polls")
    result["poll_count"] = len(polls)
    interval = None
    if polls:
        foreign_polls = sorted({p["policy_id"] for p in polls if p["policy_id"] != policy_id})
        if foreign_polls:
            reasons.append(f"poll log names foreign policy id(s): {', '.join(map(str, foreign_polls))}")
        if [p["poll_index"] for p in polls] != list(range(len(polls))):
            reasons.append("poll log poll_index is not 0, 1, 2, ...")
        nominal = {p["nominal_interval_s"] for p in polls}
        if len(nominal) != 1:
            reasons.append(f"poll log has several nominal intervals: {sorted(nominal)}")
        interval = float(min(nominal))
        result["nominal_interval_s"] = interval
        decided = [float(p["monotonic_s"]) for p in polls if p["status"] == POLL_STATUS_DECIDED]
        if records and decided != times:
            reasons.append(
                f"decided polls ({len(decided)}) and decision records ({len(times)}) "
                "do not match one-to-one by monotonic time"
            )
        for poll in polls:
            if poll["status"] != POLL_STATUS_ERROR:
                continue
            when = poll["monotonic_s"]
            if when is None or not _number(when) or when <= end + _EPS:
                reasons.append(f"error poll {poll['poll_index']} inside the trial")
            else:
                notes.append(f"error poll {poll['poll_index']} after the trial end "
                             f"(+{when - t0:.3f} s): teardown")

    events = list(controller_events)
    for event in events:
        if _event_value(event, "event_type") not in LOOP_ERROR_EVENT_TYPES:
            continue
        when = float(_event_value(event, "monotonic_s"))
        detail = _event_value(event, "detail") or {}
        message = detail.get("error", "") if isinstance(detail, Mapping) else ""
        if when <= end + _EPS:
            reasons.append(f"{_event_value(event, 'event_type')} inside the trial: {message}")
        else:
            notes.append(f"{_event_value(event, 'event_type')} after the trial end "
                         f"(+{when - t0:.3f} s): {message}")

    # -- coverage ------------------------------------------------------------
    coverage: dict[str, Any] = {"first_decided_monotonic_s": None, "max_gap_s": None,
                                "allowed_gap_s": None}
    if records and interval is not None:
        allowed = 2.0 * interval
        coverage["allowed_gap_s"] = allowed
        first = times[0]
        coverage["first_decided_monotonic_s"] = first
        if first > t0 + allowed + _EPS:
            reasons.append(
                f"first decision at +{first - t0:.3f} s is later than the first "
                f"post-warm-up poll allows (+{allowed:.3f} s)"
            )
        start = max(first, t0)
        anchor = max(t for t in times if t <= start + _EPS)
        sequence = [anchor] + [t for t in times if start + _EPS < t <= end + _EPS] + [end]
        gaps = [b - a for a, b in zip(sequence, sequence[1:])]
        max_gap = max(gaps) if gaps else 0.0
        coverage["max_gap_s"] = max_gap
        if max_gap > allowed + _EPS:
            reasons.append(
                f"decision coverage gap of {max_gap:.3f} s exceeds one poll interval "
                f"plus one interval of tolerance ({allowed:.3f} s)"
            )
    result["coverage"] = coverage

    # -- switch corroboration ------------------------------------------------
    switches = [r for r in records if r["action"] == "switch-route"
                and 0.0 < float(r["monotonic_s"]) - t0 < duration]
    route_mods = []
    for event in events:
        kind = _event_value(event, "event_type")
        detail = _event_value(event, "detail") or {}
        if kind not in _ROUTE_EVENT_TYPES or not isinstance(detail, Mapping):
            continue
        if "route" not in detail:
            continue
        when = float(_event_value(event, "monotonic_s"))
        if 0.0 < when - t0 < duration:
            route_mods.append((when, kind, tuple(detail["route"])))
    result["in_trial_switch_count"] = len(switches)
    result["route_flow_mod_count"] = len(route_mods)
    explained: set[int] = set()
    if not switches:
        if route_mods:
            reasons.append(
                f"{len(route_mods)} mid-trial route flow-mod(s) without any "
                "switch-route decision"
            )
    else:
        bounds = [float(r["monotonic_s"]) for r in switches] + [end]
        for i, record in enumerate(switches):
            low, high = bounds[i], bounds[i + 1]
            inside = [(n, m) for n, m in enumerate(route_mods) if low - _EPS <= m[0] < high]
            explained.update(n for n, _ in inside)
            removes = [m for _, m in inside if m[1] == "flow_mod_remove"
                       and m[2] == tuple(record["previous_route"])]
            installs = [m for _, m in inside if m[1] == "flow_mod_install"
                        and m[2] == tuple(record["route"])]
            if not removes or not installs:
                reasons.append(
                    f"switch-route at +{low - t0:.3f} s is not corroborated "
                    f"({len(removes)} remove(s) of the previous route, "
                    f"{len(installs)} install(s) of the new route)"
                )
        unexplained = len(route_mods) - len(explained)
        if unexplained:
            reasons.append(f"{unexplained} mid-trial route flow-mod(s) precede any "
                           "switch-route decision")

    result["notes"] = notes
    result["reasons"] = reasons
    result["verified"] = not reasons
    return result
