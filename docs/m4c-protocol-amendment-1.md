# M4C Protocol Amendment 1 (Approved)

- **Amendment ID:** `mapleleaf-m4c-protocol-v1-amendment-1`
- **Amends:** `mapleleaf-m4c-protocol-v1` ([`docs/m4c-experimental-protocol.md`](m4c-experimental-protocol.md))
- **Status:** **APPROVED (Johaan, 2026-12-04)**
- **Basis:** Independent M5C methodology review ([`docs/m5c-protocol-decisions.md`](m5c-protocol-decisions.md)), M5B protocol clarifications ([`docs/m5b-protocol-clarifications.md`](m5b-protocol-clarifications.md)), and the frozen M4C protocol and prediction artifacts.

> **Governance and approval notice.** Under the preamble of
> [`docs/m4c-experimental-protocol.md`](m4c-experimental-protocol.md), any
> clarification or amendment to `mapleleaf-m4c-protocol-v1` must state its
> reason, be approved and committed **before** the affected trials (prior to
> the pilot and prior to inspecting any prospective outcomes), and be reported
> in the paper. This amendment was **approved by Johaan on 2026-12-04** prior
> to any prospective pilot or confirmatory trials (see Section 8).
>
> **Unchanged frozen references.** This amendment preserves byte-for-byte the
> frozen M4C protocol document (`docs/m4c-experimental-protocol.md`), the
> machine-readable protocol core (`adaptiveflow/m4c.py`), the frozen
> topologies (`scenarios/diamond-v1.json`,
> `protocol/m4c/diamond-balanced-v1.json`), the pre-registered model
> predictions (`protocol/m4c/predictions.json`), all registered primary and
> secondary hypotheses (`H1a`, `H1b`, `H2`, `H3a`, `H3b`, `S1`–`S5`), all
> registered effect-size thresholds ($\Delta_k$), all registered scoring
> tolerances (`S5`), and all historical M2B/M3.2 recordings.
>
> **Separation from live readiness.** Approval of this methodology amendment is
> separate from implementing the live AdaptiveFlow runner/controller paths,
> verifying all four arms on Ubuntu, and demonstrating durable clock, receiver,
> queue, and rule-application capture
> ([`docs/m5c-instrumentation-readiness.md`](m5c-instrumentation-readiness.md)).

---

## Reason for Amendment

The frozen M4C protocol (`mapleleaf-m4c-protocol-v1`) fixes the topologies,
workload generator, four arms, randomised complete block seeds, hypotheses,
effect-size thresholds, sample-size bounds, and pre-registered model
predictions, but leaves several operational and statistical tie-breaking rules
underspecified. Resolving these details before the pilot prevents post-hoc
analytical degrees of freedom once prospective outcomes exist:

1. reconciling pilot hard-stop configuration checks with the registered
   three-test Holm reordering fallback;
2. fixing the internal-pilot sample-size calculation (`ddof=1`, active family,
   frozen quantiles, one common $N \in [10, 20]$);
3. fixing exact left-tailed conditional signed-rank tests with tied midranks and
   dropped zeros, Holm step-down adjustment, Hodges–Lehmann Walsh-average point
   estimates, and exact two-sided 95% test-inversion confidence intervals;
4. defining full `(seed, topology)` block replacement ordering from the
   `3021`–`3040` reserve and the reserve-depletion stop rule;
5. tightening metric definitions, half-open phase windows, common `S5`
   prediction-scoring denominators, and reserve-seed prediction handling;
6. specifying fixed cooldown, host/environment controls, execution diagnostics,
   and a prose correction for workload offered rates across seeds `3001`–`3040`.

---

## 1. Pilot Hard-Stop Checks versus Registered Reordering Fallback

Frozen M4C Section 5 states that any pilot configuration check failure stops
the protocol, while Section 8.1 states that if the pilot shows `iperf3` does
not report `out_of_order`, `H3a` and `H3b` are dropped and Holm runs over three
tests. This amendment resolves that tension as follows:

### 1.1 Hard-stop checks (no fallback permitted)

Any failure of the following checks stops the protocol before continuing past
the pilot. The underlying defect must be fixed and re-verified before resuming:

1. **Topology and link verification:** both `diamond-v1`
   (`scenarios/diamond-v1.json`) and `diamond-balanced-v1`
   (`protocol/m4c/diamond-balanced-v1.json`) match the frozen JSON definitions
   and link capacities/delays.
2. **Queue configuration verification:** `tc -s qdisc` and `tc -s class` on
   every planned bottleneck/egress interface (including `s2-eth2`, and `s3-eth2`
   on `diamond-balanced-v1`) confirm the expected HTB rate (10 Mbit/s
   bottleneck; 100 Mbit/s alternate on `diamond-v1` and 10 Mbit/s alternate on
   `diamond-balanced-v1`) and `netem` child with `limit 1000`.
3. **Startup and teardown verification:** controller startup, forwarding-path
   verification, policy identity verification across runner, controller,
   summary, and manifest, and clean teardown pass for all four registered arms
   (`conventional`, `reactive`, `adaptiveflow-r1`,
   `adaptiveflow-r1-no-forecast`), including healthy zero-switch dynamic
   trials.
4. **Required telemetry verification:** directionally correct ingress, egress,
   and core counters with actual poll intervals and reset/gap detection;
   persisted shared run-start wall/monotonic clock anchor; complete receiver
   `iperf3` JSON for every planned phase and flow; timestamped ICMP probe
   replies with lost-reply coverage; timestamped qdisc backlog capture; and
   route-carrying rule-application evidence.

### 1.2 Reordering capability check and registered three-test Holm fallback

- **Controlled capability test:** Before interpreting trial reordering counts,
  validate receiver `out_of_order` and received-datagram semantics using a
  controlled receiver test with known intentionally reordered UDP traffic.
- **Capability failure versus trial capture failure:**
  - If receiver JSON is missing, truncated, aborted, or omits planned flows in
    a trial, that is a **trial capture failure** (hard stop / capture fix and
    block exclusion under Section 4). A trial capture failure **never**
    triggers the reordering fallback.
  - Only if all hard-stop checks and receiver capture checks pass, yet the
    controlled receiver test confirms that the pinned `iperf3` implementation
    cannot produce a verified per-stream `out_of_order` count and
    received-datagram denominator, is the **registered M4C Section 8.1
    fallback** triggered:
    - Drop `H3a` and `H3b` from the confirmatory family.
    - Run Holm step-down at FWER $\alpha = 0.05$ over the three remaining
      primary hypotheses $\{H1a, H1b, H2\}$.
    - Record the controlled capability-test artifact and decision before
      opening any prospective outcomes, and report the fallback in the paper.

---

## 2. Internal Pilot Sample-Size Rule (One Common $N \in [10, 20]$)

1. **Eligible pilot blocks:** Use the **first 3 eligible blocks per topology**
   (normally primary seeds `3001`–`3003`; if any pilot block fails capture
   exclusion criteria before outcome inspection, replace it under Section 4
   before computing $N$). Pilot blocks are retained in the final dataset
   (internal pilot, unchanged from M4C Section 5).
2. **Paired differences and SD convention:** For each hypothesis $k$ in the
   **active primary family** ($\mathcal{H}_{\text{active}} = \{H1a, H1b, H2,
   H3a, H3b\}$ normally, or $\{H1a, H1b, H2\}$ if the registered Section 1.2
   fallback is active), form the $n_p = 3$ paired differences on the eligible
   pilot blocks:
   $$d_{k,i} = x_{i,\text{adaptiveflow-r1}} - x_{i,\text{comparator}}, \quad i = 1, 2, 3.$$
   Compute the sample standard deviation using **`ddof=1`**:
   $$\hat{\sigma}_k = \sqrt{\frac{1}{n_p - 1} \sum_{i=1}^{n_p} \left(d_{k,i} - \bar{d}_k\right)^2}.$$
3. **Frozen planning constants and $\Delta_k$:** Retain the frozen M4C
   Section 7 planning quantiles **$z_{0.99} = 2.326$** and **$z_{0.80} = 0.842$**
   (sum $3.168$) unconditionally, even if the three-test fallback is active.
   Retain the registered smallest effects of interest $\Delta_k$:
   - `H1a`, `H1b` (route changes): $\Delta = 5$ route changes per trial;
   - `H2` (congested-phase loss): $\Delta = 5$ percentage points;
   - `H3a`, `H3b` (reordering, when active): $\Delta = 1$ percentage point.
4. **One common capped $N$:** Compute
   $$N_k = \left\lceil \left( \frac{(2.326 + 0.842)\,\hat{\sigma}_k}{\Delta_k} \right)^2 \right\rceil, \qquad N = \min\!\left(20,\; \max\!\left(10,\; \max_{k \in \mathcal{H}_{\text{active}}} N_k\right)\right).$$
   If $\hat{\sigma}_k = 0$, then $N_k = 0$ (and if all active hypotheses have
   $\hat{\sigma}_k = 0$, $N = 10$). The single resulting integer
   $N \in \{10, \dots, 20\}$ applies to **both** topologies.
5. **Commit once:** Record the pilot block IDs, $\hat{\sigma}_k$, $N_k$, active
   hypothesis family, and final $N$ before running blocks $4 \dots N$. Do not
   revise $N$ thereafter.

**Statistical caveat (reported as a limitation):** With only 3 pilot blocks
($\text{df} = 2$), $\hat{\sigma}_k$ is noisy, the formula uses a normal
approximation rather than an exact Wilcoxon power calculation, and the 3 pilot
blocks are reused in the final confirmatory analysis without blinding. This
rule provides a pre-specified, bounded sample-size selection procedure, **not**
a formal 80% power guarantee or exact Type I error invariance under
variance-dependent sample-size adaptation.

---

## 3. Confirmatory Signed-Rank Tests, Holm Adjustment, Hodges–Lehmann Estimate, and Exact Test-Inversion CI

All registered primary hypotheses (`H1a`, `H1b`, `H2`, `H3a`, `H3b`) and their
one-sided direction from M4C Section 8.1 are preserved unchanged:

| ID | Topology | Metric | Paired difference $d_i$ | One-sided alternative |
| --- | --- | --- | --- | --- |
| `H1a` | `diamond-v1` | Route changes | `adaptiveflow-r1` $-$ `reactive` | Left-tailed ($\theta < 0$, fewer changes) |
| `H1b` | `diamond-balanced-v1` | Route changes | `adaptiveflow-r1` $-$ `reactive` | Left-tailed ($\theta < 0$, fewer changes) |
| `H2` | `diamond-v1` | Congested-phase loss (%) | `adaptiveflow-r1` $-$ `conventional` | Left-tailed ($\theta < 0$, lower loss) |
| `H3a` | `diamond-v1` | Reordering (%) | `adaptiveflow-r1` $-$ `reactive` | Left-tailed ($\theta < 0$, less reordering; dropped only under fallback) |
| `H3b` | `diamond-balanced-v1` | Reordering (%) | `adaptiveflow-r1` $-$ `reactive` | Left-tailed ($\theta < 0$, less reordering; dropped only under fallback) |

### 3.1 Exact left-tailed conditional Wilcoxon signed-rank test

For each active hypothesis with $N$ eligible paired blocks and differences
$d_1, \dots, d_N$:

1. **Drop exact zero differences** ($d_i = 0$) for the primary test. Let
   $m = |\{i : d_i \neq 0\}|$ be the nonzero pair count and $z = N - m$ the
   number of dropped zeros.
2. **All-zero observed case ($m = 0$):** If all $N$ paired differences equal
   zero, no sign information exists; set the exact lower-tail p-value to
   $p_{\text{left}} = 1$ and the minimum attainable one-sided p-value to $1$.
3. **Midranks for tied magnitudes ($m \ge 1$):** Sort the $m$ nonzero
   magnitudes $|d_j|$ ascending and assign average ranks (midranks)
   $r_1, \dots, r_m$ to each tie group. (Equivalently, use exact integer
   doubled midranks $R_j = 2 r_j$ to eliminate floating-point rounding drift.)
4. **Statistic and exact conditional sign-permutation distribution:** Let
   $W^+ = \sum_{j : d_j > 0} r_j$. Conditional on the observed midranks
   $\{r_1, \dots, r_m\}$, all $2^m$ sign assignments $s \in \{0, 1\}^m$ have
   equal probability $2^{-m}$ under $H_0$. The exact lower-tail p-value is:
   $$p_{\text{left}} = \Pr_{H_0}\!\left(\sum_{j=1}^m s_j r_j \le W^+_{\text{obs}} \;\middle|\; r_1, \dots, r_m\right).$$
5. **Mandatory reporting and discrete attainability:** Report $N$, nonzero pair
   count $m$, dropped zero count $z$, tie count, $W^+$, exact $p_{\text{left}}$,
   minimum attainable one-sided p-value $p_{\min}(m) = 2^{-m}$ (for $m \ge 1$,
   or $1$ for $m = 0$), and the Holm-adjusted p-value. Note that even with
   arbitrary magnitude ties, $p_{\min}(m) = 2^{-m}$ because every nonzero
   midrank is strictly positive. At FWER $\alpha = 0.05$, reaching the strictest
   5-test Holm threshold ($0.01$) requires $m \ge 7$ ($2^{-6} = 0.015625 >
   0.01$; $2^{-7} = 0.0078125 \le 0.01$); reaching the strictest 3-test
   fallback threshold ($0.05/3 \approx 0.01667$) requires $m \ge 6$; and
   reaching the loosest threshold ($0.05$) requires $m \ge 5$.

### 3.2 Holm step-down procedure

Apply Holm's step-down procedure at FWER $\alpha = 0.05$ over the active
primary family of size $M \in \{5, 3\}$:

- Sort active hypotheses by exact raw $p_{\text{left}}$ ascending:
  $p_{(1)} \le p_{(2)} \le \dots \le p_{(M)}$.
- Compute monotonized Holm-adjusted p-values:
  $$\tilde{p}_{(j)} = \min\!\left(1,\; \max_{1 \le r \le j} (M - r + 1)\,p_{(r)}\right).$$
- Reject $H_{(j)}$ if and only if $\tilde{p}_{(j)} \le 0.05$ (equivalently,
  $p_{(r)} \le 0.05 / (M - r + 1)$ for every $r \le j$). Ties among raw
  p-values yield identical adjusted p-values and rejection decisions regardless
  of tie order.

### 3.3 Hodges–Lehmann estimate and exact two-sided 95% test-inversion CI

1. **Hodges–Lehmann point estimate:** Form all $N(N+1)/2$ paired Walsh averages
   $$W_{ij} = \frac{d_i + d_j}{2}, \qquad 1 \le i \le j \le N,$$
   **retaining zero differences** in $d_1, \dots, d_N$. Set $\hat{\theta}_{\text{HL}}$
   to the median of $\{W_{ij}\}$ (average of the two middle values when
   $N(N+1)/2$ is even). For all-zero observed differences, $\hat{\theta}_{\text{HL}} = 0$.
2. **Exact two-sided 95% test-inversion confidence interval ($\alpha = 0.05$):**
   For any shift $\theta \in \mathbb{R}$, form $u_i(\theta) = d_i - \theta$
   ($i = 1, \dots, N$) and evaluate the exact two-sided conditional signed-rank
   p-value (dropping $u_i(\theta) = 0$ and assigning midranks to tied nonzero
   $|u_i(\theta)|$):
   $$p_{\text{two-sided}}(\theta) = \min\!\left(1,\; 2 \min\big(p_{\text{left}}(\theta),\; p_{\text{right}}(\theta)\big)\right),$$
   with $p_{\text{two-sided}}(\theta) = 1$ whenever all $u_i(\theta) = 0$.
   The exact acceptance set at level $1 - \alpha = 0.95$ is:
   $$A_{0.05} = \{\theta \in \mathbb{R} : p_{\text{two-sided}}(\theta) > 0.05\}.$$
   Because the signs and magnitude-tie structure of $d_i - \theta$ can change
   only at the distinct sorted Walsh averages $w_{(1)} < \dots < w_{(K)}$,
   $p_{\text{two-sided}}(\theta)$ is piecewise constant on each singleton
   $\{w_{(k)}\}$ and each open interval $(-\infty, w_{(1)})$,
   $(w_{(k)}, w_{(k+1)})$, and $(w_{(K)}, +\infty)$.
   - Report the conservative convex hull $[\inf A_{0.05},\; \sup A_{0.05}]$
     (which guarantees coverage $\ge 0.95$ because $A_{0.05} \subseteq [\inf
     A_{0.05}, \sup A_{0.05}]$).
   - Because zero-dropping changes $m(\theta)$ at breakpoints $\theta = d_i$,
     $A_{0.05}$ can occasionally be non-contiguous on heavily tied data; flag
     any non-contiguous acceptance set explicitly when reporting its hull.
   - Report any **unbounded** interval explicitly. On both outer rays
     $(-\infty, \min d)$ and $(\max d, +\infty)$, all $N$ shifted values
     $d_i - \theta$ are nonzero with identical sign, so
     $p_{\text{two-sided}}(\theta) = \min(1, 2^{-(N-1)})$. Consequently, the
     two-sided 95% test-inversion interval is unbounded $(-\infty, +\infty)$
     for **any** dataset with $N \le 5$ ($2^{-(N-1)} \ge 0.0625 > 0.05$) and
     bounded within $[\min d, \max d]$ for $N \ge 6$ ($2^{-(N-1)} \le 0.03125
     \le 0.05$).
3. **All-zero inputs require actual inversion (no ad-hoc degenerate claim):**
   Do **not** assert without inversion that all-zero differences always give a
   degenerate interval `[0, 0]` (or always fail). Applying exact two-sided test
   inversion to $d = (0, \dots, 0)$ of length $N$:
   - At $\theta = 0$: $m(0) = 0$, so $p_{\text{two-sided}}(0) = 1 > 0.05$
     (accepted).
   - For every $\theta \neq 0$: all $N$ shifted values equal $-\theta \neq 0$
     with identical sign, so $p_{\text{two-sided}}(\theta) = \min(1,
     2^{-(N-1)})$.
   - Therefore, at $\alpha = 0.05$, all-zero differences yield an **unbounded**
     interval $(-\infty, +\infty)$ when $N \le 5$ (including the 3-block
     pilot), and yield $[0, 0]$ when $N \ge 6$ (including all confirmatory
     sizes $N \in [10, 20]$) strictly as a consequence of inverting the test.
4. **Relationship to Holm tests and secondary comparisons:** Primary
   confirmatory significance is governed by the one-sided Holm-adjusted
   p-values (Section 3.2), whereas the Hodges–Lehmann intervals are unadjusted
   two-sided 95% estimation intervals; report both side by side without
   conflating nominal levels or sidedness. The same Hodges–Lehmann estimate and
   exact two-sided 95% test-inversion CI apply to secondary estimation
   comparisons (`S1`–`S4`), with no claims of statistical significance.

---

## 4. Block Exclusions, Ordered Replacement Blocks (`3021`–`3040`), and Reserve Depletion

1. **Pre-outcome exclusion gating:** Apply M4C Section 6.1 capture/integrity
   exclusion rules (`execution_verified == false`, pre-end telemetry/control
   loop error, startup/teardown failure, incomplete run, or missing required
   capture artifact) strictly **before inspecting any outcome metric**. Log
   every exclusion with seed, topology, arm, commit SHA, and objective capture
   reason, and preserve all failed trial and block artifacts intact.
2. **Unit of replacement (topology-specific full four-arm block):** If any
   trial in a `(seed, topology)` block is excluded, exclude and replace the
   **entire four-arm `(seed, topology)` block**. **Keep** the eligible four-arm
   block for the **other topology** on that same seed; do not discard a valid
   block on the unaffected topology.
3. **Single ordered reserve pool (`3021`–`3040`):** Reserve seeds
   `3021, 3022, ..., 3040` form one shared, strictly ascending reserve pool.
   Each reserve seed is consumed at most once, for one excluded
   `(seed, topology)` block, using the frozen arm-order generator
   `adaptiveflow.m4c.arm_order(reserve_seed)`.
4. **Execution schedule and ordering:**
   - Primary seeds run in ascending order `3001, 3002, ..., 3000 + N`. For each
     primary seed, topology order follows frozen M4C Section 5: odd seeds run
     `diamond-v1` first then `diamond-balanced-v1`; even seeds run
     `diamond-balanced-v1` first then `diamond-v1`.
   - **Finish the current primary seed's topology pair** before running
     replacements queued during that primary seed.
   - Run queued replacements in **exclusion order (FIFO)**, assigning the next
     unused seed from `3021`–`3040` to each queued topology.
   - If a replacement block itself fails capture exclusion criteria, log and
     preserve its artifacts, append another replacement for that topology to
     the FIFO queue, and draw the next unused reserve seed.
   - During the pilot (`3001`–`3003`), resolve any exclusions using the same
     rule so that each topology has 3 eligible pilot blocks before computing
     $N$ (without renumbering primary seeds `3004` onward).
5. **Reserve depletion (hard stop):** If all 20 reserve seeds (`3021`–`3040`)
   are exhausted while another replacement is still required to reach $N$
   eligible blocks on either topology, **stop the protocol immediately**. Do
   not invent seeds above `3040`, do not reuse excluded or already-executed
   seeds, and do not report a partial sample as if target $N$ were achieved.
   Report all completed eligible blocks, all exclusions, and the depletion
   cause; any further execution requires a new numbered amendment.

---

## 5. Metric Definitions, Half-Open Phase Windows, and Common `S5` Scoring Denominator

### 5.1 Metric definitions

1. **Congested- and uncongested-phase loss (%):** Preserve the registered M4C
   definition in `summary.json`: the **arithmetic mean of per-flow receiver
   loss percentages** across all planned flows in the phase, requiring complete
   receiver reports for every planned flow (no silent omission). Any
   packet-weighted pooled loss ($\sum \text{lost} / \sum \text{sent} \times
   100$) may be reported only as a **separately labeled diagnostic** and never
   replaces the registered aggregate in primary testing or `S5` scoring.
2. **Probe RTT, half-open phase windows, and nearest-rank p95:** Assign ICMP
   probe replies to phases using the persisted shared run-start wall clock
   anchor (`start_anchor.wall_time_s`; never infer run start from probe
   timestamps) and **half-open phase intervals `[start_s, end_s)`** relative to
   run start:
   - Uncongested phase: `[10.0, 30.0)` s;
   - Congested phase: `[40.0, 60.0)` s.
   Compute `rtt_p95_ms` using the **nearest-rank** definition
   (`ceil(0.95 * count)`-th smallest reply, matching `mapleleaf.metrics` and
   `mapleleaf.measurement_evidence`). Record reply coverage and lost-probe
   counts explicitly; never impute missing replies.
3. **Route changes and route-carrying flow-mods:**
   - Route changes count accepted `switch-route` records in
     `raw/decision_log.jsonl` (0 for `conventional` and healthy zero-switch
     dynamic trials), corroborated by dataplane rule-application evidence.
   - Route-carrying flow-mods count route-carrying rule operations
     (`flow_mod_install`/`flow_mod_remove`, corresponding to
     `route-add`/`route-change`/`route-remove`) strictly **after run start and
     before run end** — i.e., elapsed monotonic time in `(0, trial_duration_s)`
     — **excluding** initial setup rules ($\le 0$), teardown rules
     ($\ge \text{trial\_duration\_s}$), `table-miss` rules, and other
     non-route-carrying rules.
4. **Packet reordering (%):** Validate receiver datagram and `out_of_order`
   semantics with known traffic before computing trial reordering. Compute
   congested-phase reordering as the aggregated ratio over all planned
   congested-phase flows:
   $$\text{reordering (\%)} = \frac{\sum_f \text{out\_of\_order}_f}{\sum_f \text{received}_f} \times 100,$$
   requiring explicit integer counts for every planned flow,
   $0 \le \text{out\_of\_order}_f \le \text{received}_f$, and positive total
   received denominator $\sum_f \text{received}_f > 0$. Unweighted averages of
   per-flow reordering percentages are rejected.

### 5.2 Secondary model prediction scoring (`S5`)

1. **Frozen tolerances preserved:** Retain M4C Section 9 scoring tolerances
   unchanged:
   - Congested-phase loss (%): correct if $|\text{pred} - \text{meas}| \le 3$
     percentage points.
   - Route changes: correct if $|\text{pred} - \text{meas}| \le 1$ when the
     prediction is `0` or `1`, otherwise
     $|\text{pred} - \text{meas}| \le 0.30 \times |\text{meas}|$.
   - Congested-phase p95 RTT (ms): correct if
     $|\text{pred} - \text{meas}| \le 0.25 \times \text{meas}$ (with
     $\text{meas} > 0$).
2. **RTT prediction baselines for both models:**
   - **Queue model:**
     $\text{predicted congested p95 RTT} = \text{measured uncongested mean RTT} + \text{predicted p95 queue delay}$.
   - **Fluid model:**
     $\text{predicted congested p95 RTT} = \text{measured uncongested mean RTT} + 0\text{ ms}$
     (zero modeled queue delay, consistent with `adaptiveflow/recorded_validation.py`).
3. **Common 24-cell denominator and matched seeds:** Score **both** the queue
   model and the fluid model on the **exact same eligible `(topology, arm,
   metric)` cells** and **matched executed seeds** across the 24-cell grid
   (2 topologies $\times$ 4 arms $\times$ 3 scored metrics: congested-phase
   loss, route changes, congested-phase p95 RTT). Report overall proportions on
   the common denominator alongside per-metric subtotals (8 cells per metric
   when complete) and explicitly identify any unscored cells (excluding any
   unscored cell identically from both models).
4. **Reordering excluded from `S5`:** Measured congested-phase `out_of_order`
   reordering and the queue model's whole-trial `reorder_exposed_pct` proxy are
   different physical quantities and must **not** enter any shared `S5` score.
5. **Reserve-seed predictions (`3021`–`3040`) — separately frozen companion selected (Johaan, 2026-12-04):**
   The frozen file `protocol/m4c/predictions.json` covers primary seeds
   `3001`–`3020` only and **must never be modified or regenerated**.
   - **Selected option (approved by Johaan on 2026-12-04 prior to pilot):**
     Use the **separate pre-pilot reserve-seed prediction companion file**
     `protocol/m4c/predictions-reserve-3021-3040.json`, generated
     deterministically via the unchanged
     `adaptiveflow.m4c.pre_registered_predictions(blocks=range(3021, 3041))`
     and committed **before** any live trial runs, so replacement blocks are
     scored on matched executed seeds. (See Section 8 for the recorded
     companion SHA-256 fingerprint.)
   - **Not selected (historical alternative):** Restrict `S5` scoring to
     executed eligible blocks whose seeds are covered by the existing frozen
     `protocol/m4c/predictions.json` (`3001`–`3020`), and report the count of
     matched versus reserve-only eligible blocks per topology.

---

## 6. Confounding Controls, Environment Records, Diagnostics, and Workload-Rate Prose Correction

1. **Frozen arm order and documented position imbalance:** Retain
   `adaptiveflow.m4c.arm_order(seed)` unchanged. Document explicitly that the
   frozen per-seed permutation shares arm order across topologies for the same
   seed and exhibits finite-sample position imbalance (across primary seeds
   `3001`–`3020`, counts for positions 1/2/3/4 are: `conventional` 4/7/5/4,
   `reactive` 8/1/6/5, `adaptiveflow-r1` 6/3/6/5, `adaptiveflow-r1-no-forecast`
   2/9/3/6; across `3001`–`3010`, `conventional` never appears in position 4
   and `adaptiveflow-r1` never appears in position 2). Address carry-over and
   drift via operational controls and diagnostics rather than altering the
   frozen order.
2. **Fixed inter-trial cooldown and clean teardown:** Enforce a **fixed
   inter-trial cooldown** (**30 s**, approved by Johaan on 2026-12-04) after
   verified Mininet/OVS/process/namespace teardown completes
   and before the next trial starts. Verify zero lingering `iperf3`, `ping`,
   controller, namespace, or stale OVS bridge/flow state between trials.
3. **Host-load and environment records:** Run all four arms of a
   `(seed, topology)` block consecutively in one session at one commit on an
   isolated, otherwise idle Ubuntu host. Persist pinned kernel, OS, Python,
   Mininet, OVS, OS-Ken, `iperf3`, and `iproute2`/`tc` versions, git commit
   SHA, CPU scaling/governor state, and host CPU/memory/load-average snapshots
   around every block.
4. **Execution and order/drift diagnostics:** Record and report per trial:
   - actual controller poll intervals and poll-loop drift relative to the
     nominal 0.5 s cadence;
   - controller logging overhead / CPU cost;
   - reverse-path asymmetry (return path of ICMP/control traffic versus forward
     data path);
   - ICMP probe reply coverage and lost-reply counts per phase;
   - diagnostic plots/checks of outcomes versus within-block arm position (1–4)
     and chronological trial order.
5. **Forecast-overshoot interpretation and first-switch phase:** Retain the
   registered `adaptiveflow-r1` forecaster unchanged, interpret it alongside
   the ablation arm `adaptiveflow-r1-no-forecast` (`S2`), and report the
   **first-switch phase** (`none`, `uncongested`, `congested`, or inter-phase)
   for every dynamic trial so the pre-registered `diamond-v1` uncongested-phase
   overshoot behavior remains fully visible.
6. **Workload-rate prose correction:** Frozen M4C Section 3 writes that
   *"congested-phase load is 13.2–14.7 Mbit/s for the protocol seeds."* Without
   changing `mapleleaf.workload.generate_workload(seed, bottleneck_bps=10_000_000)`
   or editing `docs/m4c-experimental-protocol.md`, this amendment records the
   exact generated congested-phase offered rates:
   - Pilot seeds `3001`–`3003`: **13.20–14.70 Mbit/s** (`13.90`, `13.20`,
     `14.70` Mbit/s — the range quoted in M4C Section 3 prose);
   - Primary seeds `3001`–`3020`: **12.75–14.90 Mbit/s**;
   - Reserve seeds `3021`–`3040`: **13.45–15.05 Mbit/s**;
   - Combined pool `3001`–`3040`: **12.75–15.05 Mbit/s**.

---

## 7. Pre-Pilot Offline Synthetic Verification

Before opening any pilot data, the statistical and scheduling rules proposed in
this draft are verified offline on synthetic inputs only via
[`adaptiveflow/amendment_analysis.py`](../adaptiveflow/amendment_analysis.py)
and
[`tests/test_m5d_amendment_analysis.py`](../tests/test_m5d_amendment_analysis.py):

- pilot hard-stop gating versus registered three-test reordering fallback;
- pilot sample-size calculation (`ddof=1`, frozen `2.326` and `0.842`, active
  family, floor 10 and ceiling 20 boundaries);
- exact left-tailed conditional Wilcoxon signed-rank p-values with ties,
  dropped zeros, and all-zero inputs (cross-checked against brute-force $2^m$
  sign enumeration);
- Holm step-down adjustment (5-test full family, 3-test fallback family,
  monotonized step-down stopping, tied p-values);
- Hodges–Lehmann Walsh-average estimates and exact two-sided 95% test-inversion
  confidence intervals (untied Bauer agreement, tied and non-contiguous
  acceptance sets, and all-zero inputs showing unbounded intervals for $N \le 5$
  versus $[0, 0]$ for $N \ge 6$ by inversion);
- full `(seed, topology)` block replacement scheduling from `3021`–`3040`,
  retention of the unaffected topology, FIFO exclusion ordering, chained
  replacements, and reserve-depletion hard stop;
- common-denominator `S5` prediction scoring with frozen tolerances and
  explicit unscored-cell reporting.

**Caveat:** Offline synthetic verification tests internal mathematical and
procedural consistency only. It does **not** activate this amendment, does
**not** produce live evidence, and does **not** establish Ubuntu emulation or
instrumentation readiness.

---

## 8. Approval Record

| Item | Decision | Approver | Date | Status |
| --- | --- | --- | --- | --- |
| Amendment 1 (`mapleleaf-m4c-protocol-v1-amendment-1`) | Adopt Sections 1–7 as pre-pilot binding clarification | Johaan | 2026-12-04 | **APPROVED** |
| Fixed inter-trial cooldown duration | 30 s after verified clean teardown | Johaan | 2026-12-04 | **APPROVED** |
| Separate pre-pilot reserve-seed prediction companion (`3021`–`3040`) | Selected separately frozen reserve-seed prediction companion (`protocol/m4c/predictions-reserve-3021-3040.json`) instead of restricting `S5` to `3001`–`3020` | Johaan | 2026-12-04 | **SELECTED / APPROVED** |

### Frozen Reserve-Seed Prediction Companion Fingerprint

- **Companion file:** `protocol/m4c/predictions-reserve-3021-3040.json`
- **Companion SHA-256:** `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2`
- **Reserve seed range:** `3021`–`3040`
- **Generator:** `adaptiveflow.m4c.pre_registered_predictions(blocks=range(3021, 3041))`
- **Unchanged original predictions file:** `protocol/m4c/predictions.json`
- **Original predictions SHA-256:** `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8`
