"""Focused tests for mapleleaf.workload (M2A offline baseline).

Covers reproducibility of the deterministic generator, seed variation, phase
rate invariants for every supported seed sweep, input validation, deterministic
serialisation/IO, and consistency between the Python validator and
``schemas/workload-v1.schema.json``.
"""

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from mapleleaf import workload
from mapleleaf.workload import (
    WorkloadValidationError,
    generate_workload,
    read_workload,
    validate_workload,
    workload_json_text,
    write_workload,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKLOAD_SCHEMA_PATH = REPO_ROOT / "schemas" / "workload-v1.schema.json"

# Seeds exercised by the invariant sweep: a dense block plus larger values and
# both supported boundaries. "Every supported seed" is argued by the band
# construction; this sweep guards it empirically.
SEED_SWEEP = [*range(64), 1234, 999_999, workload.MAX_SEED]

TOP_LEVEL_KEYS = {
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
}


def _rate_matrix(document):
    return {
        phase["phase_id"]: {
            flow["flow_id"]: flow["offered_rate_bps"] for flow in phase["flows"]
        }
        for phase in document["phases"]
    }


def _rate_vector(document):
    return tuple(
        (phase["phase_id"], flow["flow_id"], flow["offered_rate_bps"])
        for phase in document["phases"]
        for flow in phase["flows"]
    )


def _structure(document):
    """Return the document with all seed-dependent values zeroed.

    Zeroes the top-level ``seed``, every per-flow offered rate, and every
    phase total, leaving exactly the seed-independent structure (timings,
    flow IDs, endpoints, ports, packet sizes, units) for comparison.
    """
    structural = copy.deepcopy(document)
    structural["seed"] = 0
    for phase in structural["phases"]:
        phase["total_offered_rate_bps"] = 0
        for flow in phase["flows"]:
            flow["offered_rate_bps"] = 0
    return structural


class WorkloadShapeTests(unittest.TestCase):
    """The generated document matches the documented v1 representation."""

    def test_module_constants_describe_v1_family(self):
        self.assertEqual(workload.SCHEMA_NAME, "mapleleaf.workload-v1")
        self.assertEqual(workload.WORKLOAD_ID, "diamond-baseline-udp-v1")
        self.assertEqual(workload.WORKLOAD_VERSION, 1)
        self.assertEqual(workload.PROTOCOL, "udp")

    def test_timeline_constants_are_consistent(self):
        self.assertEqual(workload.SETUP_MARGIN_S, 10)
        self.assertEqual(workload.PHASE_DURATION_S, 20)
        self.assertEqual(workload.INTER_PHASE_GAP_S, 10)
        self.assertEqual(workload.UNCONGESTED_START_S, 10)
        self.assertEqual(workload.UNCONGESTED_END_S, 30)
        self.assertEqual(workload.CONGESTED_START_S, 40)
        self.assertEqual(workload.CONGESTED_END_S, 60)
        self.assertEqual(workload.TRIAL_DURATION_S, workload.CONGESTED_END_S)
        self.assertEqual(workload.PHASE_IDS, ("uncongested", "congested"))

    def test_generated_document_has_documented_shape(self):
        document = generate_workload(0)
        self.assertEqual(set(document), TOP_LEVEL_KEYS)
        self.assertEqual(document["protocol"], "udp")
        self.assertEqual(document["time_unit"], "second")
        self.assertEqual(document["time_origin"], "run-start")
        self.assertEqual(document["rate_unit"], "bit/s")
        self.assertEqual(document["packet_size_unit"], "byte")
        self.assertEqual(document["trial_duration_s"], 60)
        self.assertEqual(document["reference_bottleneck_bps"], 10_000_000)
        self.assertEqual(
            document["generator"],
            {
                "module": "mapleleaf.workload",
                "function": "generate_workload",
                "derivation": "sha256",
            },
        )

        uncongested, congested = document["phases"]
        self.assertEqual(uncongested["phase_id"], "uncongested")
        self.assertEqual(
            (uncongested["start_s"], uncongested["end_s"], uncongested["duration_s"]),
            (10, 30, 20),
        )
        self.assertEqual(congested["phase_id"], "congested")
        self.assertEqual(
            (congested["start_s"], congested["end_s"], congested["duration_s"]),
            (40, 60, 20),
        )

        for phase in document["phases"]:
            self.assertEqual(
                [flow["flow_id"] for flow in phase["flows"]], list(workload.FLOW_IDS)
            )
            self.assertEqual(
                [flow["dst_port"] for flow in phase["flows"]],
                [5001, 5002, 5003, 5004],
            )
            for flow in phase["flows"]:
                self.assertEqual((flow["src"], flow["dst"]), ("h1", "h2"))
                self.assertEqual(flow["packet_size_bytes"], 1024)
                self.assertIsInstance(flow["offered_rate_bps"], int)

    def test_generated_document_is_json_compatible(self):
        text = json.dumps(generate_workload(42))
        self.assertEqual(json.loads(text), generate_workload(42))


class WorkloadReproducibilityTests(unittest.TestCase):
    """generate_workload is a pure, explicitly stable derivation."""

    def test_same_seed_reproduces_identical_documents(self):
        for seed in (0, 7, 42, 999_999, workload.MAX_SEED):
            self.assertEqual(generate_workload(seed), generate_workload(seed))

    def test_generated_documents_are_independent_copies(self):
        first = generate_workload(42)
        second = generate_workload(42)
        first["phases"][0]["flows"][0]["offered_rate_bps"] = -1
        self.assertNotEqual(
            first["phases"][0]["flows"][0]["offered_rate_bps"],
            second["phases"][0]["flows"][0]["offered_rate_bps"],
        )
        validate_workload(second)  # mutating one document leaves the other valid

    def test_golden_rates_seed_42(self):
        document = generate_workload(42)
        self.assertEqual(
            _rate_matrix(document),
            {
                "uncongested": {
                    "f1": 1_000_000,
                    "f2": 1_950_000,
                    "f3": 1_150_000,
                    "f4": 1_100_000,
                },
                "congested": {
                    "f1": 3_800_000,
                    "f2": 3_450_000,
                    "f3": 3_700_000,
                    "f4": 3_750_000,
                },
            },
        )
        self.assertEqual(
            {p["phase_id"]: p["total_offered_rate_bps"] for p in document["phases"]},
            {"uncongested": 5_200_000, "congested": 14_700_000},
        )

    def test_golden_rates_seed_0(self):
        document = generate_workload(0)
        self.assertEqual(
            _rate_matrix(document),
            {
                "uncongested": {
                    "f1": 1_400_000,
                    "f2": 1_400_000,
                    "f3": 1_250_000,
                    "f4": 2_000_000,
                },
                "congested": {
                    "f1": 3_200_000,
                    "f2": 4_000_000,
                    "f3": 3_500_000,
                    "f4": 3_650_000,
                },
            },
        )
        self.assertEqual(
            {p["phase_id"]: p["total_offered_rate_bps"] for p in document["phases"]},
            {"uncongested": 6_050_000, "congested": 14_350_000},
        )

    def test_golden_canonical_json_fingerprint(self):
        # Guards accidental changes to the derivation or the representation.
        for seed, expected in (
            (42, "fe13a365843adc1436931f86c373d96e011ec354bdb7a1981d5c40ee9b010cf9"),
            (0, "f70448677f52b47cdc784dcddff1c3e16bb7fd313338958eaf5e997557e67ab1"),
        ):
            canonical = json.dumps(
                generate_workload(seed), sort_keys=True, separators=(",", ":")
            )
            self.assertEqual(
                hashlib.sha256(canonical.encode("utf-8")).hexdigest(), expected
            )


class WorkloadSeedVariationTests(unittest.TestCase):
    """Only the offered rates vary with the seed; the schedule overlays."""

    def test_structure_is_seed_independent(self):
        structures = {
            json.dumps(_structure(generate_workload(seed)), sort_keys=True)
            for seed in range(32)
        }
        self.assertEqual(len(structures), 1)

    def test_rates_vary_across_seeds(self):
        vectors = {_rate_vector(generate_workload(seed)) for seed in range(32)}
        self.assertGreater(len(vectors), 1)

    def test_phase_bands_are_disjoint_per_seed(self):
        for seed in (0, 1, 2, 3, 42):
            uncongested, congested = generate_workload(seed)["phases"]
            for low_flow, high_flow in zip(uncongested["flows"], congested["flows"]):
                self.assertLess(
                    low_flow["offered_rate_bps"], high_flow["offered_rate_bps"]
                )


class WorkloadInvariantTests(unittest.TestCase):
    """Phase totals straddle the reference bottleneck for every supported seed."""

    def test_phase_totals_straddle_bottleneck_for_seed_sweep(self):
        for seed in SEED_SWEEP:
            with self.subTest(seed=seed):
                document = generate_workload(seed)
                bottleneck = document["reference_bottleneck_bps"]
                uncongested, congested = document["phases"]
                for phase in (uncongested, congested):
                    total = sum(flow["offered_rate_bps"] for flow in phase["flows"])
                    self.assertEqual(phase["total_offered_rate_bps"], total)
                self.assertLess(
                    uncongested["total_offered_rate_bps"], bottleneck
                )
                self.assertGreater(
                    congested["total_offered_rate_bps"], bottleneck
                )
                # Design bands keep every seed clear of the bottleneck:
                # [40%, 80%] uncongested, [120%, 160%] congested.
                self.assertGreaterEqual(
                    uncongested["total_offered_rate_bps"], int(bottleneck * 0.4)
                )
                self.assertLessEqual(
                    uncongested["total_offered_rate_bps"], int(bottleneck * 0.8)
                )
                self.assertGreaterEqual(
                    congested["total_offered_rate_bps"], int(bottleneck * 1.2)
                )
                self.assertLessEqual(
                    congested["total_offered_rate_bps"], int(bottleneck * 1.6)
                )

    def test_rates_quantized_to_50kbps_at_default_bottleneck(self):
        for seed in (0, 5, 42, 1_234):
            for phase in generate_workload(seed)["phases"]:
                for flow in phase["flows"]:
                    self.assertEqual(flow["offered_rate_bps"] % 50_000, 0)

    def test_invariants_hold_for_custom_bottleneck_rates(self):
        for bottleneck_bps in (
            workload.MIN_BOTTLENECK_BPS,
            1_000_000,
            20_000_000,
            workload.MAX_BOTTLENECK_BPS,
        ):
            for seed in (0, 1, 42, workload.MAX_SEED):
                with self.subTest(bottleneck_bps=bottleneck_bps, seed=seed):
                    document = generate_workload(seed, bottleneck_bps=bottleneck_bps)
                    self.assertEqual(
                        document["reference_bottleneck_bps"], bottleneck_bps
                    )
                    uncongested, congested = document["phases"]
                    self.assertLess(
                        uncongested["total_offered_rate_bps"], bottleneck_bps
                    )
                    self.assertGreater(
                        congested["total_offered_rate_bps"], bottleneck_bps
                    )
                    validate_workload(document)


class WorkloadInputValidationTests(unittest.TestCase):
    """Unsupported seeds and bottleneck rates are rejected."""

    def test_supported_seed_boundaries_generate(self):
        validate_workload(generate_workload(0))
        validate_workload(generate_workload(workload.MAX_SEED))

    def test_rejects_unsupported_seeds(self):
        for seed in (-1, workload.MAX_SEED + 1, 2**64, 1.5, "42", None, True):
            with self.subTest(seed=seed):
                with self.assertRaises(WorkloadValidationError):
                    generate_workload(seed)

    def test_rejects_out_of_range_bottlenecks(self):
        for bottleneck_bps in (
            0,
            workload.MIN_BOTTLENECK_BPS - 1,
            workload.MAX_BOTTLENECK_BPS + 1,
            10_000_000.0,
            "10000000",
            True,
            None,
        ):
            with self.subTest(bottleneck_bps=bottleneck_bps):
                with self.assertRaises(WorkloadValidationError):
                    generate_workload(0, bottleneck_bps=bottleneck_bps)


class WorkloadDocumentValidationTests(unittest.TestCase):
    """validate_workload enforces the documented representation."""

    def setUp(self):
        # Pure JSON types (no integer/bool subtleties from in-memory build).
        self.document = json.loads(json.dumps(generate_workload(42)))

    def _broken(self):
        return copy.deepcopy(self.document)

    def test_validator_accepts_generated_documents(self):
        for seed in (0, 1, 7, 42, 999, workload.MAX_SEED):
            validate_workload(generate_workload(seed))

    def test_rejects_non_object(self):
        with self.assertRaises(WorkloadValidationError):
            validate_workload([generate_workload(0)])

    def test_rejects_missing_keys(self):
        for key in ("schema", "seed", "phases", "generator", "time_unit"):
            document = self._broken()
            del document[key]
            with self.subTest(key=key):
                with self.assertRaises(WorkloadValidationError):
                    validate_workload(document)

    def test_rejects_unknown_top_level_key(self):
        document = self._broken()
        document["surprise"] = 1
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)

    def test_rejects_wrong_schema(self):
        document = self._broken()
        document["schema"] = "mapleleaf.workload-v2"
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)

    def test_rejects_wrong_workload_version(self):
        document = self._broken()
        document["workload_version"] = 0
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)

    def test_rejects_wrong_protocol_and_units(self):
        for key, value in (
            ("protocol", "tcp"),
            ("time_unit", "millisecond"),
            ("time_origin", "epoch"),
            ("rate_unit", "byte/s"),
            ("packet_size_unit", "bit"),
        ):
            document = self._broken()
            document[key] = value
            with self.subTest(key=key, value=value):
                with self.assertRaises(WorkloadValidationError):
                    validate_workload(document)

    def test_rejects_out_of_range_seed(self):
        for seed in (-1, workload.MAX_SEED + 1, 1.5, "42", True):
            document = self._broken()
            document["seed"] = seed
            with self.subTest(seed=seed):
                with self.assertRaises(WorkloadValidationError):
                    validate_workload(document)

    def test_rejects_uncongested_total_at_or_above_bottleneck(self):
        document = self._broken()
        uncongested = document["phases"][0]
        for flow in uncongested["flows"]:
            flow["offered_rate_bps"] *= 3  # >= 3,000,000 per flow
        uncongested["total_offered_rate_bps"] = sum(
            flow["offered_rate_bps"] for flow in uncongested["flows"]
        )
        self.assertGreaterEqual(
            uncongested["total_offered_rate_bps"], document["reference_bottleneck_bps"]
        )
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)

    def test_rejects_congested_total_at_or_below_bottleneck(self):
        document = self._broken()
        congested = document["phases"][1]
        for flow in congested["flows"]:
            flow["offered_rate_bps"] = 1_000_000
        congested["total_offered_rate_bps"] = 4_000_000
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)

    def test_rejects_total_mismatch(self):
        document = self._broken()
        document["phases"][0]["flows"][0]["offered_rate_bps"] += 50_000
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)

    def test_rejects_phase_count(self):
        document = self._broken()
        del document["phases"][1]
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)

    def test_rejects_phase_id_misordering(self):
        document = self._broken()
        document["phases"][0]["phase_id"] = "congested"
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)

    def test_rejects_phase_window_problems(self):
        cases = []
        overlapping = self._broken()
        overlapping["phases"][1].update({"start_s": 20, "duration_s": 40})
        cases.append(("overlap", overlapping))
        zero_duration = self._broken()
        zero_duration["phases"][0].update({"end_s": 10, "duration_s": 0})
        cases.append(("end <= start", zero_duration))
        bad_duration = self._broken()
        bad_duration["phases"][0]["duration_s"] = 21
        cases.append(("duration mismatch", bad_duration))
        uncovered = self._broken()
        uncovered["trial_duration_s"] = 50
        cases.append(("trial shorter than phases", uncovered))
        for label, document in cases:
            with self.subTest(case=label):
                with self.assertRaises(WorkloadValidationError):
                    validate_workload(document)

    def test_rejects_flow_problems(self):
        cases = []
        duplicate_id = self._broken()
        duplicate_id["phases"][0]["flows"][1]["flow_id"] = "f1"
        cases.append(("duplicate flow_id", duplicate_id))
        duplicate_port = self._broken()
        duplicate_port["phases"][0]["flows"][1]["dst_port"] = 5001
        cases.append(("duplicate dst_port", duplicate_port))
        bad_port = self._broken()
        bad_port["phases"][0]["flows"][0]["dst_port"] = 65536
        cases.append(("dst_port out of range", bad_port))
        tiny_packet = self._broken()
        tiny_packet["phases"][0]["flows"][0]["packet_size_bytes"] = 7
        cases.append(("packet too small", tiny_packet))
        zero_rate = self._broken()
        zero_rate["phases"][0]["flows"][0]["offered_rate_bps"] = 0
        cases.append(("zero offered rate", zero_rate))
        float_rate = self._broken()
        float_rate["phases"][0]["flows"][0]["offered_rate_bps"] = 1_500_000.0
        cases.append(("float offered rate", float_rate))
        same_endpoints = self._broken()
        same_endpoints["phases"][0]["flows"][0]["dst"] = "h1"
        cases.append(("src == dst", same_endpoints))
        for label, document in cases:
            with self.subTest(case=label):
                with self.assertRaises(WorkloadValidationError):
                    validate_workload(document)

    def test_rejects_float_seed_from_json(self):
        text = json.dumps(generate_workload(42)).replace('"seed": 42', '"seed": 42.0')
        document = json.loads(text)
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)


class WorkloadFileIOTests(unittest.TestCase):
    """Deterministic serialisation and validated file IO."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_write_then_read_round_trip(self):
        document = generate_workload(7)
        path = self.root / "workload.json"
        write_workload(path, document)
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(json.loads(text), document)
        self.assertEqual(read_workload(path), document)

    def test_written_text_is_pretty_and_sorted(self):
        path = self.root / "workload.json"
        write_workload(path, generate_workload(1))
        text = path.read_text(encoding="utf-8")
        # Pretty-printed with two-space indent and sorted keys: "generator"
        # is the first top-level key in sorted order.
        self.assertIn('\n  "generator": {', text)
        self.assertIn('\n      "phase_id":', text)
        self.assertEqual(workload_json_text(generate_workload(1)), text)

    def test_json_text_is_stable_across_calls(self):
        self.assertEqual(
            workload_json_text(generate_workload(42)),
            workload_json_text(generate_workload(42)),
        )

    def test_write_rejects_invalid_document(self):
        path = self.root / "workload.json"
        document = generate_workload(0)
        document["schema"] = "mapleleaf.workload-v2"
        with self.assertRaises(WorkloadValidationError):
            write_workload(path, document)
        self.assertFalse(path.exists())

    def test_read_rejects_invalid_json(self):
        path = self.root / "workload.json"
        path.write_text("not json at all", encoding="utf-8")
        with self.assertRaises(WorkloadValidationError):
            read_workload(path)

    def test_read_rejects_wrong_schema(self):
        document = generate_workload(0)
        document["schema"] = "mapleleaf.workload-v2"
        path = self.root / "workload.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(WorkloadValidationError):
            read_workload(path)


class WorkloadSchemaTests(unittest.TestCase):
    """The JSON schema and the Python validator describe one representation."""

    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(WORKLOAD_SCHEMA_PATH.read_text(encoding="utf-8"))

    def test_schema_targets_draft_2020_12(self):
        self.assertEqual(
            self.schema["$schema"],
            "https://json-schema.org/draft/2020-12/schema",
        )
        self.assertEqual(self.schema["type"], "object")
        self.assertFalse(self.schema["additionalProperties"])

    def test_schema_required_equals_properties(self):
        self.assertEqual(set(self.schema["required"]), set(self.schema["properties"]))

    def test_generated_document_matches_schema_key_sets(self):
        document = generate_workload(3)
        self.assertEqual(set(document), set(self.schema["properties"]))

        generator_schema = self.schema["properties"]["generator"]
        self.assertEqual(
            set(document["generator"]), set(generator_schema["properties"])
        )
        self.assertEqual(
            set(generator_schema["required"]), set(generator_schema["properties"])
        )

        phase_schema = self.schema["properties"]["phases"]["items"]
        self.assertEqual(
            set(document["phases"][0]), set(phase_schema["properties"])
        )
        self.assertEqual(
            set(phase_schema["required"]), set(phase_schema["properties"])
        )

        flow_schema = phase_schema["properties"]["flows"]["items"]
        self.assertEqual(
            set(document["phases"][0]["flows"][0]), set(flow_schema["properties"])
        )
        self.assertEqual(set(flow_schema["required"]), set(flow_schema["properties"]))

    def test_schema_consts_match_module_constants(self):
        properties = self.schema["properties"]
        self.assertEqual(properties["schema"]["const"], workload.SCHEMA_NAME)
        self.assertEqual(properties["protocol"]["const"], workload.PROTOCOL)
        self.assertEqual(properties["time_unit"]["const"], workload.TIME_UNIT)
        self.assertEqual(properties["time_origin"]["const"], workload.TIME_ORIGIN)
        self.assertEqual(properties["rate_unit"]["const"], workload.RATE_UNIT)
        self.assertEqual(
            properties["packet_size_unit"]["const"], workload.PACKET_SIZE_UNIT
        )
        self.assertEqual(properties["seed"]["minimum"], workload.MIN_SEED)
        self.assertEqual(properties["seed"]["maximum"], workload.MAX_SEED)
        self.assertEqual(
            properties["reference_bottleneck_bps"]["minimum"],
            workload.MIN_BOTTLENECK_BPS,
        )
        self.assertEqual(
            properties["reference_bottleneck_bps"]["maximum"],
            workload.MAX_BOTTLENECK_BPS,
        )
        phase_schema = properties["phases"]["items"]["properties"]
        self.assertEqual(
            phase_schema["phase_id"]["enum"], list(workload.PHASE_IDS)
        )
        flow_schema = phase_schema["flows"]["items"]["properties"]
        self.assertEqual(flow_schema["dst_port"]["minimum"], workload.MIN_DST_PORT)
        self.assertEqual(flow_schema["dst_port"]["maximum"], workload.MAX_DST_PORT)
        self.assertEqual(
            flow_schema["packet_size_bytes"]["minimum"],
            workload.MIN_PACKET_SIZE_BYTES,
        )
        self.assertEqual(
            flow_schema["packet_size_bytes"]["maximum"],
            workload.MAX_PACKET_SIZE_BYTES,
        )

    def test_validator_rejects_documents_missing_each_schema_required_key(self):
        document = json.loads(json.dumps(generate_workload(5)))
        for key in self.schema["required"]:
            broken = copy.deepcopy(document)
            del broken[key]
            with self.subTest(key=key):
                with self.assertRaises(WorkloadValidationError):
                    validate_workload(broken)

    def test_validator_rejects_unknown_generator_key(self):
        document = generate_workload(9)
        document["generator"]["surprise"] = 1
        with self.assertRaises(WorkloadValidationError):
            validate_workload(document)


if __name__ == "__main__":
    unittest.main()