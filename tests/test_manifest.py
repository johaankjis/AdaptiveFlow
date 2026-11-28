"""Focused tests for mapleleaf.manifest (M2A offline baseline).

Covers manifest construction (experiment/run identity, full Git commit,
topology and workload identity/version and seed, policy and tool versions,
config fingerprints, artifacts, provenance), offline fingerprinting helpers,
deterministic serialisation/IO, validation of malformed manifests, and
consistency between the Python validator and
``schemas/experiment-manifest-v1.schema.json``.
"""

import copy
import hashlib
import json
import platform
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mapleleaf import manifest, workload
from mapleleaf.manifest import (
    ManifestValidationError,
    build_manifest,
    manifest_json_text,
    media_type_for,
    read_manifest,
    sha256_bytes,
    sha256_file,
    sha256_json,
    validate_manifest,
    write_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "experiment-manifest-v1.schema.json"

GIT_COMMIT_40 = "0" * 40
GIT_COMMIT_64 = "f" * 64
UTC_TIMESTAMP = "2026-11-27T09:30:00Z"

BUILD_ARGUMENTS = {
    "experiment_id": "m2-conventional-baseline",
    "run_id": "m2-run-001",
    "trial_index": 1,
    "git_commit": GIT_COMMIT_40,
    "git_dirty": False,
    "topology_id": "diamond-v1",
    "topology_version": 1,
    "policy_id": "conventional-shortest-path",
    "policy_version": 1,
    "runner": "mapleleaf-runner",
    "created_at": datetime(2026, 11, 27, 9, 30, 0, tzinfo=timezone.utc),
    "notes": "offline baseline manifest",
    "tools": {"mininet": "2.3.0", "iperf3": "3.12"},
}


class ManifestTestCase(unittest.TestCase):
    """Base fixture: a run directory with workload, topology, config, artifacts."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

        self.workload_document = workload.generate_workload(42)
        self.workload_path = self.root / "workload.json"
        workload.write_workload(self.workload_path, self.workload_document)

        self.topology_path = self.root / "diamond-v1.json"
        self.topology_path.write_text('{"topology_id": "diamond-v1"}\n', encoding="utf-8")

        self.config_path = self.root / "controller.json"
        self.config_path.write_text('{"poll_interval_s": 2}\n', encoding="utf-8")

        self.summary_path = self.root / "summary.csv"
        self.summary_path.write_text("flow,goodput_bps\nf1,123\n", encoding="utf-8")

        self.raw_log_path = self.root / "switch.log"
        self.raw_log_path.write_text("OFPT_FLOW_MOD\n", encoding="utf-8")

    def build(self, **overrides):
        arguments = copy.deepcopy(BUILD_ARGUMENTS)
        arguments.update(
            workload=self.workload_document,
            workload_path=self.workload_path,
            topology_path=self.topology_path,
            config_paths=[self.config_path],
            artifact_paths=[self.workload_path, self.summary_path, self.raw_log_path],
        )
        arguments.update(overrides)
        return build_manifest(**arguments)


class ManifestBuildTests(ManifestTestCase):
    """build_manifest records every identity the manifest must identify."""

    def test_built_manifest_validates(self):
        record = self.build()
        validate_manifest(record)
        self.assertEqual(record["schema"], "mapleleaf.experiment-manifest-v1")

    def test_manifest_identifies_experiment_run_and_git_commit(self):
        record = self.build()
        self.assertEqual(record["experiment_id"], "m2-conventional-baseline")
        self.assertEqual(record["run_id"], "m2-run-001")
        self.assertEqual(record["trial_index"], 1)
        self.assertEqual(record["git_commit"], GIT_COMMIT_40)
        self.assertFalse(record["git_dirty"])

    def test_git_dirty_is_recorded(self):
        record = self.build(git_dirty=True)
        self.assertTrue(record["git_dirty"])
        validate_manifest(record)

    def test_manifest_identifies_topology(self):
        record = self.build()
        self.assertEqual(
            record["topology"],
            {
                "topology_id": "diamond-v1",
                "topology_version": 1,
                "definition_path": str(self.topology_path),
                "definition_sha256": sha256_file(self.topology_path),
            },
        )

    def test_manifest_identifies_workload_and_seed(self):
        record = self.build()
        document = self.workload_document
        self.assertEqual(
            record["workload"],
            {
                "workload_id": document["workload_id"],
                "workload_version": document["workload_version"],
                "workload_schema": document["schema"],
                "seed": document["seed"],
                "document_path": str(self.workload_path),
                "document_sha256": sha256_file(self.workload_path),
            },
        )
        self.assertEqual(record["workload"]["seed"], 42)
        self.assertEqual(
            record["workload"]["document_sha256"],
            hashlib.sha256(self.workload_path.read_bytes()).hexdigest(),
        )

    def test_workload_block_without_path_uses_canonical_fingerprint(self):
        record = self.build(workload_path=None)
        self.assertNotIn("document_path", record["workload"])
        self.assertEqual(
            record["workload"]["document_sha256"],
            sha256_json(self.workload_document),
        )

    def test_manifest_identifies_policy(self):
        record = self.build()
        self.assertEqual(
            record["policy"],
            {"policy_id": "conventional-shortest-path", "policy_version": 1},
        )

    def test_tools_always_include_python_and_caller_tools_win(self):
        record = self.build()
        self.assertEqual(
            record["tools"],
            {
                "python": platform.python_version(),
                "mininet": "2.3.0",
                "iperf3": "3.12",
            },
        )
        # Caller-supplied tools are merged over the defaults; an explicit
        # "python" override wins, and other defaults are replaced wholesale.
        overridden = self.build(tools={"python": "3.11.2", "openvswitch": "2.17.9"})
        self.assertEqual(
            overridden["tools"],
            {"python": "3.11.2", "openvswitch": "2.17.9"},
        )

    def test_empty_tools_means_no_extra_tools(self):
        record = self.build(tools={})
        self.assertEqual(record["tools"], {"python": platform.python_version()})
        validate_manifest(record)

    def test_config_fingerprints_record_each_file(self):
        record = self.build()
        self.assertEqual(
            record["config_fingerprints"],
            {str(self.config_path): sha256_file(self.config_path)},
        )
        self.assertEqual(
            record["config_fingerprints"][str(self.config_path)],
            hashlib.sha256(self.config_path.read_bytes()).hexdigest(),
        )

    def test_artifacts_record_path_media_type_size_and_digest(self):
        record = self.build()
        expected_paths = [
            str(self.workload_path),
            str(self.summary_path),
            str(self.raw_log_path),
        ]
        self.assertEqual([entry["path"] for entry in record["artifacts"]], expected_paths)
        for entry, path in zip(record["artifacts"], expected_paths):
            self.assertEqual(entry["sha256"], hashlib.sha256(Path(path).read_bytes()).hexdigest())
            self.assertEqual(entry["size_bytes"], Path(path).stat().st_size)
        self.assertEqual(
            [entry["media_type"] for entry in record["artifacts"]],
            ["application/json", "text/csv", "text/plain"],
        )

    def test_provenance_block(self):
        record = self.build()
        self.assertEqual(
            record["provenance"],
            {
                "created_by": "mapleleaf.manifest.build_manifest",
                "created_at": UTC_TIMESTAMP,
                "runner": "mapleleaf-runner",
                "notes": "offline baseline manifest",
            },
        )

    def test_created_at_defaults_to_current_utc(self):
        record = self.build(created_at=None)
        created_at = record["provenance"]["created_at"]
        self.assertRegex(
            created_at, r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"
        )
        parsed = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ")
        self.assertLessEqual(
            parsed.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc),
            timedelta(minutes=1),
        )

    def test_created_at_converts_other_timezones_to_utc(self):
        moment = datetime(2026, 11, 27, 10, 30, 0, tzinfo=timezone(timedelta(hours=1)))
        record = self.build(created_at=moment)
        self.assertEqual(record["provenance"]["created_at"], "2026-11-27T09:30:00Z")

    def test_created_at_naive_datetime_rejected(self):
        with self.assertRaises(ManifestValidationError):
            self.build(created_at=datetime(2026, 11, 27, 9, 30, 0))

    def test_created_at_non_datetime_rejected(self):
        with self.assertRaises(ManifestValidationError):
            self.build(created_at="2026-11-27T09:30:00Z")


class ManifestBuilderRejectionTests(ManifestTestCase):
    """build_manifest rejects invalid inputs and missing files."""

    def test_rejects_invalid_git_commits(self):
        for commit in ("", "HEAD", "0" * 39, "0" * 41, "A" * 40, 123):
            with self.subTest(commit=commit):
                with self.assertRaises(ManifestValidationError):
                    self.build(git_commit=commit)

    def test_accepts_sha256_length_commit(self):
        record = self.build(git_commit=GIT_COMMIT_64)
        self.assertEqual(record["git_commit"], GIT_COMMIT_64)
        validate_manifest(record)

    def test_rejects_invalid_scalar_arguments(self):
        cases = [
            {"experiment_id": ""},
            {"run_id": ""},
            {"trial_index": 0},
            {"trial_index": True},
            {"trial_index": 1.5},
            {"topology_id": ""},
            {"topology_version": 0},
            {"policy_id": ""},
            {"policy_version": 0},
            {"runner": ""},
            {"git_dirty": "false"},
            {"notes": 7},
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(ManifestValidationError):
                    self.build(**case)

    def test_rejects_invalid_tools(self):
        # An empty mapping is accepted (it means "no extra tools"); values
        # must be non-empty strings and the mapping must be a mapping.
        for tools in ({"mininet": ""}, {"mininet": 2}, ["mininet"], 3, "mininet"):
            with self.subTest(tools=tools):
                with self.assertRaises(ManifestValidationError):
                    self.build(tools=tools)

    def test_rejects_missing_files(self):
        missing = self.root / "missing.json"
        cases = [
            {"workload_path": missing},
            {"topology_path": missing},
            {"config_paths": [missing]},
            {"artifact_paths": [missing]},
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(ManifestValidationError):
                    self.build(**case)

    def test_rejects_invalid_workload_document(self):
        broken_document = workload.generate_workload(7)
        broken_document["seed"] = -1
        with self.assertRaises(ManifestValidationError) as context:
            self.build(workload=broken_document)
        self.assertIn("workload-v1 validation", str(context.exception))

    def test_rejects_non_mapping_workload(self):
        with self.assertRaises(ManifestValidationError):
            self.build(workload=[1, 2, 3])


class ManifestValidationTests(ManifestTestCase):
    """validate_manifest enforces the documented representation."""

    def setUp(self):
        super().setUp()
        self.record = self.build()

    def _broken(self):
        return copy.deepcopy(self.record)

    def test_validate_accepts_round_tripped_manifest(self):
        validate_manifest(json.loads(json.dumps(self.record)))

    def test_rejects_non_object(self):
        with self.assertRaises(ManifestValidationError):
            validate_manifest([self.record])

    def test_rejects_missing_top_level_keys(self):
        for key in (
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
        ):
            record = self._broken()
            del record[key]
            with self.subTest(key=key):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)

    def test_optional_top_level_keys_may_be_absent(self):
        record = self._broken()
        del record["git_dirty"]
        validate_manifest(record)

    def test_rejects_unknown_top_level_key(self):
        record = self._broken()
        record["surprise"] = 1
        with self.assertRaises(ManifestValidationError):
            validate_manifest(record)

    def test_rejects_wrong_schema(self):
        record = self._broken()
        record["schema"] = "mapleleaf.experiment-manifest-v2"
        with self.assertRaises(ManifestValidationError):
            validate_manifest(record)

    def test_rejects_bad_git_commit_and_dirty_flag(self):
        for value in ("HEAD", "0" * 39, "A" * 40, "0" * 41, 123):
            record = self._broken()
            record["git_commit"] = value
            with self.subTest(git_commit=value):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)
        record = self._broken()
        record["git_dirty"] = "false"
        with self.assertRaises(ManifestValidationError):
            validate_manifest(record)

    def test_rejects_bad_trial_index(self):
        for value in (0, -1, 1.5, True, "1"):
            record = self._broken()
            record["trial_index"] = value
            with self.subTest(trial_index=value):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)

    def test_rejects_missing_and_unknown_block_keys(self):
        cases = [
            ("topology", "topology_id"),
            ("workload", "workload_id"),
            ("workload", "workload_version"),
            ("workload", "workload_schema"),
            ("workload", "seed"),
            ("policy", "policy_id"),
            ("policy", "policy_version"),
            ("provenance", "created_by"),
            ("provenance", "created_at"),
            ("provenance", "runner"),
        ]
        for block, key in cases:
            record = self._broken()
            del record[block][key]
            with self.subTest(block=block, key=key):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)
        record = self._broken()
        record["workload"]["surprise"] = 1
        with self.assertRaises(ManifestValidationError):
            validate_manifest(record)

    def test_rejects_wrong_workload_schema_constant(self):
        record = self._broken()
        record["workload"]["workload_schema"] = "mapleleaf.workload-v2"
        with self.assertRaises(ManifestValidationError):
            validate_manifest(record)

    def test_rejects_out_of_range_seed(self):
        for seed in (-1, workload.MAX_SEED + 1, 1.5, "42", True):
            record = self._broken()
            record["workload"]["seed"] = seed
            with self.subTest(seed=seed):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)

    def test_rejects_bad_sha256_fields(self):
        cases = [
            ("workload", "document_sha256"),
            ("topology", "definition_sha256"),
        ]
        for block, key in cases:
            record = self._broken()
            record[block][key] = "deadbeef"
            with self.subTest(block=block, key=key):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)
        record = self._broken()
        record["config_fingerprints"]["controller.json"] = "not-a-digest"
        with self.assertRaises(ManifestValidationError):
            validate_manifest(record)

    def test_rejects_bad_timestamps(self):
        for value in (
            "",
            "2026-11-27 09:30:00Z",
            "2026-11-27T09:30:00+00:00",
            "2026-13-27T09:30:00Z",  # month out of range
            "2026-11-27T09:30:00z",  # lowercase Z
            "2026-02-30T09:30:00Z",  # impossible date
            "2026-11-27T24:30:00Z",  # hour out of range
            20261127,
        ):
            record = self._broken()
            record["provenance"]["created_at"] = value
            with self.subTest(created_at=value):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)

    def test_rejects_bad_tools(self):
        for tools in ({}, {"mininet": ""}, {"mininet": 2}, {"": "2.3.0"}, "mininet"):
            record = self._broken()
            record["tools"] = tools
            with self.subTest(tools=tools):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)

    def test_rejects_bad_artifacts(self):
        record = self._broken()
        record["artifacts"] = {"path": "x"}
        with self.assertRaises(ManifestValidationError):
            validate_manifest(record)
        for mutation in (
            {"path": ""},
            {"media_type": ""},
            {"media_type": 1},
            {"size_bytes": -1},
            {"size_bytes": "12"},
            {"sha256": "deadbeef"},
        ):
            record = self._broken()
            record["artifacts"][0].update(mutation)
            with self.subTest(mutation=mutation):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)
        record = self._broken()
        record["artifacts"][0]["surprise"] = 1
        with self.assertRaises(ManifestValidationError):
            validate_manifest(record)

    def test_accepts_empty_fingerprint_and_artifact_provisions(self):
        record = self._broken()
        record["config_fingerprints"] = {}
        record["artifacts"] = []
        validate_manifest(record)


class ManifestFileIOTests(ManifestTestCase):
    """Deterministic serialisation and validated file IO."""

    def test_write_then_read_round_trip(self):
        record = self.build()
        path = self.root / "manifest.json"
        write_manifest(path, record)
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(json.loads(text), record)
        self.assertEqual(read_manifest(path), record)
        self.assertEqual(manifest_json_text(self.build()), text)

    def test_write_rejects_invalid_manifest(self):
        path = self.root / "manifest.json"
        record = self.build()
        record["git_commit"] = "HEAD"
        with self.assertRaises(ManifestValidationError):
            write_manifest(path, record)
        self.assertFalse(path.exists())

    def test_read_rejects_invalid_json(self):
        path = self.root / "manifest.json"
        path.write_text("not json", encoding="utf-8")
        with self.assertRaises(ManifestValidationError):
            read_manifest(path)

    def test_read_rejects_wrong_schema(self):
        record = self.build()
        record["schema"] = "mapleleaf.experiment-manifest-v2"
        path = self.root / "manifest.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaises(ManifestValidationError):
            read_manifest(path)


class FingerprintTests(unittest.TestCase):
    """Offline fingerprint helpers are stable, canonical, and sensitive."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_sha256_bytes_matches_hashlib(self):
        self.assertEqual(sha256_bytes(b"mapleleaf"), hashlib.sha256(b"mapleleaf").hexdigest())

    def test_sha256_file_matches_hashlib_and_tracks_changes(self):
        path = self.root / "controller.json"
        path.write_text('{"poll_interval_s": 2}\n', encoding="utf-8")
        first = sha256_file(path)
        self.assertEqual(first, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(sha256_file(path), first)  # stable across calls
        path.write_text('{"poll_interval_s": 3}\n', encoding="utf-8")
        self.assertNotEqual(sha256_file(path), first)  # sensitive to content

    def test_sha256_json_is_key_order_independent(self):
        self.assertEqual(
            sha256_json({"a": [1, {"b": 2}], "c": "d"}),
            sha256_json({"c": "d", "a": [1, {"b": 2}]}),
        )
        self.assertNotEqual(sha256_json({"a": 1}), sha256_json({"a": 2}))

    def test_sha256_json_rejects_non_finite_floats(self):
        with self.assertRaises(ValueError):
            sha256_json({"value": float("nan")})

    def test_sha256_file_rejects_missing_files(self):
        with self.assertRaises(OSError):
            sha256_file(self.root / "missing.json")

    def test_media_type_for_covers_common_suffixes(self):
        cases = {
            "runs/m2-run-001/workload.json": "application/json",
            "runs/m2-run-001/summary.csv": "text/csv",
            "runs/m2-run-001/switch.log": "text/plain",
            "runs/m2-run-001/notes.txt": "text/plain",
            "README.md": "text/markdown",
            "scenario.yaml": "application/yaml",
            "scenario.yml": "application/yaml",
            "runs/m2-run-001/dump.bin": "application/octet-stream",
            "no-extension": "application/octet-stream",
        }
        for path, expected in cases.items():
            self.assertEqual(media_type_for(path), expected)


class ManifestSchemaTests(ManifestTestCase):
    """The JSON schema and the Python validator describe one representation."""

    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(MANIFEST_SCHEMA_PATH.read_text(encoding="utf-8"))

    def setUp(self):
        super().setUp()
        self.record = self.build()

    def test_schema_targets_draft_2020_12(self):
        self.assertEqual(
            self.schema["$schema"],
            "https://json-schema.org/draft/2020-12/schema",
        )
        self.assertEqual(self.schema["type"], "object")
        self.assertFalse(self.schema["additionalProperties"])

    def test_schema_required_and_optional_layout(self):
        properties = self.schema["properties"]
        self.assertEqual(set(self.schema["required"]), set(properties) - {"git_dirty"})
        self.assertIn("git_dirty", properties)

    def test_built_manifest_matches_schema_key_sets(self):
        properties = self.schema["properties"]
        self.assertEqual(set(self.record), set(properties))
        self.assertEqual(
            set(self.record["topology"]), set(properties["topology"]["properties"])
        )
        self.assertEqual(
            set(self.record["workload"]), set(properties["workload"]["properties"])
        )
        self.assertEqual(
            set(self.record["policy"]),
            set(properties["policy"]["properties"])
            - {"observed_route_changes", "execution_verified"},
            "the built record uses required policy keys only; observed/verified "
            "keys are optional execution-evidence fields",
        )
        self.assertEqual(
            set(self.record["provenance"]), set(properties["provenance"]["properties"])
        )
        self.assertEqual(
            set(self.record["artifacts"][0]),
            set(properties["artifacts"]["items"]["properties"]),
        )

    def test_schema_consts_match_module_constants(self):
        properties = self.schema["properties"]
        self.assertEqual(properties["schema"]["const"], manifest.SCHEMA_NAME)
        self.assertEqual(
            properties["git_commit"]["pattern"], manifest.GIT_COMMIT_PATTERN.pattern
        )
        self.assertEqual(
            properties["workload"]["properties"]["workload_schema"]["const"],
            workload.SCHEMA_NAME,
        )
        self.assertEqual(
            properties["workload"]["properties"]["seed"]["maximum"],
            workload.MAX_SEED,
        )
        self.assertEqual(
            properties["workload"]["properties"]["seed"]["minimum"],
            workload.MIN_SEED,
        )
        self.assertEqual(
            properties["provenance"]["properties"]["created_at"]["pattern"],
            manifest.UTC_TIMESTAMP_PATTERN.pattern,
        )
        artifact_properties = properties["artifacts"]["items"]["properties"]
        self.assertEqual(
            artifact_properties["sha256"]["pattern"], manifest.SHA256_PATTERN.pattern
        )
        self.assertEqual(
            properties["topology"]["properties"]["definition_sha256"]["pattern"],
            manifest.SHA256_PATTERN.pattern,
        )

    def test_validator_rejects_manifests_missing_each_required_top_level_key(self):
        record = json.loads(json.dumps(self.record))
        for key in self.schema["required"]:
            broken = copy.deepcopy(record)
            del broken[key]
            with self.subTest(key=key):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(broken)

    def test_validator_rejects_manifests_missing_each_nested_required_key(self):
        properties = self.schema["properties"]
        for block in ("topology", "workload", "policy", "provenance"):
            for key in properties[block]["required"]:
                record = json.loads(json.dumps(self.record))
                del record[block][key]
                with self.subTest(block=block, key=key):
                    with self.assertRaises(ManifestValidationError):
                        validate_manifest(record)
        for key in properties["artifacts"]["items"]["required"]:
            record = json.loads(json.dumps(self.record))
            del record["artifacts"][0][key]
            with self.subTest(artifact_key=key):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest(record)


if __name__ == "__main__":
    unittest.main()