"""M6A.1 session runner: a list of seeds, both topologies per seed, block by block.

A session runs ``(seed, topology)`` blocks through
:func:`adaptiveflow.block_runner.run_block` (each block: the four arms in
the frozen ``adaptiveflow.m4c.arm_order(seed)``, clean-teardown and
identity checks, capture readiness, the 30 s cooldown after every trial,
environment snapshots, its own block log).

Order (frozen M4C section 5 and protocol amendment 1, section 4.4):

* seeds run in the given order; for each seed BOTH topologies run, odd
  seeds ``diamond-v1`` first then ``diamond-balanced-v1``, even seeds the
  reverse (:func:`topology_order`);
* the fixed 30 s cooldown (amendment 6.2) separates EVERY two consecutive
  trials, across blocks too: the block runner sleeps after each of its
  trials, its last one included; if a block log does not show that
  trailing cooldown, the session sleeps it before the next block (and
  records that it did).

Replacement (amendment section 4), for the protocol purposes ``pilot`` and
``formal`` only:

* the schedule IS :func:`adaptiveflow.amendment_analysis.plan_block_replacements`
  (unmodified), re-planned after every block with every exclusion seen so
  far: an excluded block is replaced, FIFO in exclusion order, by the next
  unused reserve seed of 3021-3040, after the current primary seed's
  topology pair; the planner's execution log prefix must equal the blocks
  already run, so the session can never drift from the registered rule;
* the session stops at once when the reserve is depleted
  (``reserve-depleted``) or on any block hard stop (``hard-stop``).

``non-pilot-validation`` sessions accept only seeds outside 3001-3040 (the
shared purpose gate) and therefore have NO reserve: the reserve pool is
protocol seeds.  Their excluded blocks are logged as unreplaced exclusions;
a hard stop still stops the session.

Purpose gating is that of the block runner
(:func:`adaptiveflow.block_runner.check_purpose`), checked for every seed
before anything is created: ``pilot`` and ``formal`` need ``mode == "live"``
and ``authorized_by``.  M6A.1 runs neither; nothing here starts a live run
by itself.

A protocol session's seeds are a contiguous ascending run of primary seeds
``3001+k .. 3000+n``: the pilot is exactly ``3001``-``3003`` (``n = 3``), a
formal session ends at ``3000 + N`` with ``N`` in ``[10, 20]``.  A formal
session that continues after the pilot (``k > 0``) is given the pilot
session's blocks as ``prior_blocks`` (seed, topology, eligibility, in
execution order); they must equal the planner's schedule up to the first
seed of this session.

The session log (``session_log.json``, :data:`SESSION_LOG_SCHEMA`) is
rewritten after every block.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from mapleleaf.runner import probe_git_state

from .amendment_analysis import (
    MAX_BLOCKS,
    MIN_BLOCKS,
    PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY,
    PRIMARY_SEEDS,
    RESERVE_SEEDS,
    plan_block_replacements,
)
from .block_runner import (
    COOLDOWN_S,
    PURPOSE_FORMAL,
    PURPOSE_NON_PILOT,
    PURPOSE_PILOT,
    REPO_ROOT,
    STATUS_ELIGIBLE,
    STATUS_EXCLUDED,
    STATUS_HARD_STOP,
    TOPOLOGIES,
    BlockRefusal,
    check_purpose,
    run_block,
)
from .m4c import arm_order

__all__ = [
    "SESSION_LOG_FILENAME",
    "SESSION_LOG_SCHEMA",
    "SESSION_COMPLETE",
    "SESSION_HARD_STOP",
    "SESSION_RESERVE_DEPLETED",
    "SessionRefusal",
    "check_session_request",
    "run_session",
    "session_exit_code",
    "topology_order",
]

SESSION_LOG_SCHEMA = "mapleleaf.m6a1-session-log-v1"
SESSION_LOG_FILENAME = "session_log.json"
SESSION_RUNNING = "running"
SESSION_COMPLETE = "complete"
SESSION_HARD_STOP = "hard-stop"
SESSION_RESERVE_DEPLETED = "reserve-depleted"
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
_PROTOCOL_TOPOLOGIES = ("diamond-v1", "diamond-balanced-v1")
if sorted(_PROTOCOL_TOPOLOGIES) != sorted(TOPOLOGIES):  # pragma: no cover - frozen
    raise ImportError("the session topologies must be the frozen protocol topologies")

#: ``block_executor(**kwargs)`` returns a block log; the keyword arguments are
#: those of :func:`adaptiveflow.block_runner.run_block`.
BlockExecutor = Callable[..., Mapping[str, Any]]


class SessionRefusal(BlockRefusal):
    """A session request refused before anything was created (exit 2)."""


def topology_order(seed: int) -> tuple[str, str]:
    """Frozen M4C section 5: odd seeds ``diamond-v1`` first, even seeds
    ``diamond-balanced-v1`` first (amendment 4.4)."""
    if seed % 2 == 1:
        return ("diamond-v1", "diamond-balanced-v1")
    return ("diamond-balanced-v1", "diamond-v1")


def _prior_key(entry: Mapping[str, Any]) -> tuple[int, str, bool]:
    try:
        seed, topology, eligible = entry["seed"], entry["topology"], entry["eligible"]
    except (KeyError, TypeError) as error:
        raise SessionRefusal(
            f"prior block {entry!r} needs 'seed', 'topology' and 'eligible'") from error
    if isinstance(seed, bool) or not isinstance(seed, int) or topology not in TOPOLOGIES \
            or not isinstance(eligible, bool):
        raise SessionRefusal(f"prior block {entry!r} is malformed")
    return seed, topology, eligible


def check_session_request(
    *,
    seeds: Sequence[int],
    mode: str,
    purpose: str,
    authorized_by: str | None,
    prior_blocks: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Validate a session request; returns its plan parameters.

    Raises :class:`SessionRefusal` (a :class:`BlockRefusal`) before anything
    is created.  The returned mapping has ``protocol`` (bool), ``target_n``
    (protocol sessions) and ``prior`` (the parsed prior blocks).
    """
    seeds = list(seeds)
    if not seeds:
        raise SessionRefusal("a session needs at least one seed")
    for seed in seeds:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise SessionRefusal(f"seed must be an integer, got {seed!r}")
    if len(set(seeds)) != len(seeds):
        raise SessionRefusal(f"seeds must be distinct, got {seeds}")
    try:
        for seed in seeds:
            check_purpose(seed=seed, mode=mode, purpose=purpose, authorized_by=authorized_by)
    except SessionRefusal:
        raise
    except BlockRefusal as refusal:
        raise SessionRefusal(str(refusal)) from refusal
    prior = [_prior_key(entry) for entry in prior_blocks]
    if purpose == PURPOSE_NON_PILOT:
        if prior:
            raise SessionRefusal("prior blocks apply to protocol sessions only")
        return {"protocol": False, "target_n": None, "prior": []}

    # Protocol purposes: a contiguous ascending run of primary seeds.
    primary = list(PRIMARY_SEEDS)
    if seeds != list(range(seeds[0], seeds[0] + len(seeds))) or not set(seeds) <= set(primary):
        raise SessionRefusal(
            f"a {purpose} session runs a contiguous ascending run of primary seeds "
            f"{primary[0]}-{primary[-1]} (replacements come from the reserve "
            f"{RESERVE_SEEDS[0]}-{RESERVE_SEEDS[-1]} automatically), got {seeds}")
    target_n = seeds[-1] - primary[0] + 1
    if purpose == PURPOSE_PILOT:
        if seeds != primary[:PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY]:
            raise SessionRefusal(
                f"the pilot session runs exactly seeds "
                f"{primary[:PILOT_ELIGIBLE_BLOCKS_PER_TOPOLOGY]}, got {seeds}")
    elif purpose == PURPOSE_FORMAL and not MIN_BLOCKS <= target_n <= MAX_BLOCKS:
        raise SessionRefusal(
            f"a formal session ends at seed {primary[0] - 1} + N with N in "
            f"[{MIN_BLOCKS}, {MAX_BLOCKS}], got N = {target_n}")
    if (seeds[0] == primary[0]) != (not prior):
        raise SessionRefusal(
            "a protocol session starting after seed "
            f"{primary[0]} needs the earlier sessions' blocks as prior blocks "
            "(and one starting at it takes none)")
    return {"protocol": True, "target_n": target_n, "prior": prior}


def _write_log(output_dir: Path, log: Mapping[str, Any]) -> None:
    path = output_dir / SESSION_LOG_FILENAME
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(log, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _protocol_schedule(target_n: int, excluded: Iterable[tuple[int, str]],
                       done: Sequence[tuple[int, str]]) -> dict[str, Any]:
    """The registered schedule given every exclusion so far; checks the prefix."""
    plan = plan_block_replacements(target_n, excluded_blocks=list(excluded))
    executed = [(entry["seed"], entry["topology"]) for entry in plan["execution_log"]]
    if executed[:len(done)] != list(done):
        raise RuntimeError(
            "the registered replacement schedule disagrees with the blocks already run: "
            f"planned {executed[:len(done)]}, ran {list(done)}")
    return plan


def run_session(
    *,
    seeds: Sequence[int],
    output_dir: "str | os.PathLike[str]",
    mode: str,
    purpose: str,
    authorized_by: str | None = None,
    git_commit: str | None = None,
    prior_blocks: Sequence[Mapping[str, Any]] = (),
    block_executor: BlockExecutor = run_block,
    sleeper: Callable[[float], Any] | None = None,
    clock: Callable[[], float] | None = None,
    block_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one session; return the session log (see the module docstring).

    ``block_executor`` (default :func:`adaptiveflow.block_runner.run_block`)
    receives ``seed``, ``topology``, ``output_dir``, ``mode``, ``purpose``,
    ``authorized_by``, ``git_commit`` and ``sleeper`` plus ``block_kwargs``
    (e.g. an injected ``trial_runner`` and ``environment``).  ``sleeper`` is
    shared with the blocks (cooldowns); ``clock`` (wall seconds, default
    ``time.time``) stamps the blocks in the session log.  Raises
    :class:`SessionRefusal` before creating anything.
    """
    request = check_session_request(seeds=seeds, mode=mode, purpose=purpose,
                                    authorized_by=authorized_by, prior_blocks=prior_blocks)
    output_dir = Path(output_dir)
    if output_dir.exists():
        raise SessionRefusal(f"output directory {output_dir} already exists; nothing was written")
    if request["protocol"]:
        # The prior blocks must be exactly the registered schedule up to this
        # session's first primary seed (which must be the next block).
        prior_keys = [(s, t) for s, t, _ in request["prior"]]
        try:
            plan = _protocol_schedule(
                request["target_n"], [(s, t) for s, t, e in request["prior"] if not e],
                prior_keys)
        except (RuntimeError, ValueError, TypeError) as error:
            raise SessionRefusal(str(error)) from error
        upcoming = plan["execution_log"][len(prior_keys):len(prior_keys) + 1]
        if not upcoming or (upcoming[0]["seed"], upcoming[0]["role"]) != (seeds[0], "primary"):
            raise SessionRefusal(
                f"the prior blocks do not end where seed {seeds[0]} starts; the registered "
                f"schedule continues with {upcoming or 'nothing (halted)'}")
    commit, dirty = probe_git_state(REPO_ROOT, commit=git_commit)
    if not _COMMIT_RE.fullmatch(commit):
        raise SessionRefusal(f"cannot determine a valid git commit (got {commit!r}); "
                             "pass --git-commit")
    if sleeper is None:
        sleeper = time.sleep if mode == "live" else (lambda seconds: None)
        cooldown_clock = "real" if mode == "live" else "virtual"
    else:
        cooldown_clock = "injected"
    clock = clock or time.time
    seeds = list(seeds)

    output_dir.mkdir(parents=True)
    log: dict[str, Any] = {
        "schema": SESSION_LOG_SCHEMA,
        "purpose": purpose,
        "authorized_by": authorized_by,
        "mode": mode,
        "measured": False,
        "seeds": seeds,
        "protocol": request["protocol"],
        "target_n": request["target_n"],
        "reserve_pool": list(RESERVE_SEEDS) if request["protocol"] else [],
        "prior_blocks": [{"seed": s, "topology": t, "eligible": e}
                         for s, t, e in request["prior"]],
        "commit_sha": commit,
        "git_dirty": bool(dirty),
        "cooldown_s": COOLDOWN_S,
        "cooldown_clock": cooldown_clock,
        "blocks": [],
        "exclusions": [],
        "session_cooldowns": [],
        "reserve_used": [],
        "eligible_blocks_by_topology": {topology: [] for topology in _PROTOCOL_TOPOLOGIES},
        "unreplaced_exclusions": [],
        "hard_stop": None,
        "status": SESSION_RUNNING,
        "stop_reason": None,
    }
    for seed, topology, eligible in request["prior"]:
        if eligible:
            log["eligible_blocks_by_topology"][topology].append(seed)
    _write_log(output_dir, log)

    done: list[tuple[int, str]] = [(s, t) for s, t, _ in request["prior"]]
    excluded: list[tuple[int, str]] = [(s, t) for s, t, e in request["prior"] if not e]
    validation_queue = [(seed, topology, "primary", None)
                        for seed in seeds for topology in topology_order(seed)]
    owed_cooldown = False
    try:
        while True:
            if request["protocol"]:
                plan = _protocol_schedule(request["target_n"], excluded, done)
                if len(plan["execution_log"]) == len(done):
                    if plan["halted"]:
                        log["status"] = SESSION_RESERVE_DEPLETED
                        log["stop_reason"] = (
                            "reserve seeds 3021-3040 are exhausted while a replacement is "
                            f"still required for {plan['unreplaced_exclusions']} "
                            "(amendment 4.5: stop; a new numbered amendment is needed)")
                        log["unreplaced_exclusions"] = list(plan["unreplaced_exclusions"])
                    else:
                        log["status"] = SESSION_COMPLETE
                    break
                entry = plan["execution_log"][len(done)]
                seed, topology = entry["seed"], entry["topology"]
                role, replaces = entry["role"], entry["replaces_seed"]
            else:
                if len(done) == len(validation_queue):
                    log["status"] = SESSION_COMPLETE
                    break
                seed, topology, role, replaces = validation_queue[len(done)]

            if owed_cooldown:
                # The previous block ended without its trailing cooldown:
                # keep 30 s between consecutive trials across blocks.
                sleeper(COOLDOWN_S)
                log["session_cooldowns"].append(
                    {"before_step": len(log["blocks"]) + 1, "seconds": COOLDOWN_S})
            step = len(log["blocks"]) + 1
            block_dir = output_dir / f"{step:02d}-seed{seed}-{topology}"
            started = clock()
            block = dict(block_executor(
                seed=seed, topology=topology, output_dir=block_dir, mode=mode,
                purpose=purpose, authorized_by=authorized_by, git_commit=commit,
                sleeper=sleeper, **dict(block_kwargs or {})))
            trials = list(block.get("trials", []))
            cooldowns = list(block.get("cooldowns", []))
            trailing = bool(trials) and any(
                c.get("after_position") == trials[-1].get("position") for c in cooldowns)
            status = block.get("status")
            record = {
                "step": step,
                "seed": seed,
                "topology": topology,
                "role": role,
                "replaces_seed": replaces,
                "arm_order": arm_order(seed),
                "output_dir": block_dir.name,
                "status": status,
                "block_excluded": bool(block.get("block_excluded")),
                "hard_stop": block.get("hard_stop"),
                "trials_run": len(trials),
                "trailing_cooldown": trailing,
                "started_s": started,
                "ended_s": clock(),
            }
            log["blocks"].append(record)
            if role == "replacement":
                log["reserve_used"].append(seed)
            done.append((seed, topology))
            if status == STATUS_ELIGIBLE:
                log["eligible_blocks_by_topology"][topology].append(seed)
            elif status in (STATUS_EXCLUDED, STATUS_HARD_STOP):
                excluded.append((seed, topology))
                log["exclusions"].append({
                    "step": step, "seed": seed, "topology": topology, "role": role,
                    "commit_sha": commit,
                    "reasons": sorted({e.get("reason") for e in block.get("exclusions", [])
                                       if e.get("reason")}),
                })
                if not request["protocol"] and status == STATUS_EXCLUDED:
                    log["unreplaced_exclusions"].append(
                        {"topology": topology, "replaces_seed": seed,
                         "reason": "non-pilot-validation sessions have no reserve seeds"})
            else:
                raise RuntimeError(f"block {block_dir.name} returned unknown status {status!r}")
            if status == STATUS_HARD_STOP:
                log["hard_stop"] = {"step": step, "seed": seed, "topology": topology,
                                    **dict(block.get("hard_stop") or {})}
                log["status"] = SESSION_HARD_STOP
                log["stop_reason"] = (log["hard_stop"].get("reason")
                                      or "block hard stop (amendment 1.1)")
                break
            owed_cooldown = not trailing
            _write_log(output_dir, log)
    except BaseException as error:
        log["status"] = SESSION_HARD_STOP
        log["hard_stop"] = {"step": len(log["blocks"]) + 1, "class": "session-runner-failure",
                            "reason": f"{type(error).__name__}: {error}"}
        log["stop_reason"] = log["hard_stop"]["reason"]
        raise
    finally:
        _write_log(output_dir, log)
    return log


def session_exit_code(log: Mapping[str, Any]) -> int:
    """0 complete with every block eligible or replaced; 1 complete with
    unreplaced exclusions (validation sessions); 3 hard stop; 4 reserve
    depleted (2 is the refusal of the CLI)."""
    if log["status"] == SESSION_HARD_STOP:
        return 3
    if log["status"] == SESSION_RESERVE_DEPLETED:
        return 4
    return 1 if log["unreplaced_exclusions"] else 0
