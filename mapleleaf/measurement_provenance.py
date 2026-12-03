"""Read-only manifest provenance audit for recorded MapleLeaf runs.

``audit_manifest(run_dir, summary)`` checks a run's ``manifest.json`` against its
already-parsed ``summary.json``. It returns ``{"status": ..., "detail": ...}``,
where status is one of the measurement-audit words:

``verified``
    Schema, identity, clean checkout and run-contained fingerprints all agree.
``missing``
    ``manifest.json``, or a file the manifest lists, does not exist.
``invalid``
    The manifest is malformed, cannot be read (permission or other I/O error,
    reported separately from absence), contradicts the summary or a file
    digest, or does not cover every required run file.
``unverified``
    The evidence is coherent but cannot support verified identity: a dirty
    checkout, or the one known runner producer defect described below.

Known producer defect (M3.2 reactive runs, for example ``m3.2-run-006``/``-007``)
================================================================================

Since commit ``cb78fce`` the runner writes ``summary.policy_id`` from the
configured routing policy (``reactive-congestion-v1`` for ``--policy reactive``)
but builds the manifest's ``policy.policy_id`` from the static route plan, which
is always ``conventional-shortest-path``. A reactive run recorded by that
producer therefore carries a manifest whose policy identity disagrees with its
summary even though nothing was tampered with.

That exact pattern is reported as ``unverified``, never ``verified``, and only
when every other check passes and independent evidence corroborates the reactive
run:

* every other identity field, ``policy_version``, the clean checkout and the
  complete run-contained fingerprints agree;
* the manifest came from the runner (``provenance.runner`` starts with
  ``mapleleaf-runner:``);
* ``summary.policy_execution.configured_policy`` is the reactive policy and
  execution was verified;
* ``raw/decision_log.jsonl`` is covered by the manifest digests, non-empty and
  valid, carries only the reactive policy identity, and has strictly increasing
  monotonic timestamps;
* decision and route-change counts agree across the log, the summary and, when
  the manifest records them, the manifest policy block.

Attributing the mismatch to the producer is an inference from those facts. The
original artifacts were not examined here. The manifest's policy identity stays
unverified. Any contradiction makes the result ``invalid``, as does a
mismatch the evidence cannot corroborate, for example a legacy run without
``policy_execution`` or a decision log; the detail says which evidence is
missing. This module only reads files: it never rewrites a manifest.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from .decision_log import read_decision_log
from .emulation_contracts import ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE
from .manifest import read_manifest, sha256_file

__all__ = ["audit_manifest", "KNOWN_PRODUCER_MISMATCH"]

#: (manifest policy_id, summary policy_id) of the one tolerated producer defect.
KNOWN_PRODUCER_MISMATCH = (ROUTING_POLICY_CONVENTIONAL, ROUTING_POLICY_REACTIVE)

_RUNNER_PREFIX = "mapleleaf-runner:"
_DECISION_LOG = Path("raw") / "decision_log.jsonl"
_REQUIRED = tuple(Path(name) for name in ("summary.json", "workload.json", "route_plan.json"))


class _Missing(Exception):
    """A required input is absent."""


class _Invalid(Exception):
    """The evidence is malformed, unreadable or contradictory."""


def _result(status: str, detail: str) -> dict[str, str]:
    return {"status": status, "detail": detail}


def _read(action, label: str):
    """Run a read, separating absence from permission and other I/O errors."""
    try:
        return action()
    except FileNotFoundError as error:
        raise _Missing(f"{label} is absent: {error}") from error
    except PermissionError as error:
        raise _Invalid(f"{label} exists but is not readable (permission denied): {error}") from error
    except IsADirectoryError as error:
        raise _Invalid(f"{label} is a directory, not a file: {error}") from error
    except OSError as error:
        raise _Invalid(f"{label} could not be read: {error}") from error
    except (ValueError, TypeError, KeyError) as error:
        raise _Invalid(f"{label} is malformed: {error}") from error


def _identity_mismatches(document: dict[str, Any], summary: dict[str, Any]) -> list[str]:
    pairs = [
        ("experiment_id", document["experiment_id"], summary["experiment_id"]),
        ("run_id", document["run_id"], summary["run_id"]),
        ("trial_index", document["trial_index"], summary["trial_index"]),
        ("topology_id", document["topology"]["topology_id"], summary["topology_id"]),
        ("workload seed", document["workload"]["seed"], summary["seed"]),
        ("workload_id", document["workload"]["workload_id"], summary["workload_id"]),
        ("policy_id", document["policy"]["policy_id"], summary["policy_id"]),
    ]
    return [name for name, recorded, reported in pairs if recorded != reported]


def _fingerprints(root: Path, document: dict[str, Any]) -> set[Path]:
    """Verify run-contained artifact digests; return the covered relative paths."""
    resolved_root = root.resolve()
    seen: set[Path] = set()
    for artifact in document["artifacts"]:
        recorded = artifact["path"]
        parts = Path(recorded).parts
        if not parts or ".." in parts or not Path(recorded).name:
            raise _Invalid(f"invalid manifest artifact path: {recorded!r}")
        # Recorded paths may name a different checkout (for example the Ubuntu
        # host). Resolve them against this copy of the run directory.
        relative = (Path(*parts[-2:]) if len(parts) > 1 and parts[-2] == "raw"
                    else Path(parts[-1]))
        path = root / relative
        if relative in seen or not path.resolve().is_relative_to(resolved_root):
            raise _Invalid(f"duplicate or external manifest artifact: {relative}")
        size = _read(lambda: path.stat().st_size, f"manifest artifact {relative}")
        if size != artifact["size_bytes"]:
            raise _Invalid(f"artifact fingerprint mismatch (length): {relative} "
                           f"({size} bytes, manifest {artifact['size_bytes']})")
        digest = _read(lambda: sha256_file(path), f"manifest artifact {relative}")
        if digest != artifact["sha256"]:
            raise _Invalid(f"artifact fingerprint mismatch (sha256): {relative}")
        seen.add(relative)
    required = set(_REQUIRED)
    raw = root / "raw"
    entries = _read(lambda: sorted(raw.iterdir()) if raw.exists() else [], "raw directory")
    required.update(path.relative_to(root) for path in entries if path.is_file())
    uncovered = required - seen
    if uncovered:
        raise _Invalid(f"manifest does not cover {sorted(map(str, uncovered))}")
    return seen


def _is_count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _corroborate_reactive(root: Path, document: dict[str, Any], summary: dict[str, Any],
                          covered: set[Path]) -> str:
    """Check the known producer pattern; return a description of the evidence.

    Raises ``_Invalid`` naming the absent or contradictory evidence.
    """
    reason = ("manifest policy identity {!r} differs from summary {!r} and ".format(
        document["policy"]["policy_id"], summary["policy_id"]))
    if document["policy"]["policy_version"] != summary["policy_version"]:
        raise _Invalid(reason + "manifest and summary policy_version also differ")
    runner = document["provenance"]["runner"]
    if not runner.startswith(_RUNNER_PREFIX):
        raise _Invalid(reason + f"the manifest was not written by the runner ({runner!r})")
    execution = summary.get("policy_execution")
    if not isinstance(execution, dict):
        raise _Invalid(reason + "the summary has no policy_execution record; this legacy run "
                       "lacks the evidence needed to attribute the mismatch to the producer")
    if execution.get("configured_policy") != ROUTING_POLICY_REACTIVE:
        raise _Invalid(reason + "the summary's configured policy "
                       f"{execution.get('configured_policy')!r} is not {ROUTING_POLICY_REACTIVE!r}")
    if execution.get("execution_verified") is not True:
        raise _Invalid(reason + "the summary does not record verified reactive execution")
    decisions = execution.get("decision_record_count")
    changes = execution.get("route_change_count")
    if not _is_count(decisions) or not _is_count(changes):
        raise _Invalid(reason + "the summary's decision and route-change counts are malformed")
    if _DECISION_LOG not in covered:
        raise _Invalid(reason + f"{_DECISION_LOG} is not fingerprinted by the manifest")
    try:
        records = _read(lambda: read_decision_log(root / _DECISION_LOG), str(_DECISION_LOG))
    except _Missing as error:
        raise _Invalid(reason + f"no corroborating decision log: {error}") from error
    if not records:
        raise _Invalid(reason + "the decision log is empty")
    previous = -math.inf
    for position, record in enumerate(records, start=1):
        if record["policy_id"] != ROUTING_POLICY_REACTIVE:
            raise _Invalid(reason + f"decision record {position} names policy "
                           f"{record['policy_id']!r}")
        now = record["monotonic_s"]
        if not math.isfinite(now) or now <= previous:
            raise _Invalid(reason + f"decision record {position} monotonic time does not increase")
        previous = now
    logged_changes = sum(record["action"] == "switch-route" for record in records)
    if len(records) != decisions or logged_changes != changes:
        raise _Invalid(reason + f"the decision log ({len(records)} decisions, {logged_changes} "
                       f"route changes) disagrees with the summary ({decisions}, {changes})")
    policy = document["policy"]
    if "observed_route_changes" in policy and policy["observed_route_changes"] != changes:
        raise _Invalid(reason + "the manifest's observed_route_changes "
                       f"{policy['observed_route_changes']} disagrees with {changes}")
    if "execution_verified" in policy and policy["execution_verified"] is not True:
        raise _Invalid(reason + "the manifest does not record verified execution")
    manifest_counts = ("the manifest's route-change count and execution flag"
                       if "observed_route_changes" in policy and "execution_verified" in policy
                       else "the summary (the manifest records no execution counts)")
    return (f"{len(records)} valid fingerprinted {ROUTING_POLICY_REACTIVE} decisions and "
            f"{changes} route changes agree with {manifest_counts}")


def audit_manifest(run_dir: Path, summary: dict) -> dict[str, str]:
    """Audit ``run_dir/manifest.json`` against ``summary``; never writes."""
    root = Path(run_dir)
    try:
        document = _read(lambda: read_manifest(root / "manifest.json"), "manifest.json")
        try:
            mismatches = _identity_mismatches(document, summary)
        except (KeyError, TypeError) as error:
            raise _Invalid(f"summary identity is malformed: {error}") from error
        known = (mismatches == ["policy_id"]
                 and (document["policy"]["policy_id"], summary["policy_id"])
                 == KNOWN_PRODUCER_MISMATCH)
        if mismatches and not known:
            raise _Invalid(f"manifest identity does not match summary: {', '.join(mismatches)}")
        covered = _fingerprints(root, document)
        dirty = document.get("git_dirty") is True
        if not known:
            if dirty:
                return _result("unverified", "manifest identifies a dirty source checkout")
            return _result("verified",
                           f"Verified run identity and fingerprints for {len(covered)} files.")
        evidence = _corroborate_reactive(root, document, summary, covered)
        detail = (
            f"Manifest policy_id {KNOWN_PRODUCER_MISMATCH[0]!r} differs from summary "
            f"{KNOWN_PRODUCER_MISMATCH[1]!r}. The pattern matches the runner defect that "
            "built manifest policy identity from the static route plan. Other identity and "
            f"{len(covered)} fingerprints agree, and {evidence}. Producer attribution is "
            "inferred, so the recorded policy identity is not verified. The manifest was "
            "left as recorded."
        )
        if dirty:
            detail += " The manifest also identifies a dirty source checkout."
        return _result("unverified", detail)
    except _Missing as error:
        return _result("missing", str(error))
    except _Invalid as error:
        return _result("invalid", str(error))
    except (ValueError, TypeError, KeyError, IndexError, OverflowError) as error:
        return _result("invalid", f"manifest evidence is malformed: {error}")
