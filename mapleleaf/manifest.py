"""Experiment manifests for MapleLeaf runs.

Overview
========

A manifest is a versioned, JSON-compatible record that identifies one
experiment run and everything needed to interpret, repeat, and audit it: the
manifest schema version, the experiment and run identity, the full Git commit
of the code that produced the run, the topology and workload under test
(including the explicit workload seed), the routing policy, the relevant tool
versions, fingerprints of the configuration, the run's artifacts, and
provenance for the manifest itself.

This is an *offline baseline* manifest. Building or validating a manifest
performs no network access, runs no emulation, and executes no external
commands; it only reads local files (to fingerprint them) and the clock.
Measurements themselves are produced elsewhere and referenced as artifacts.

Representation
===============

Top-level keys (schema ``mapleleaf.experiment-manifest-v1``):

``schema``
    Manifest schema name, ``"mapleleaf.experiment-manifest-v1"``.
``experiment_id``
    Stable experiment identity, for example ``"m2-conventional-baseline"``.
``run_id``
    Identity of this run, for example ``"m2-run-001"``.
``trial_index``
    1-based repeat number of this run within the experiment.
``git_commit``
    Full commit SHA (40 lowercase hex characters, or 64 for SHA-256 repos) of
    the code that produced the run.
``git_dirty``
    Optional boolean: whether the working tree was dirty at run time.
``topology``
    Block identifying the topology (see below).
``workload``
    Block identifying the workload (see below).
``policy``
    Block identifying the routing policy: ``policy_id`` and ``policy_version``.
``tools``
    Mapping of tool name to version string. Always includes ``python`` (the
    interpreter building the manifest); the caller supplies the rest, such as
    ``mininet`` or ``iperf3`` versions.
``config_fingerprints``
    Mapping of configuration path (or other fingerprint name) to a sha256 hex
    digest. Empty when the baseline records no configuration files.
``artifacts``
    List of run artifacts, each with ``path``, ``media_type``, ``size_bytes``,
    and ``sha256``. Empty when no artifacts are recorded.
``provenance``
    Block identifying how and when the manifest was made.

``topology`` block:

- ``topology_id`` (required): identity/version of the topology, for example
  ``"diamond-v1"``.
- ``topology_version``: optional explicit integer version.
- ``definition_path``: optional path of the topology definition file.
- ``definition_sha256``: sha256 hex digest of that file.

``workload`` block:

- ``workload_id`` (required): workload identity, for example
  ``"diamond-baseline-udp-v1"``.
- ``workload_version`` (required): integer version of the workload family.
- ``workload_schema`` (required): workload schema name, validated against
  ``mapleleaf.workload-v1``.
- ``seed`` (required): the explicit workload seed.
- ``document_path``: optional path of the written workload document.
- ``document_sha256``: sha256 hex digest of that document (the file's bytes
  when a path is given, otherwise the digest of the document's canonical JSON
  encoding from :func:`sha256_json`).

``provenance`` block:

- ``created_by`` (required): what built the manifest.
- ``created_at`` (required): ISO-8601 UTC timestamp, second resolution
  (``YYYY-MM-DDTHH:MM:SSZ``).
- ``runner`` (required): who or what performed the run.
- ``notes``: optional free-form notes.

Example
=======

    >>> from mapleleaf import manifest, workload
    >>> document = workload.generate_workload(seed=42)
    >>> record = manifest.build_manifest(
    ...     experiment_id="m2-conventional-baseline",
    ...     run_id="m2-run-001",
    ...     trial_index=1,
    ...     git_commit="0123456789abcdef0123456789abcdef01234567",
    ...     topology_id="diamond-v1",
    ...     topology_version=1,
    ...     workload=document,
    ...     policy_id="conventional-shortest-path",
    ...     policy_version=1,
    ...     runner="mapleleaf-runner",
    ... )
    >>> manifest.validate_manifest(record)

Fingerprinting
==============

- :func:`sha256_file` fingerprints a file's bytes.
- :func:`sha256_json` fingerprints JSON-compatible settings canonically
  (sorted keys, compact separators, escaped non-ASCII, no non-finite floats),
  so structurally equal values share a fingerprint regardless of key order.
- :func:`sha256_bytes` fingerprints raw bytes.

Schema
======

``schemas/experiment-manifest-v1.schema.json`` (JSON Schema draft 2020-12)
documents the representation. :func:`validate_manifest` implements the same
checks with the standard library so manifests can be validated offline with
no schema-validator dependency. ``manifest_json_text`` /
``write_manifest`` / ``read_manifest`` serialise manifests deterministically
(pretty-printed, sorted keys, trailing newline).

This module is part of the M2A offline baseline: standard library only, no
network access, no emulation. It shares code with ``mapleleaf.workload`` (the
workload schema constants and validator) and imports nothing from the topology
worker.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, NoReturn

from mapleleaf.workload import (
    MAX_SEED as WORKLOAD_MAX_SEED,
    MIN_SEED as WORKLOAD_MIN_SEED,
    SCHEMA_NAME as WORKLOAD_SCHEMA_NAME,
    WorkloadValidationError,
    validate_workload,
)

__all__ = [
    "ManifestValidationError",
    "build_manifest",
    "validate_manifest",
    "manifest_json_text",
    "write_manifest",
    "read_manifest",
    "canonical_json_text",
    "current_utc_timestamp",
    "format_utc_timestamp",
    "media_type_for",
    "sha256_bytes",
    "sha256_file",
    "sha256_json",
    "CREATED_BY",
    "DEFAULT_MEDIA_TYPE",
    "GIT_COMMIT_PATTERN",
    "MEDIA_TYPES_BY_SUFFIX",
    "SCHEMA_NAME",
    "SHA256_PATTERN",
    "UTC_TIMESTAMP_PATTERN",
]

SCHEMA_NAME = "mapleleaf.experiment-manifest-v1"
CREATED_BY = "mapleleaf.manifest.build_manifest"

GIT_COMMIT_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
UTC_TIMESTAMP_PATTERN = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"
)

MEDIA_TYPES_BY_SUFFIX = {
    ".json": "application/json",
    ".csv": "text/csv",
    ".log": "text/plain",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
}
DEFAULT_MEDIA_TYPE = "application/octet-stream"

PYTHON_TOOL_NAME = "python"

# Top-level key layout: everything in ``_REQUIRED_KEYS`` must be present;
# ``_OPTIONAL_KEYS`` may be omitted. Matches the JSON schema.
_REQUIRED_KEYS = (
    "schema",
    "experiment_id",
    "run_id",
    "trial_index",
    "git_commit",
    "topology",
    "workload",
    "policy",
    "tools",
    "config_fingerprints",
    "artifacts",
    "provenance",
)
_OPTIONAL_KEYS = ("git_dirty",)
_KNOWN_KEYS = _REQUIRED_KEYS + _OPTIONAL_KEYS

_TOPOLOGY_KEYS = (
    "topology_id",
    "topology_version",
    "definition_path",
    "definition_sha256",
)
_TOPOLOGY_REQUIRED = ("topology_id",)
_WORKLOAD_KEYS = (
    "workload_id",
    "workload_version",
    "workload_schema",
    "seed",
    "document_path",
    "document_sha256",
)
_WORKLOAD_REQUIRED = (
    "workload_id",
    "workload_version",
    "workload_schema",
    "seed",
)
_POLICY_KEYS = ("policy_id", "policy_version", "observed_route_changes", "execution_verified")


def _policy_block(policy_id, policy_version, observed_route_changes, execution_verified):
    block = {"policy_id": policy_id, "policy_version": policy_version}
    if observed_route_changes is not None:
        block["observed_route_changes"] = int(observed_route_changes)
    if execution_verified is not None:
        block["execution_verified"] = bool(execution_verified)
    return block
_PROVENANCE_KEYS = ("created_by", "created_at", "runner", "notes")
_PROVENANCE_REQUIRED = ("created_by", "created_at", "runner")
_ARTIFACT_KEYS = ("path", "media_type", "size_bytes", "sha256")


class ManifestValidationError(ValueError):
    """An experiment manifest failed ``experiment-manifest-v1`` validation."""


def _fail(message: str) -> NoReturn:
    raise ManifestValidationError(message)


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


def _require_sha256(value: Any, label: str) -> None:
    _require_str(value, label)
    if not SHA256_PATTERN.fullmatch(value):
        _fail(f"{label} must be a lowercase sha256 hex digest (64 characters), got {value!r}")


def _require_utc_timestamp(value: Any, label: str) -> None:
    _require_str(value, label)
    if not UTC_TIMESTAMP_PATTERN.fullmatch(value):
        _fail(
            f"{label} must be an ISO-8601 UTC timestamp like "
            f"2026-11-27T09:30:00Z, got {value!r}"
        )
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        _fail(f"{label} is not a valid calendar timestamp: {value!r}")


# --- Fingerprinting helpers -------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    """Return the sha256 hex digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | os.PathLike[str]) -> str:
    """Return the sha256 hex digest of the file at ``path``, read in chunks.

    Raises:
        OSError: If the file cannot be read.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json_text(value: Any) -> str:
    """Return the canonical JSON encoding of ``value``.

    Keys are sorted, separators are compact, non-ASCII is escaped, and
    non-finite floats are rejected, so structurally equal values always
    produce identical text.
    """
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def sha256_json(value: Any) -> str:
    """Return the sha256 hex digest of ``value``'s canonical JSON encoding.

    Use this to fingerprint inline settings (key/value maps) rather than
    files; structurally equal settings share a fingerprint regardless of key
    order.
    """
    return sha256_bytes(canonical_json_text(value).encode("utf-8"))


def media_type_for(path: str | os.PathLike[str]) -> str:
    """Return a media type for ``path`` based on its file suffix."""
    suffix = Path(os.fspath(path)).suffix.lower()
    return MEDIA_TYPES_BY_SUFFIX.get(suffix, DEFAULT_MEDIA_TYPE)


# --- Timestamps --------------------------------------------------------------------

def format_utc_timestamp(moment: datetime) -> str:
    """Format ``moment`` as an ISO-8601 UTC timestamp (``YYYY-MM-DDTHH:MM:SSZ``).

    Raises:
        ManifestValidationError: If ``moment`` is not a ``datetime`` or is not
            timezone-aware.
    """
    if not isinstance(moment, datetime):
        _fail(f"timestamp must be a datetime, got {_type_name(moment)}")
    if moment.tzinfo is None:
        _fail("timestamp must be timezone-aware (a naive datetime has no UTC offset)")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def current_utc_timestamp() -> str:
    """Return the current UTC instant as an ISO-8601 timestamp."""
    return format_utc_timestamp(datetime.now(timezone.utc))


# --- Local-file helpers for the builder ----------------------------------------------

def _sha256_of_path(path: str | os.PathLike[str], *, label: str) -> str:
    try:
        return sha256_file(path)
    except OSError as error:
        raise ManifestValidationError(
            f"{label} does not exist or is unreadable: {os.fspath(path)!r}"
        ) from error


def _size_of_path(path: str | os.PathLike[str], *, label: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError as error:
        raise ManifestValidationError(
            f"{label} does not exist or is unreadable: {os.fspath(path)!r}"
        ) from error


def _require_file_argument(
    value: Any, label: str, *, allow_none: bool
) -> str | os.PathLike[str] | None:
    if value is None:
        if not allow_none:
            _fail(f"{label} must not be None")
        return None
    if isinstance(value, (str, os.PathLike)):
        return value
    _fail(f"{label} must be a path (str or PathLike), got {_type_name(value)}")


# --- Builder ---------------------------------------------------------------------------

def build_manifest(
    *,
    experiment_id: str,
    run_id: str,
    trial_index: int,
    git_commit: str,
    topology_id: str,
    workload: Mapping[str, Any],
    policy_id: str,
    policy_version: int,
    observed_route_changes: int | None = None,
    execution_verified: bool | None = None,
    runner: str,
    tools: Mapping[str, str] | None = None,
    git_dirty: bool = False,
    topology_version: int | None = None,
    topology_path: str | os.PathLike[str] | None = None,
    workload_path: str | os.PathLike[str] | None = None,
    config_paths: Iterable[str | os.PathLike[str]] = (),
    artifact_paths: Iterable[str | os.PathLike[str]] = (),
    created_at: datetime | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Build an ``experiment-manifest-v1`` record for one offline baseline run.

    Args:
        experiment_id: Stable experiment identity.
        run_id: Identity of this run.
        trial_index: 1-based repeat number of this run.
        git_commit: Full commit SHA of the code that produced the run (40 or
            64 lowercase hex characters).
        topology_id: Topology identity/version, for example ``"diamond-v1"``.
        workload: The workload document (validated with
            :func:`mapleleaf.workload.validate_workload`).
        policy_id: Routing policy identity, for example
            ``"conventional-shortest-path"``.
        policy_version: Integer routing policy version.
        runner: Who or what performed the run.
        tools: Optional mapping of extra tool name to version string. Merged
            over ``{"python": <interpreter version>}``.
        git_dirty: Whether the working tree was dirty at run time.
        topology_version: Optional explicit integer topology version.
        topology_path: Optional topology definition file; fingerprinted into
            the topology block when given.
        workload_path: Optional written workload document; fingerprinted into
            the workload block when given. Without a path, the workload block
            records the digest of the document's canonical JSON encoding.
        config_paths: Configuration files to fingerprint, in order.
        artifact_paths: Run artifacts to record (path, media type, size,
            sha256), in order.
        created_at: Optional timezone-aware instant for the manifest; defaults
            to now (UTC).
        notes: Optional free-form notes.

    Returns:
        A new JSON-compatible ``mapleleaf.experiment-manifest-v1`` record.

    Raises:
        ManifestValidationError: If any argument is invalid, a referenced file
            is missing, or the workload document fails workload-v1 validation.
    """
    _require_str(experiment_id, "experiment_id")
    _require_str(run_id, "run_id")
    _require_int(trial_index, "trial_index", minimum=1)
    _require_str(git_commit, "git_commit")
    if not GIT_COMMIT_PATTERN.fullmatch(git_commit):
        _fail(
            "git_commit must be a full commit SHA (40 or 64 lowercase hex "
            f"characters), got {git_commit!r}"
        )
    _require_str(topology_id, "topology_id")
    _require_str(policy_id, "policy_id")
    _require_int(policy_version, "policy_version", minimum=1)
    _require_str(runner, "runner")
    if not isinstance(git_dirty, bool):
        _fail(f"git_dirty must be a boolean, got {_type_name(git_dirty)}")
    if topology_version is not None:
        _require_int(topology_version, "topology_version", minimum=1)
    if notes is not None:
        _require_str(notes, "notes")
    _require_file_argument(topology_path, "topology_path", allow_none=True)
    _require_file_argument(workload_path, "workload_path", allow_none=True)

    if not isinstance(workload, Mapping):
        _fail(f"workload must be a mapping, got {_type_name(workload)}")
    try:
        validate_workload(workload)
    except WorkloadValidationError as error:
        raise ManifestValidationError(
            f"workload document failed workload-v1 validation: {error}"
        ) from error

    tools_block = {PYTHON_TOOL_NAME: platform.python_version()}
    if tools is not None:
        if not isinstance(tools, Mapping):
            _fail(f"tools must be a mapping of tool name to version string, got {_type_name(tools)}")
        for name, version in tools.items():
            _require_str(name, "tools key")
            _require_str(version, f"tools[{name!r}]")
            tools_block[name] = version

    topology_block: dict[str, Any] = {"topology_id": topology_id}
    if topology_version is not None:
        topology_block["topology_version"] = topology_version
    if topology_path is not None:
        topology_block["definition_path"] = os.fspath(topology_path)
        topology_block["definition_sha256"] = _sha256_of_path(
            topology_path, label="topology_path"
        )

    workload_block: dict[str, Any] = {
        "workload_id": workload["workload_id"],
        "workload_version": workload["workload_version"],
        "workload_schema": workload["schema"],
        "seed": workload["seed"],
    }
    if workload_path is not None:
        workload_block["document_path"] = os.fspath(workload_path)
        workload_block["document_sha256"] = _sha256_of_path(
            workload_path, label="workload_path"
        )
    else:
        workload_block["document_sha256"] = sha256_json(workload)

    config_fingerprints: dict[str, str] = {}
    for path in config_paths:
        _require_file_argument(path, "config_paths entry", allow_none=False)
        key = os.fspath(path)
        config_fingerprints[key] = _sha256_of_path(path, label="config_paths entry")

    artifacts: list[dict[str, Any]] = []
    for path in artifact_paths:
        _require_file_argument(path, "artifact_paths entry", allow_none=False)
        entry_path = os.fspath(path)
        artifacts.append(
            {
                "path": entry_path,
                "media_type": media_type_for(entry_path),
                "size_bytes": _size_of_path(path, label="artifact_paths entry"),
                "sha256": _sha256_of_path(path, label="artifact_paths entry"),
            }
        )

    if created_at is None:
        created_at_text = current_utc_timestamp()
    else:
        created_at_text = format_utc_timestamp(created_at)

    provenance_block: dict[str, Any] = {
        "created_by": CREATED_BY,
        "created_at": created_at_text,
        "runner": runner,
    }
    if notes is not None:
        provenance_block["notes"] = notes

    return {
        "schema": SCHEMA_NAME,
        "experiment_id": experiment_id,
        "run_id": run_id,
        "trial_index": trial_index,
        "git_commit": git_commit,
        "git_dirty": git_dirty,
        "topology": topology_block,
        "workload": workload_block,
        "policy": _policy_block(
            policy_id, policy_version, observed_route_changes, execution_verified
        ),
        "tools": tools_block,
        "config_fingerprints": config_fingerprints,
        "artifacts": artifacts,
        "provenance": provenance_block,
    }


# --- Validation ----------------------------------------------------------------------

def _require_block(
    block: Any,
    label: str,
    *,
    required: tuple[str, ...],
    known: tuple[str, ...],
) -> None:
    _require_mapping(block, f"manifest {label} block")
    missing = [key for key in required if key not in block]
    if missing:
        listed = ", ".join(repr(key) for key in missing)
        _fail(f"manifest {label} block is missing required key(s): {listed}")
    unknown = sorted(set(block) - set(known))
    if unknown:
        _fail(f"manifest {label} block contains unexpected key(s): {', '.join(unknown)}")


def _validate_topology_block(block: Any) -> None:
    _require_block(
        block, "topology", required=_TOPOLOGY_REQUIRED, known=_TOPOLOGY_KEYS
    )
    _require_str(block["topology_id"], "manifest topology.topology_id")
    if "topology_version" in block:
        _require_int(
            block["topology_version"], "manifest topology.topology_version", minimum=1
        )
    if "definition_path" in block:
        _require_str(block["definition_path"], "manifest topology.definition_path")
    if "definition_sha256" in block:
        _require_sha256(
            block["definition_sha256"], "manifest topology.definition_sha256"
        )


def _validate_workload_block(block: Any) -> None:
    _require_block(
        block, "workload", required=_WORKLOAD_REQUIRED, known=_WORKLOAD_KEYS
    )
    _require_str(block["workload_id"], "manifest workload.workload_id")
    _require_int(
        block["workload_version"], "manifest workload.workload_version", minimum=1
    )
    if block["workload_schema"] != WORKLOAD_SCHEMA_NAME:
        _fail(
            f"manifest workload.workload_schema must be {WORKLOAD_SCHEMA_NAME!r}, "
            f"got {block['workload_schema']!r}"
        )
    _require_int(
        block["seed"],
        "manifest workload.seed",
        minimum=WORKLOAD_MIN_SEED,
        maximum=WORKLOAD_MAX_SEED,
    )
    if "document_path" in block:
        _require_str(block["document_path"], "manifest workload.document_path")
    if "document_sha256" in block:
        _require_sha256(
            block["document_sha256"], "manifest workload.document_sha256"
        )


def _validate_policy_block(block: Any) -> None:
    required = ("policy_id", "policy_version")
    _require_block(block, "policy", required=required, known=_POLICY_KEYS)
    _require_str(block["policy_id"], "manifest policy.policy_id")
    _require_int(block["policy_version"], "manifest policy.policy_version", minimum=1)
    if "observed_route_changes" in block:
        _require_int(block["observed_route_changes"], "manifest policy.observed_route_changes", minimum=0)
    if "execution_verified" in block:
        if not isinstance(block["execution_verified"], bool):
            _fail("manifest policy.execution_verified must be a boolean")


def _validate_tools(tools: Any) -> None:
    _require_mapping(tools, "manifest tools")
    if not tools:
        _fail("manifest tools must contain at least one tool version")
    for name, version in tools.items():
        _require_str(name, "manifest tools key")
        _require_str(version, f"manifest tools[{name!r}]")


def _validate_config_fingerprints(fingerprints: Any) -> None:
    _require_mapping(fingerprints, "manifest config_fingerprints")
    for name, digest in fingerprints.items():
        _require_str(name, "manifest config_fingerprints key")
        _require_sha256(digest, f"manifest config_fingerprints[{name!r}]")


def _validate_artifacts(artifacts: Any) -> None:
    if not isinstance(artifacts, list):
        _fail(f"manifest artifacts must be a list, got {_type_name(artifacts)}")
    for position, artifact in enumerate(artifacts):
        label = f"artifacts[{position}]"
        _require_block(artifact, label, required=_ARTIFACT_KEYS, known=_ARTIFACT_KEYS)
        _require_str(artifact["path"], f"manifest {label}.path")
        _require_str(artifact["media_type"], f"manifest {label}.media_type")
        _require_int(artifact["size_bytes"], f"manifest {label}.size_bytes", minimum=0)
        _require_sha256(artifact["sha256"], f"manifest {label}.sha256")


def _validate_provenance(block: Any) -> None:
    _require_block(
        block, "provenance", required=_PROVENANCE_REQUIRED, known=_PROVENANCE_KEYS
    )
    _require_str(block["created_by"], "manifest provenance.created_by")
    _require_utc_timestamp(block["created_at"], "manifest provenance.created_at")
    _require_str(block["runner"], "manifest provenance.runner")
    if "notes" in block:
        _require_str(
            block["notes"], "manifest provenance.notes", minimum_length=0
        )


def validate_manifest(document: Any) -> None:
    """Validate a ``mapleleaf.experiment-manifest-v1`` manifest document.

    Checks the documented representation: schema identity, experiment/run
    identity, trial index, full Git commit format, the topology, workload,
    policy, tools, config fingerprint, artifact, and provenance blocks, and
    cross-checks the workload block against the workload-v1 schema constants.

    Raises:
        ManifestValidationError: If ``document`` does not conform to the
            experiment-manifest-v1 representation (mirrors
            ``schemas/experiment-manifest-v1.schema.json``).
    """
    _require_mapping(document, "manifest")
    missing = [key for key in _REQUIRED_KEYS if key not in document]
    if missing:
        listed = ", ".join(repr(key) for key in missing)
        _fail(f"manifest is missing required key(s): {listed}")
    unknown = sorted(set(document) - set(_KNOWN_KEYS))
    if unknown:
        _fail(f"manifest contains unexpected key(s): {', '.join(unknown)}")

    if document["schema"] != SCHEMA_NAME:
        _fail(f"manifest schema must be {SCHEMA_NAME!r}, got {document['schema']!r}")
    _require_str(document["experiment_id"], "manifest experiment_id")
    _require_str(document["run_id"], "manifest run_id")
    _require_int(document["trial_index"], "manifest trial_index", minimum=1)

    _require_str(document["git_commit"], "manifest git_commit")
    if not GIT_COMMIT_PATTERN.fullmatch(document["git_commit"]):
        _fail(
            "manifest git_commit must be a full commit SHA (40 or 64 lowercase "
            f"hex characters), got {document['git_commit']!r}"
        )
    if "git_dirty" in document and not isinstance(document["git_dirty"], bool):
        _fail(
            f"manifest git_dirty must be a boolean, got {_type_name(document['git_dirty'])}"
        )

    _validate_topology_block(document["topology"])
    _validate_workload_block(document["workload"])
    _validate_policy_block(document["policy"])
    _validate_tools(document["tools"])
    _validate_config_fingerprints(document["config_fingerprints"])
    _validate_artifacts(document["artifacts"])
    _validate_provenance(document["provenance"])


# --- Serialisation and I/O -------------------------------------------------------------

def manifest_json_text(document: Any) -> str:
    """Return the deterministic JSON text for a validated manifest.

    Pretty-printed with sorted keys and a trailing newline, so manifest files
    are diffable across runs and their sha256 digests are stable.
    """
    validate_manifest(document)
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def write_manifest(path: str | os.PathLike[str], document: Any) -> None:
    """Validate ``document`` and write it as JSON text to ``path``."""
    Path(path).write_text(manifest_json_text(document), encoding="utf-8")


def read_manifest(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read, parse, and validate the manifest at ``path``.

    Raises:
        ManifestValidationError: If the file is not valid JSON or does not
            conform to the experiment-manifest-v1 representation.
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ManifestValidationError(
            f"manifest file {os.fspath(path)!r} is not valid JSON: {error}"
        ) from error
    validate_manifest(document)
    return document