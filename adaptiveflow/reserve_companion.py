"""Pre-pilot reserve-seed prediction companion (seeds 3021-3040) for M4C Amendment 1.

Generates, writes, and verifies ``protocol/m4c/predictions-reserve-3021-3040.json``
from the unchanged frozen generator
``adaptiveflow.m4c.pre_registered_predictions(blocks=range(3021, 3041))``
while recording and checking the SHA-256 fingerprint of the unchanged original
``protocol/m4c/predictions.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping

from .m4c import PROTOCOL, pre_registered_predictions

__all__ = [
    "AMENDMENT_ID",
    "COMPANION_KIND",
    "DEFAULT_COMPANION_PATH",
    "GENERATOR_REF",
    "ORIGINAL_PREDICTIONS_PATH",
    "ORIGINAL_PREDICTIONS_SHA256",
    "PROTOCOL_ID",
    "RESERVE_SEEDS",
    "build_reserve_companion",
    "serialize_reserve_companion",
    "sha256_file",
    "verify_reserve_companion",
    "write_reserve_companion",
]

_REPO = Path(__file__).resolve().parents[1]

AMENDMENT_ID = "mapleleaf-m4c-protocol-v1-amendment-1"
COMPANION_KIND = "pre-registered-reserve-model-predictions-companion"
PROTOCOL_ID: str = PROTOCOL["protocol_id"]
RESERVE_SEEDS: tuple[int, ...] = tuple(range(3021, 3041))
GENERATOR_REF = "adaptiveflow.m4c.pre_registered_predictions(blocks=range(3021, 3041))"

ORIGINAL_PREDICTIONS_REL_PATH = "protocol/m4c/predictions.json"
ORIGINAL_PREDICTIONS_PATH = _REPO / ORIGINAL_PREDICTIONS_REL_PATH
DEFAULT_COMPANION_REL_PATH = "protocol/m4c/predictions-reserve-3021-3040.json"
DEFAULT_COMPANION_PATH = _REPO / DEFAULT_COMPANION_REL_PATH
ORIGINAL_PREDICTIONS_SHA256 = (
    "34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8"
)


def sha256_file(path: str | os.PathLike[str]) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of ``path``."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def serialize_reserve_companion(document: Mapping[str, Any]) -> str:
    """Serialize ``document`` using the exact canonical formatting of predictions.json."""
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def build_reserve_companion(
    *,
    original_predictions_path: str | os.PathLike[str] = ORIGINAL_PREDICTIONS_PATH,
) -> dict[str, Any]:
    """Build the reserve-seed (3021-3040) prediction companion document in memory.

    Wraps the exact output of
    ``adaptiveflow.m4c.pre_registered_predictions(blocks=range(3021, 3041))``
    with amendment metadata and the SHA-256 digest of the original frozen
    ``protocol/m4c/predictions.json``.
    """
    orig_path = Path(original_predictions_path)
    original_sha256 = sha256_file(orig_path)
    generated = pre_registered_predictions(blocks=range(3021, 3041))
    return {
        "kind": COMPANION_KIND,
        "protocol_id": PROTOCOL_ID,
        "amendment_id": AMENDMENT_ID,
        "seed_range": {
            "start": RESERVE_SEEDS[0],
            "end": RESERVE_SEEDS[-1],
        },
        "seeds": list(RESERVE_SEEDS),
        "generator": GENERATOR_REF,
        "original_predictions_path": ORIGINAL_PREDICTIONS_REL_PATH,
        "original_predictions_sha256": original_sha256,
        "predictions": generated,
    }


def write_reserve_companion(
    path: str | os.PathLike[str] = DEFAULT_COMPANION_PATH,
    *,
    original_predictions_path: str | os.PathLike[str] = ORIGINAL_PREDICTIONS_PATH,
) -> dict[str, Any]:
    """Write the reserve-seed companion JSON to ``path``, refusing existing paths."""
    target = Path(path)
    if target.exists():
        raise FileExistsError(f"refusing to overwrite existing companion path: {target}")
    doc = build_reserve_companion(original_predictions_path=original_predictions_path)
    payload = serialize_reserve_companion(doc)
    encoded = payload.encode("utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as handle:
        handle.write(encoded)
    return {
        "path": str(target),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "byte_length": len(encoded),
        "original_predictions_sha256": doc["original_predictions_sha256"],
        "seeds": list(RESERVE_SEEDS),
    }


def verify_reserve_companion(
    path: str | os.PathLike[str] = DEFAULT_COMPANION_PATH,
    *,
    original_predictions_path: str | os.PathLike[str] = ORIGINAL_PREDICTIONS_PATH,
    expected_original_sha256: str = ORIGINAL_PREDICTIONS_SHA256,
) -> dict[str, Any]:
    """Regenerate the reserve companion and compare exact bytes and original SHA-256."""
    target = Path(path)
    orig_path = Path(original_predictions_path)
    reasons: list[str] = []

    actual_orig_sha256: str | None = None
    original_match = False
    if not orig_path.is_file():
        reasons.append(f"original predictions file is missing: {orig_path}")
    else:
        actual_orig_sha256 = sha256_file(orig_path)
        original_match = actual_orig_sha256 == expected_original_sha256
        if not original_match:
            reasons.append(
                "original predictions sha256 mismatch: "
                f"expected {expected_original_sha256}, got {actual_orig_sha256}"
            )

    expected_bytes: bytes | None = None
    expected_companion_sha256: str | None = None
    if orig_path.is_file():
        regenerated = build_reserve_companion(original_predictions_path=orig_path)
        expected_bytes = serialize_reserve_companion(regenerated).encode("utf-8")
        expected_companion_sha256 = hashlib.sha256(expected_bytes).hexdigest()

    if not target.is_file():
        reasons.append(f"companion file is missing: {target}")
        return {
            "verified": False,
            "status": "missing",
            "path": str(target),
            "companion_sha256": None,
            "expected_companion_sha256": expected_companion_sha256,
            "exact_bytes_match": False,
            "original_predictions_sha256": actual_orig_sha256,
            "expected_original_predictions_sha256": expected_original_sha256,
            "original_predictions_match": original_match,
            "recorded_original_predictions_sha256": None,
            "reasons": reasons,
        }

    actual_bytes = target.read_bytes()
    actual_companion_sha256 = hashlib.sha256(actual_bytes).hexdigest()

    recorded_orig_sha256: str | None = None
    try:
        parsed = json.loads(actual_bytes.decode("utf-8"))
        if isinstance(parsed, dict):
            raw_recorded = parsed.get("original_predictions_sha256")
            if isinstance(raw_recorded, str):
                recorded_orig_sha256 = raw_recorded
        else:
            reasons.append("companion JSON root is not an object")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        reasons.append(f"companion file is not valid UTF-8 JSON: {exc}")

    if recorded_orig_sha256 != expected_original_sha256:
        reasons.append(
            "companion recorded original_predictions_sha256 mismatch: "
            f"expected {expected_original_sha256}, got {recorded_orig_sha256!r}"
        )

    exact_bytes_match = expected_bytes is not None and actual_bytes == expected_bytes
    if expected_bytes is not None and not exact_bytes_match:
        reasons.append("companion file bytes do not match regenerated output")

    verified = (
        exact_bytes_match
        and original_match
        and recorded_orig_sha256 == expected_original_sha256
        and not reasons
    )
    return {
        "verified": verified,
        "status": "verified" if verified else "invalid",
        "path": str(target),
        "companion_sha256": actual_companion_sha256,
        "expected_companion_sha256": expected_companion_sha256,
        "exact_bytes_match": exact_bytes_match,
        "original_predictions_sha256": actual_orig_sha256,
        "expected_original_predictions_sha256": expected_original_sha256,
        "original_predictions_match": original_match,
        "recorded_original_predictions_sha256": recorded_orig_sha256,
        "reasons": reasons,
    }
