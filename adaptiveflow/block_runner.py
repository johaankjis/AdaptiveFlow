"""M6A.1 block runner: one ``(seed, topology)`` block of the four registered arms.

A block is the unit of exclusion and replacement of protocol amendment 1
(section 4): the four arms of one seed on one topology, run consecutively
in the frozen order :func:`adaptiveflow.m4c.arm_order` gives for the seed.
Each trial goes through exactly the runner call of
``scripts/run_m6a_trial.py`` (:func:`build_trial_call` of that script and
:func:`mapleleaf.runner.run_experiment`).

Per trial, in this order and before any outcome metric is looked at
(amendment section 4.1):

1. the trial runs; an exception from the runner is a **hard stop**
   (startup or execution failure, amendment section 1.1(3));
2. teardown must be clean, else **hard stop** (sections 1.1(3) and 6.2);
3. policy identity must be one value across the runner configuration, the
   controller environment, the summary, the execution record, the manifest,
   the decision records and the poll log, and the manifest must name the
   block's commit (section 6.3), else **hard stop** (section 1.1(3));
4. the capture is collected with
   :func:`mapleleaf.measurement_collection.collect_capture` (read-only);
   its kind must be ``synthetic`` offline and ``measured`` live, else
   **hard stop** (an evidence-label defect);
5. ``execution_verified == false``, a blocked capture, or recorded capture
   errors (failed qdisc samples) **exclude** the trial, and with it the
   whole block (section 4.2); the remaining arms still run so the block's
   artifacts and diagnostics are complete;
6. a fixed cooldown of :data:`COOLDOWN_S` (30 s, section 6.2) follows every
   trial that did not hard-stop, through the injectable sleeper.

Environment snapshots (``capture/environment_before.json`` and
``capture/environment_after.json`` in the block directory) are taken around
the block, and the block log (``block_log.json``,
:data:`BLOCK_LOG_SCHEMA`) is rewritten after every step so a crash leaves
the log of everything done so far.

Purpose gating (contract decision 4), checked before anything is created:

* ``non-pilot-validation`` accepts only seeds outside ``3001``-``3040``,
  offline or live;
* ``pilot`` and ``formal`` accept only protocol seeds ``3001``-``3040`` and
  need ``mode == "live"`` and a non-empty ``authorized_by``.

M6A.1 executes neither ``pilot`` nor ``formal``; nothing here ever starts a
live run by itself.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from mapleleaf.decision_log import read_decision_log
from mapleleaf.emulation_contracts import (
    ENV_ROUTING_POLICY,
    ROUTING_POLICY_CONVENTIONAL,
    ROUTING_POLICY_REACTIVE,
)
from mapleleaf.manifest import read_manifest
from mapleleaf.measurement_collection import collect_capture
from mapleleaf.policy_loop import read_poll_log
from mapleleaf.runner import probe_git_state, write_environment_snapshot_for

from .m4c import PROTOCOL, arm_order

__all__ = [
    "BLOCK_LOG_FILENAME",
    "BLOCK_LOG_SCHEMA",
    "BlockRefusal",
    "COOLDOWN_S",
    "PROTOCOL_ARM_POLICY",
    "PROTOCOL_SEEDS",
    "PURPOSES",
    "TOPOLOGIES",
    "block_exit_code",
    "check_block_request",
    "check_purpose",
    "purpose_note",
    "default_trial_runner",
    "run_block",
]

REPO_ROOT = Path(__file__).resolve().parents[1]
BLOCK_LOG_SCHEMA = "mapleleaf.m6a1-block-log-v1"
BLOCK_LOG_FILENAME = "block_log.json"
#: Fixed inter-trial cooldown after verified teardown (protocol amendment 1,
#: section 6.2: 30 s, approved 2026-12-04).
COOLDOWN_S = 30.0
PURPOSE_NON_PILOT = "non-pilot-validation"
PURPOSE_PILOT = "pilot"
PURPOSE_FORMAL = "formal"
PURPOSES = (PURPOSE_NON_PILOT, PURPOSE_PILOT, PURPOSE_FORMAL)
#: The protocol seeds: primary 3001-3020 and the reserve pool 3021-3040
#: (amendment section 4.3).
PROTOCOL_SEEDS = range(3001, 3041)
#: The frozen protocol topologies (M4C section 5), by topology ID.
TOPOLOGIES: dict[str, Path] = {
    topology_id: REPO_ROOT / relative
    for topology_id, relative in PROTOCOL["topologies"].items()
}
#: The protocol's arm names (``adaptiveflow.m4c.PROTOCOL["arms"]``, the
#: names ``arm_order`` returns) mapped to the runner's policy IDs.
PROTOCOL_ARM_POLICY: dict[str, str] = {
    "conventional": ROUTING_POLICY_CONVENTIONAL,
    "reactive": ROUTING_POLICY_REACTIVE,
    "adaptiveflow-r1": "adaptiveflow-r1",
    "adaptiveflow-r1-no-forecast": "adaptiveflow-r1-no-forecast",
}
if sorted(PROTOCOL_ARM_POLICY) != sorted(PROTOCOL["arms"]):  # pragma: no cover - frozen
    raise ImportError("PROTOCOL_ARM_POLICY must name exactly the frozen protocol arms")
MODES = ("offline", "live")
EXECUTION_MODES = {"offline": "offline-dry-run", "live": "live-mininet"}
#: The capture kind each mode must produce (contract section 1).
EXPECTED_CAPTURE_KIND = {"offline": "synthetic", "live": "measured"}
EVIDENCE_KIND = {"offline": "synthetic", "live": "live-unvalidated"}

STATUS_ELIGIBLE = "eligible"
STATUS_EXCLUDED = "excluded"
STATUS_HARD_STOP = "hard-stop"
STATUS_RUNNING = "running"

HARD_STOP_TRIAL_FAILED = "startup-or-execution-failure"
HARD_STOP_TEARDOWN = "teardown-not-clean"
HARD_STOP_IDENTITY = "identity-mismatch"
HARD_STOP_EVIDENCE_LABEL = "evidence-label"
HARD_STOP_BLOCK_RUNNER = "block-runner-failure"

_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
_TRIAL_SCRIPT = REPO_ROOT / "scripts" / "run_m6a_trial.py"

#: ``trial_runner(arm, run_dir, *, seed, topology_path, mode, git_commit)``
#: returns ``(run_experiment result, backend)``.
TrialRunner = Callable[..., "tuple[dict[str, Any], Any]"]


class BlockRefusal(ValueError):
    """A block request refused before anything was created (exit 2)."""


def check_block_request(
    *, seed: int, topology: str, mode: str, purpose: str, authorized_by: str | None
) -> None:
    """Purpose gating (contract decision 4); raises :class:`BlockRefusal`."""
    if topology not in TOPOLOGIES:
        raise BlockRefusal(f"topology must be one of {sorted(TOPOLOGIES)}, got {topology!r}")
    check_purpose(seed=seed, mode=mode, purpose=purpose, authorized_by=authorized_by)


def check_purpose(*, seed: int, mode: str, purpose: str, authorized_by: str | None) -> None:
    """The shared purpose and seed gate (contract decision 4).

    Used by the block runner, the session runner and
    ``scripts/run_m6a_trial.py`` alike; raises :class:`BlockRefusal`:

    * ``non-pilot-validation`` accepts only seeds outside 3001-3040, in
      either mode;
    * ``pilot`` and ``formal`` accept only protocol seeds 3001-3040, only
      with ``mode == "live"`` and a non-empty ``authorized_by``.
    """
    if purpose not in PURPOSES:
        raise BlockRefusal(f"purpose must be one of {list(PURPOSES)}, got {purpose!r}")
    if mode not in MODES:
        raise BlockRefusal(f"mode must be one of {list(MODES)}, got {mode!r}")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise BlockRefusal(f"seed must be an integer, got {seed!r}")
    protocol_seed = seed in PROTOCOL_SEEDS
    if purpose == PURPOSE_NON_PILOT:
        if protocol_seed:
            raise BlockRefusal(
                f"purpose {purpose!r} refuses protocol seed {seed}: seeds "
                f"{PROTOCOL_SEEDS.start}-{PROTOCOL_SEEDS.stop - 1} are reserved for "
                f"the authorised pilot and formal experiment")
        if authorized_by is not None:
            # An approver is only meaningful for pilot and formal runs; a
            # validation run naming one could be mistaken for an authorised
            # protocol run in its manifest (M6A.1 independent review, item 7).
            raise BlockRefusal(
                f"purpose {purpose!r} takes no --authorized-by; an approver is "
                f"recorded only for pilot and formal runs")
        return
    if not protocol_seed:
        raise BlockRefusal(
            f"purpose {purpose!r} accepts only protocol seeds "
            f"{PROTOCOL_SEEDS.start}-{PROTOCOL_SEEDS.stop - 1}, got {seed}")
    if mode != "live":
        raise BlockRefusal(f"purpose {purpose!r} runs only in live mode, not {mode!r}")
    if authorized_by is None or not str(authorized_by).strip():
        raise BlockRefusal(
            f"purpose {purpose!r} needs --authorized-by naming the approver")


# ---------------------------------------------------------------------------
# The trial runner: exactly the call of scripts/run_m6a_trial.py
# ---------------------------------------------------------------------------

_trial_module: Any = None


def _trial_script() -> Any:
    """``scripts/run_m6a_trial.py`` as a module (loaded once)."""
    global _trial_module
    if _trial_module is None:
        spec = importlib.util.spec_from_file_location("_m6a1_trial_script", _TRIAL_SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _trial_module = module
    return _trial_module


def purpose_note(purpose: str, authorized_by: str | None) -> str:
    """The purpose stamp of a trial's manifest notes and report."""
    note = f"m6a1 purpose: {purpose}"
    if authorized_by:
        note += f"; authorized by: {authorized_by}"
    return note


def default_trial_runner(
    arm: str, run_dir: Path, *, seed: int, topology_path: Path, mode: str, git_commit: str,
    purpose: str = PURPOSE_NON_PILOT, authorized_by: str | None = None,
) -> "tuple[dict[str, Any], Any]":
    """Run one trial (``arm`` is the runner policy ID) through the trial
    script's runner call.

    Offline: the offline mock backend on a fresh virtual clock (the script's
    own offline set-up).  Live: :class:`mapleleaf.mininet_adapter.MininetBackend`
    on the real clocks (needs root on the Ubuntu emulation host).  The
    purpose gate is checked again here (it raises :class:`BlockRefusal`),
    and the purpose is stamped into the trial's manifest notes.
    """
    from mapleleaf.runner import OfflineMockBackend, run_experiment

    check_purpose(seed=seed, mode=mode, purpose=purpose, authorized_by=authorized_by)
    script = _trial_script()
    argv = ["--arm", arm, "--seed", str(seed), "--topology", str(topology_path),
            "--output-dir", str(run_dir), "--mode", mode, "--git-commit", git_commit,
            "--purpose", purpose]
    if authorized_by is not None:
        argv += ["--authorized-by", authorized_by]
    try:
        args = script.build_parser().parse_args(argv)
    except SystemExit as exit_:
        raise ValueError(f"the trial script refused the arguments {argv}") from exit_
    if mode == "live":
        backend = script._live_backend()
        call = script.build_trial_call(args, backend=backend)
    else:
        clock = script.VirtualClock()
        backend = OfflineMockBackend(monotonic_clock=clock, wall_clock=clock.wall)
        call = script.build_trial_call(args, backend=backend, clock=clock, sleeper=clock.sleep)
    return run_experiment(**call), backend


def _default_environment(mode: str) -> Any:
    """The read-only environment probes around the block (never started)."""
    if mode == "live":
        from mapleleaf.mininet_adapter import MininetBackend

        return MininetBackend()
    from mapleleaf.runner import OfflineMockBackend

    return OfflineMockBackend()


def _virtual_sleep(seconds: float) -> None:
    """Offline cooldown: recorded in the block log, never waited for."""


# ---------------------------------------------------------------------------
# The block
# ---------------------------------------------------------------------------


def _identity_problems(arm: str, result: Mapping[str, Any], backend: Any, run_dir: Path,
                       commit: str) -> list[str]:
    """Every disagreement of the trial's policy identity or commit."""
    values: dict[str, Any] = {
        "summary.policy_id": result["summary"]["policy_id"],
        "policy_execution.configured_policy": result["policy_execution"]["configured_policy"],
    }
    problems: list[str] = []
    try:
        manifest = read_manifest(run_dir / "manifest.json")
    except (OSError, ValueError) as error:
        problems.append(f"manifest unreadable: {error}")
    else:
        values["manifest.policy.policy_id"] = manifest["policy"]["policy_id"]
        if manifest["git_commit"] != commit:
            problems.append(
                f"manifest git_commit {manifest['git_commit']!r} is not the block commit "
                f"{commit!r} (one block runs at one commit)")
    env = getattr(backend, "controller_env", None)
    if isinstance(env, Mapping) and env.get(ENV_ROUTING_POLICY) is not None:
        values["controller_env"] = env[ENV_ROUTING_POLICY]
    verification = result.get("policy_verification")
    if verification is not None:
        values["policy_verification.policy_id"] = verification["policy_id"]
        if verification.get("controller_policy_id") is not None:
            values["policy_verification.controller_policy_id"] = (
                verification["controller_policy_id"])
    for label, path, reader in (
        ("decision records", run_dir / "raw" / "decision_log.jsonl", read_decision_log),
        ("poll log", run_dir / "raw" / "controller_polls.jsonl", read_poll_log),
    ):
        if not path.exists():
            continue
        try:
            records = reader(path)
        except Exception:  # noqa: BLE001 - an invalid log is the verifier's finding
            continue
        foreign = sorted({r["policy_id"] for r in records} - {arm})
        if foreign:
            problems.append(f"{label} name foreign policy id(s) {foreign}")
    for label, value in sorted(values.items()):
        if value != arm:
            problems.append(f"{label} is {value!r}, the arm is {arm!r}")
    return problems


def _capture_record(readiness: Mapping[str, Any]) -> dict[str, Any]:
    capture = readiness.get("capture") or {}
    return {
        "status": readiness["status"],
        "ready": bool(readiness["ready"]),
        "capture_kind": readiness["capture_kind"],
        "schema": capture.get("schema"),
        "reasons": list(readiness["reasons"]),
    }


def _write_log(output_dir: Path, log: Mapping[str, Any]) -> None:
    path = output_dir / BLOCK_LOG_FILENAME
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(log, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def run_block(
    *,
    seed: int,
    topology: str,
    output_dir: "str | os.PathLike[str]",
    mode: str,
    purpose: str,
    authorized_by: str | None = None,
    git_commit: str | None = None,
    trial_runner: TrialRunner | None = None,
    environment: Any = None,
    sleeper: Callable[[float], Any] | None = None,
    collector: Callable[..., Mapping[str, Any]] = collect_capture,
) -> dict[str, Any]:
    """Run one ``(seed, topology)`` block; return the block log.

    Raises :class:`BlockRefusal` before creating anything when the request
    is refused (purpose gating, an existing output directory, an invalid
    commit).  Otherwise the block log is returned with ``status``
    ``eligible``, ``excluded`` or ``hard-stop``; it is also written to
    ``<output_dir>/block_log.json``.
    """
    check_block_request(seed=seed, topology=topology, mode=mode, purpose=purpose,
                        authorized_by=authorized_by)
    output_dir = Path(output_dir)
    if output_dir.exists():
        raise BlockRefusal(f"output directory {output_dir} already exists; nothing was written")
    commit, dirty = probe_git_state(REPO_ROOT, commit=git_commit)
    if not _COMMIT_RE.fullmatch(commit):
        raise BlockRefusal(f"cannot determine a valid git commit (got {commit!r}); "
                           "pass --git-commit")
    if trial_runner is None:
        trial_runner = functools.partial(default_trial_runner, purpose=purpose,
                                         authorized_by=authorized_by)
    environment = environment if environment is not None else _default_environment(mode)
    if sleeper is None:
        sleeper = time.sleep if mode == "live" else _virtual_sleep
        cooldown_clock = "real" if mode == "live" else "virtual"
    else:
        cooldown_clock = "injected"
    topology_path = TOPOLOGIES[topology]
    order = arm_order(seed)
    execution_mode = EXECUTION_MODES[mode]

    output_dir.mkdir(parents=True)
    log: dict[str, Any] = {
        "schema": BLOCK_LOG_SCHEMA,
        "purpose": purpose,
        "authorized_by": authorized_by,
        "mode": mode,
        "execution_mode": execution_mode,
        "evidence_kind": EVIDENCE_KIND[mode],
        "measured": False,
        "seed": seed,
        "topology": topology,
        "topology_path": str(topology_path.relative_to(REPO_ROOT)),
        "commit_sha": commit,
        "git_dirty": bool(dirty),
        "arm_order": list(order),
        "policy_order": [PROTOCOL_ARM_POLICY[arm] for arm in order],
        "cooldown_s": COOLDOWN_S,
        "cooldown_clock": cooldown_clock,
        "cooldowns": [],
        "environment": {},
        "trials": [],
        "exclusions": [],
        "block_excluded": False,
        "hard_stop": None,
        "status": STATUS_RUNNING,
    }

    def snapshot(stage: str) -> None:
        path = write_environment_snapshot_for(output_dir, stage, environment)
        log["environment"][stage] = str(path.relative_to(output_dir))

    snapshot("before")
    _write_log(output_dir, log)
    try:
        for position, arm in enumerate(order, start=1):
            policy_id = PROTOCOL_ARM_POLICY[arm]
            run_dir = output_dir / f"{position}-{policy_id}"
            trial = _run_trial(
                position, policy_id, run_dir, seed=seed, topology=topology,
                topology_path=topology_path, mode=mode, commit=commit,
                trial_runner=trial_runner, collector=collector)
            trial["protocol_arm"] = arm
            trial["run_dir"] = str(run_dir.relative_to(output_dir))
            log["trials"].append(trial)
            for reason in trial["exclusion_reasons"]:
                log["exclusions"].append({
                    "seed": seed, "topology": topology, "arm": arm, "policy_id": policy_id,
                    "position": position, "commit_sha": commit, "reason": reason,
                })
            if trial["hard_stop"] is not None:
                log["hard_stop"] = {"position": position, "arm": arm, "policy_id": policy_id,
                                    **trial["hard_stop"]}
                break
            _write_log(output_dir, log)
            sleeper(COOLDOWN_S)
            log["cooldowns"].append({"after_position": position, "seconds": COOLDOWN_S})
    except BaseException as error:
        log["hard_stop"] = {
            "position": len(log["trials"]) + 1, "arm": None,
            "class": HARD_STOP_BLOCK_RUNNER,
            "reason": f"the block runner itself failed: {type(error).__name__}: {error}"}
        raise
    finally:
        snapshot("after")
        if log["hard_stop"] is not None:
            log["status"] = STATUS_HARD_STOP
            log["block_excluded"] = True
        elif log["exclusions"] or len(log["trials"]) != len(order):
            log["status"] = STATUS_EXCLUDED
            log["block_excluded"] = True
        else:
            log["status"] = STATUS_ELIGIBLE
        _write_log(output_dir, log)
    return log


def _run_trial(position: int, policy_id: str, run_dir: Path, *, seed: int, topology: str,
               topology_path: Path, mode: str, commit: str, trial_runner: TrialRunner,
               collector: Callable[..., Mapping[str, Any]]) -> dict[str, Any]:
    arm = policy_id
    trial: dict[str, Any] = {
        "position": position,
        "policy_id": policy_id,
        "status": "failed",
        "error": None,
        "execution_verified": False,
        "verification_reasons": [],
        "teardown_clean": None,
        "identity_problems": [],
        "capture": None,
        "capture_errors": [],
        "exclusion_reasons": [],
        "hard_stop": None,
    }
    try:
        result, backend = trial_runner(arm, run_dir, seed=seed, topology_path=topology_path,
                                       mode=mode, git_commit=commit)
    except Exception as error:  # noqa: BLE001 - every failure is logged
        trial["error"] = f"{type(error).__name__}: {error}"
        trial["exclusion_reasons"].append(f"trial failed: {trial['error']}")
        trial["hard_stop"] = {
            "class": HARD_STOP_TRIAL_FAILED,
            "reason": f"the trial raised before completing ({trial['error']}); "
                      "startup or execution failure (amendment 1.1(3))"}
        return trial
    trial["status"] = "completed"
    execution = result["policy_execution"]
    trial["execution_verified"] = bool(execution["execution_verified"])
    verification = result.get("policy_verification") or {}
    trial["verification_reasons"] = list(verification.get("reasons", []))
    trial["teardown_clean"] = bool(result["teardown"]["clean"])
    trial["capture_errors"] = list(result.get("capture_errors", []))

    if not trial["teardown_clean"]:
        trial["exclusion_reasons"].append("teardown was not clean")
        trial["hard_stop"] = {
            "class": HARD_STOP_TEARDOWN,
            "reason": f"teardown was not clean ({result['teardown']}); amendment 1.1(3)/6.2"}
        return trial
    problems = _identity_problems(arm, result, backend, run_dir, commit)
    trial["identity_problems"] = problems
    if problems:
        trial["exclusion_reasons"].append("policy identity or commit mismatch")
        trial["hard_stop"] = {
            "class": HARD_STOP_IDENTITY,
            "reason": "; ".join(problems) + " (amendment 1.1(3))"}
        return trial
    readiness = collector(run_dir, source_execution_mode=EXECUTION_MODES[mode])
    trial["capture"] = _capture_record(readiness)
    if readiness["capture_kind"] != EXPECTED_CAPTURE_KIND[mode]:
        trial["exclusion_reasons"].append("capture kind does not match the mode")
        trial["hard_stop"] = {
            "class": HARD_STOP_EVIDENCE_LABEL,
            "reason": f"a {mode} trial collected as {readiness['capture_kind']!r}, "
                      f"expected {EXPECTED_CAPTURE_KIND[mode]!r}"}
        return trial
    if not trial["execution_verified"]:
        detail = "; ".join(trial["verification_reasons"]) or "see policy_execution"
        trial["exclusion_reasons"].append(f"execution_verified is false ({detail})")
    if not readiness["ready"]:
        trial["exclusion_reasons"].append(
            "capture blocked: " + "; ".join(readiness["reasons"][:5])
            + (f" (+{len(readiness['reasons']) - 5} more)"
               if len(readiness["reasons"]) > 5 else ""))
    if trial["capture_errors"]:
        trial["exclusion_reasons"].append(
            f"capture incomplete: {len(trial['capture_errors'])} recorded capture "
            f"error(s), first: {trial['capture_errors'][0]['error']}")
    return trial


def block_exit_code(log: Mapping[str, Any]) -> int:
    """0 eligible, 1 excluded, 3 hard stop (2 is the refusal of the CLI)."""
    return {STATUS_ELIGIBLE: 0, STATUS_EXCLUDED: 1, STATUS_HARD_STOP: 3}[log["status"]]
