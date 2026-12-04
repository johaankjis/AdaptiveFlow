# M6A.2 and Submission: Contract (deadline 2026-12-04, 23:59 ET)

The base is `m6a1-emulation-integration` at `244f4d15fdb0c93d0a96844c7214d63b42d24f6b`.
On Ubuntu it ran 1346 tests: 1308 passed and 38 optional tests were skipped.
Integration happens on `m6a2-submission`. The manager is Claude Code
`claude-opus-5-5`; Codex takes no part. Nothing is pushed, merged or
submitted without Johaan's approval.

## Fixed for everyone

- These files are byte-identical to the base:
  - `protocol/`, including `predictions.json`
    (sha256 `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8`)
    and `predictions-reserve-3021-3040.json`
    (sha256 `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2`);
  - `scenarios/` and the existing `schemas/`;
  - `adaptiveflow/{m4c,policies,predictor,study,live_engine,amendment_analysis}.py`;
  - `docs/m4c-*.md`;
  - `mapleleaf/` (all files);
  - `tests/fixtures/`.
- Historical artifacts (`/tmp/mdemo-study-artifacts`, `artifacts/`) are
  read-only.
- **Evidence labels are never mixed:**
  - *measured* is recorded Mininet data. The only measured values in the
    repository are the operator-reported recorded summaries in
    `adaptiveflow/validation.py` (`RECORDED_M4B`): runs m2b-run-001/002
    (conventional) and m3.2-run-006/007 (reactive). Their raw recordings are on
    the operator's Ubuntu host, not in the repository. **Correction
    (18:40 ET):** the folders of the same names under
    `/tmp/mdemo-study-artifacts` are synthetic fixtures (`offline-dry-run`,
    `m3.3-synthetic-fixture`) and are never reported as measured;
  - *simulated* is fluid and queue model output (M4B and M4C);
  - *synthetic* is a fixture.
- No measurement, reference or number is invented. Every figure in the paper
  traces to a file in the repository.
- The prospective study (pilot or formal) has not been run. Results that do
  not exist are labelled preliminary or absent; no statistical significance
  is claimed.

## Ownership

| Track | Owner | Files |
|---|---|---|
| A, operator validation | Manager with Johaan | `docs/m6a2-operator-log.md` |
| B, analysis | OpenCode `openrouter/z-ai/glm-5.3` | `adaptiveflow/measured_analysis.py` (new), `scripts/run_m6a2_analysis.py` (new), `tests/test_m6a2_analysis.py` (new), `analysis/` (new outputs) |
| C, paper | Antigravity `gemini-4-neon` | `paper/` (new) |
| D, codebase submission | Claude `claude-opus-5-5` | `README.md`, `docs/architecture.md`, `docs/reproducibility.md`, `docs/evidence-index.md`, `SUBMISSION.md`, `requirements*.txt`, `.gitignore`, `LICENSE` only if one already exists |

Worker deadline: commit by **21:00 ET**. The manager integrates and the
final review starts by 22:30 ET.
