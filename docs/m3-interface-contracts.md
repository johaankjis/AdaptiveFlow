# M3 Interface Contracts — Reactive Congestion-Aware Routing

## Ownership map (no overlaps)

| Owner | Files |
| --- | --- |
| Worker 1 (Claude Code Opus) | `mapleleaf/reactive.py`, `tests/test_reactive.py` |
| Worker 2 (OpenCode GLM 5.3) | `schemas/decision-log-v1.schema.json`, `mapleleaf/decision_log.py` *(metrics/validation)*, `tests/test_decision_log.py`, comparison-report helpers in `mapleleaf/metrics.py` |
| Worker 3 (Antigravity Argon) | `visualization/` additions (`visualization/m3_figures.py` or extensions), figure tests in `tests/test_m3_figures.py` |
| Manager (Codex) | `docs/m3-interface-contracts.md`, controller/runner integration, `mapleleaf/emulation_contracts.py`, README/ROADMAP |

## Policy interface (Worker 1)

`mapleleaf/reactive.py`, standard library only, deterministic:

```python
@dataclass(frozen=True)
class LinkUtilizationSample:
    link_id: str          # canonical "a-b" with a < b (lexicographic)
    utilization_ratio: float
    monotonic_s: float

@dataclass(frozen=True)
class RoutingDecision:
    action: str             # "keep-route" | "switch-route"
    route: tuple[str, ...]  # node ids of the active route after the decision
    previous_route: tuple[str, ...]
    trigger_link_id: str | None
    trigger_utilization: float | None
    reason: str

class ReactiveRoutingPolicy:
    POLICY_ID = "reactive-congestion-v1"
    def __init__(self, topology, *, high_threshold=0.8, low_threshold=0.5,
                 min_dwell_s=2.0): ...
    def decide(self, samples: Sequence[LinkUtilizationSample],
               monotonic_s: float) -> RoutingDecision: ...
    @property
    def route_change_count(self) -> int: ...
```

- Two candidate routes for `diamond-v1`: via `s2` (bottleneck, default) and via `s3`. Hysteresis: switch away when active-route utilization > high; switch back only when alternate utilization < low and `min_dwell_s` elapsed since the last change. Decisions must be pure functions of (topology, samples, internal state) — no I/O, no randomness.
- Never predictive: uses only the latest observation, no smoothing/forecasting (reserved for M4).

## Decision log format (all workers consume this)

JSONL, one record per decision, validated by the `mapleleaf.decision-log-v1` JSON Schema:

```json
{
  "schema": "mapleleaf.decision-log-v1",
  "policy_id": "reactive-congestion-v1",
  "timestamp_s": 1780.123,
  "monotonic_s": 45.5,
  "action": "switch-route",
  "route": ["h1", "s1", "s3", "s4", "h2"],
  "previous_route": ["h1", "s1", "s2", "s4", "h2"],
  "trigger_link_id": "s2-s4",
  "trigger_utilization": 0.86,
  "high_threshold": 0.8,
  "low_threshold": 0.5,
  "decision_latency_s": 0.008,
  "reason": "utilization above high threshold"
}
```

`action` ∈ `keep-route | switch-route`; `decision_latency_s` = time between the observation timestamp and the decision.

## Metrics API (Worker 2)

`mapleleaf/decision_log.py`: `validate_decision_record`, `read_decision_log`, `summarize_decisions(records) -> DecisionSummary` with fields `decision_count`, `route_change_count`, `switch_actions`, `keep_actions`, `route_changes` (list of {timestamp_s, from, to, trigger_link_id, decision_latency_s}), `first_change_s`, `last_change_s`. `mapleleaf/metrics.py` gains `compare_policies(baseline_summary, reactive_summary, decision_records) -> dict` for conventional-vs-reactive comparison rows (goodput/loss/RTT both phases + route-change count + mean decision latency).

## Visualization API (Worker 3)

`figure_policy_comparison(baseline_vm, reactive_vm, ...)`, `figure_route_change_timeline(decision_records, ...)`, `figure_decision_flowchart()` — deterministic; footer annotations identical to M2C; exports pdf/svg/png via `generate_all_figures(..., policy='comparison' variants)`.

## Known limitations

- **Transient forwarding interruption during route swaps.** The reactive execution engine removes the previous route's rules before installing the new route's rules (the safe ordering: installing before removing would create conflicting exact-match rules on shared switches). During this brief window, matching traffic hits the table-miss drop. RTT probes spanning a switch event may show transient spikes; interpret probe latency around route changes accordingly.
- **Live validation gate.** All controller execution prerequisites (candidate-rule completeness, telemetry identifiers, strict-delete symmetry, datapath readiness) are verified at startup and in simulated tests, but the OpenFlow round-trip itself requires live Mininet validation on the Ubuntu host before any reactive result is reported as measured data.
- **Two trials only.** No statistical inference from N=2.
