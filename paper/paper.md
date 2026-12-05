# AdaptiveFlow: Stability-Aware Routing, Queue-Model Reversal, and a Pre-Registered Evaluation Protocol for Software-Defined Networks

**Status:** Submission version, 2026-12-04. The prospective live Mininet trials have not been run. Every quantity carries a provenance label (measured, simulated, pre-registered prediction, or design constant); see the Evidence Policy in Section 4.

---

## Abstract

Software-defined networking (SDN) enables centralized congestion-aware routing, yet reactive policies that switch traffic solely on active-path utilization can oscillate persistently across parallel paths. We present **AdaptiveFlow**, a lightweight $O(|R|\cdot L)$ per-interval routing policy in the MapleLeaf SDN framework that bounds route switching via counterfactual utilization estimation, asymmetric hold timers, a gain margin, minimum dwell, and a rolling switch budget.

A central finding is methodological: **offline link-model fidelity reverses the loss ranking between AdaptiveFlow and reactive routing.** Under an initial queue-less fluid model assuming an unmeasured $0.1\text{ s}$ swap outage (M4B, 30 held-out seeds across 24 synthetic cases), AdaptiveFlow appeared to cut suite-mean packet loss by $7.35$ percentage points (pp) relative to reactive routing ($7.75\%$ vs. $15.10\%$). Validating that fluid model against operator-reported Mininet summaries exposed large errors ($34.33\%$ simulated vs. $31.70\%$ recorded conventional congested-phase loss; $16.51\%$ simulated vs. $0.0\%$ recorded reactive loss). A **queue-aware model with zero fitted parameters**—capturing Mininet's HTB shaper, netem's default $1{,}000$-packet FIFO queue, and $1{,}066$-byte Ethernet frames—reproduces conventional calibration loss to $+0.17\text{ pp}$ ($31.87\%$ vs. $31.70\%$) and reproduces $0.00\%$ reactive evaluation loss at zero swap outage ($16$ simulated vs. $15$ recorded changes).

Under this zero-outage queue model on fresh confirmation seeds (M4C, seeds 2000–2029), **reactive routing becomes lossless ($0.00\%$) on every topology**: rapid switching ($96.93$ changes per $120\text{ s}$) acts as unintended time-division multipath, letting each $1{,}000$-packet queue drain while traffic uses another path. AdaptiveFlow (`adaptiveflow-r1`), which avoids packet-level splitting, achieves $0.00\%$ loss and $0\text{ ms}$ p95 queueing delay on `dominant-alternate` topologies but incurs $7.91\%$–$9.11\%$ loss on non-dominant topologies where no single path suffices. AdaptiveFlow's robust simulated advantage is **route stability** ($\approx 70\times$ fewer changes: $1.34$ vs. $96.93$), **reordering suppression** ($\approx 20\times$ lower exposure: $0.43\%$ vs. $9.60\%$), and lower control-plane churn—*not* universal loss reduction. Across both models, damped-trend forecasting shows no benefit and exhibits a step-overshoot defect causing a spurious early switch during uncongested traffic.

**Live status:** AdaptiveFlow has **not** been evaluated in measured Mininet trials. Four-arm integration, live instrumentation, and the pre-registered protocol (`mapleleaf-m4c-protocol-v1` + Amendment 1) are verified offline only; no live statistical significance is claimed.

---

## 1. Literature Review

### 1.1 Background and Problem Context

SDN decouples programmable forwarding tables from a logically centralized controller via interfaces such as OpenFlow [1, 2]. Static shortest-path routing avoids forwarding-table churn but saturates bottleneck links even when idle equal-hop alternates exist. Reactive congestion-aware rules relieve bottlenecks rapidly, yet—as seen in classical load-sensitive routing [11] and MapleLeaf's Mininet trials—they oscillate when their return test inspects the *active* path rather than the *counterfactual* load of the default path.

We study the trade-off among packet loss, queueing delay, route stability, packet reordering, and control-plane overhead across three routing policies in MapleLeaf:

1. **Conventional static routing** (`conventional-shortest-path`): minimum-hop selection with lexical tie-breaking and zero mid-trial rule changes.
2. **Reactive routing** (`reactive-congestion-v1`): evacuates a congested path when utilization exceeds a high threshold and returns to default route $r_0$ once active-path utilization falls below a low threshold and a minimum dwell time has elapsed since the last route change.
3. **AdaptiveFlow** (`adaptiveflow-r1` and persistence ablation `adaptiveflow-r1-no-forecast`): $O(|R|\cdot L)$ counterfactual route evaluation with optional damped-trend forecasting, delivery-ratio loss evidence, asymmetric hold timers, gain margin, minimum dwell, and a rolling switch budget.

MapleLeaf's baseline topology `diamond-v1` (`scenarios/diamond-v1.json`) illustrates the core congestion problem. It connects hosts `h1` and `h2` across four OpenFlow 1.3 switches (`s1`–`s4`) via two equal-hop paths. Access links (`h1`–`s1`, `s4`–`h2`, $1\text{ ms}$ delay) and links `s1`–`s2`, `s1`–`s3`, `s3`–`s4` ($5\text{ ms}$ delay) have $100\text{ Mbit/s}$ capacity, while `s2`–`s4` is constrained to $10\text{ Mbit/s}$. Lexical tie-breaking assigns `conventional-shortest-path` to `("h1", "s1", "s2", "s4", "h2")`. When four UDP flows offer $14.7\text{ Mbit/s}$ in the congested phase (seed `42`), static routing saturates `s2`–`s4` (operator-reported $31.70\%$ congested-phase loss in the M2B project milestone).

### 1.2 Reactive Oscillation and Core Challenges

MapleLeaf's reactive baseline (`mapleleaf/reactive.py`) polls link utilization every $\Delta = 0.5\text{ s}$, evacuating above $\theta_{\text{high}} = 0.8$ and returning to $r_0$ when active utilization drops below $\theta_{\text{low}} = 0.5$ after $\tau_d = 2.0\text{ s}$. Because **the return condition inspects the active route rather than $r_0$'s counterfactual load**, moving $14.7\text{ Mbit/s}$ to the $100\text{ Mbit/s}$ alternate drops active utilization to $\approx 0.15 < 0.5$. After $2.0\text{ s}$, the controller returns to `s2`–`s4`, re-saturates it, and repeats. The operator-reported recorded summary for `m3.2-run-006/007` lists $15$ route changes; the recordings in the repository do not say how they are distributed over the trial.

Designing and credibly evaluating a stability-aware replacement exposes four core challenges:

1. **Dominant-alternate confounding:** On `diamond-v1`, the alternate offers $10\times$ the bottleneck capacity at equal hops and delay; any policy that switches once and never returns trivially eliminates loss. Credible evaluation requires `balanced`, `weaker-alternate`, and `moving-background` scenarios.
2. **Physical-layer sensitivity:** Queue-less fluid simulations (M4A/M4B) with an assumed $\tau_{\text{sw}} = 0.1\text{ s}$ swap outage heavily penalized reactive churn and hid HTB+netem buffering. Adding un-fitted queues flips the loss ranking and highlights unmeasured switch mechanics (true swap outage and abandoned-backlog fate).
3. **Forecasting vs. stability attribution:** Without an explicit persistence ablation (`adaptiveflow-r1-no-forecast`), stability gains can be misattributed to demand forecasting, obscuring step-overshoot artifacts.
4. **Measurement and numerical reproducibility:** Ethernet framing inflates wire rates above UDP payloads by $1{,}066/1{,}024 \approx 1.041$; logs require a persisted shared clock anchor; `iperf3` client and receiver JSON differ on reordering; and CPython 3.12+'s Neumaier summation [19] in `sum()` causes cross-version floating-point drift unless accumulation order is pinned.

### 1.3 SDN Architectures and Emulation Fidelity

OpenFlow separated programmable match-action forwarding from centralized software controllers [1], enabling the SDN architectures surveyed by Kreutz et al. [2]. Mininet [3] enabled low-cost prototyping with real Linux stacks and virtual Ethernet pairs, and Handigol et al. [4] showed container-based emulation faithfully reproduces network studies when link shaping and workloads match. Open vSwitch (OVS) [5] supplies OpenFlow 1.3 forwarding via kernel datapath flow caching. Building on Mininet + OVS + OS-Ken, our queue-aware simulations indicate a concrete emulation lesson: Mininet's default `TCLink` HTB+netem queue (`1,000` packets) can reverse comparative routing-policy loss rankings; this awaits live confirmation.

### 1.4 Dynamic Traffic Engineering and Consistent Updates

Centralized SDN traffic engineering spans datacenter flow scheduling such as Hedera [6] (rerouting elephant flows around ECMP collisions) and wide-area systems like Google's B4 [7] and Microsoft's SWAN [8], which solve multi-commodity linear programs to split traffic across weighted tunnels near full utilization. DevoFlow [9] reduced control-plane load by devolving microflows to switches. To prevent transient loops and blackholes during rule transitions, Reitblatt et al. [10] formalized consistent network updates and SWAN [8] used scratch capacity. MapleLeaf's controller performs simpler remove-then-install swaps without two-phase tagging, making transition outage $\tau_{\text{sw}}$ and abandoned-queue fate central to validation (Section 4.2). Unlike B4 and SWAN, AdaptiveFlow targets lightweight $O(|R|\cdot L)$ whole-aggregate single-path selection, exposing where single-path stability suffices versus where splitting is necessary.

### 1.5 Oscillation, Multipath Splitting, and Reordering

Load-sensitive single-path routing has faced oscillation since the ARPANET, where Khanna and Zinky [11] introduced damped utilization-aware metrics to suppress swings. Static hash-based ECMP (Hopps, RFC 2992 [12]) preserves per-flow order at the cost of coarse load balance and remapping churn. Bennett et al. [13] showed packet reordering occurs widely across parallel paths and degrades TCP via spurious fast retransmits. Later systems reconciled balancing with ordering via flowlet switching in FLARE [14], distributed congestion feedback in CONGA [15], and transport-layer Multipath TCP [16]. Our queue-aware results connect these threads: under $1{,}000$-packet buffers and open-loop UDP, reactive oscillation acts as unintended time-division multipath—eliminating drops while exposing traffic to reordering (a simulated reorder exposure of $9.60\%$ as the suite mean, and a pre-registered prediction of $21.90\%$ on `diamond-balanced-v1`).

### 1.6 Forecasting, Nonparametric Inference, and Reproducibility

AdaptiveFlow's optional predictor applies Holt's double exponential smoothing [17] with Gardner and McKenzie's trend damping [18] for $O(1)$ state and zero training. For small-sample prospective testing without distributional assumptions, our protocol uses exact Wilcoxon signed-rank tests [20], Holm step-down FWER control [22], and Hodges–Lehmann Walsh medians [21] with exact rank-inversion CIs [23]. Our prediction pipeline pins accumulation order to remove cross-version drift caused by CPython 3.12+'s Neumaier summation [19].

### 1.7 Research Gap and Contributions

Wide-area SDN traffic engineering systems rely on multi-commodity traffic splitting [7, 8] or flowlet/transport mechanisms [14, 15, 16], while simpler load-sensitive single-path routing is prone to oscillation [11]. Moreover, to our knowledge, offline SDN studies rarely validate queue-less link abstractions against Linux HTB+netem buffering in Mininet [3, 4], seldom ablate forecasting separately from hysteresis controls, and rarely pre-register prospective emulator evaluations with exact nonparametric inference. This paper addresses these gaps through four contributions:

1. **Stability-aware algorithm and guarantees (Sections 2 and 3.2):** We specify AdaptiveFlow (`adaptiveflow-r1`) with provable switching-rate bounds (G1), stationary-overload non-return (G2), and conservative uncertainty handling (G3), alongside an offline-verified OpenFlow 1.3 controller and capture architecture (M5A–M6A.1).
2. **Zero-fitted-parameter queue validation and ranking reversal (Sections 3.1 and 4.2–4.3):** We show that modeling Mininet's default $1{,}000$-packet netem FIFO and $1{,}066$-byte Ethernet framing—with zero fitted parameters—reconciles historical conventional and reactive summaries and reverses the simulated loss ranking on non-dominant topologies.
3. **Ablation, revision validation, and negative results (Section 4.4):** Across M4B (`1000`–`1029`) and M4C (`2000`–`2029`) seeds, we show that stability rules and counterfactual return drive nearly all gains, damped-trend forecasting adds no benefit and causes step-overshoot, post-hoc revision `r1` satisfies a pre-declared adoption rule, and we report every synthetic case where AdaptiveFlow loses more than baselines.
4. **Pre-registered prospective protocol (Sections 3.5 and 4.5–4.6):** We freeze a randomized complete-block Mininet protocol (`mapleleaf-m4c-protocol-v1` + Amendment 1) with exact nonparametric tests and cross-version byte-reproducible predictions; live trials remain explicitly pending.

---

## 2. Proposed Solution

### 2.1 System Model

Control operates in intervals $k = 0, 1, 2, \dots$ of nominal duration $\Delta = 0.5\text{ s}$. Let $R$ be the lexically ordered set of equal-hop candidate routes with default $r_0 \in R$, and let link $\ell \in E$ have known capacity $C_\ell$. During interval $k$, $a(k) \in R$ is the active route (decided from interval $k-1$ telemetry, introducing one-interval control delay), $d(k)$ is offered demand on the source access link, $g(k)$ is delivered rate on the destination access link, $x_\ell(k)$ is link transmit rate, and $b_\ell(k)$ is background load. AdaptiveFlow assumes A1–A7 (`docs/m4a-adaptiveflow-design.md`): exogenous demand (exact for open-loop UDP, false for TCP), uncongested dedicated access links, known constant $C_\ell$, slowly varying $b_\ell$, single-aggregate whole-route forwarding, and one-interval telemetry availability.

### 2.2 Forecasting, Delivery Ratio, and Counterfactual Estimation

#### Demand Forecaster (`adaptiveflow/predictor.py`)

On each observation $x = d(k)$ (initialized $l = x, t = 0, s = 0$), `HoltPredictor` updates level $l$, damped trend $t$, and residual scale $s$:

$$
e = x - (l + \phi t), \qquad l' = \alpha x + (1 - \alpha)(l + \phi t), \qquad t' = \beta (l' - l) + (1 - \beta)\phi t, \qquad s' = \gamma |e| + (1 - \gamma) s
$$

Over horizon $H = 4$ intervals ($2.0\text{ s}$), the point forecast and conservative upper bound are:

$$
\hat{d}(k + h) = \max\!\left(0,\; l + \sum_{j=1}^{h} \phi^j t\right), \qquad d^+(k + h) = \hat{d}(k + h) + z s
$$

The rule uses $\hat{d}_H = \max_{1 \le h \le H}\hat{d}(k+h)$ and $d^+_H = \max_{1 \le h \le H} d^+(k+h)$. The ablation `adaptiveflow-r1-no-forecast` uses `LastValuePredictor` ($\hat{d}_H = d^+_H = d(k)$).

#### Delivery Ratio, Revision `r1`, and Background Estimation

With egress rate $g(k)$ and $d(k) > 0$, raw and smoothed delivery ratios ($\alpha_b = 0.3$) update as:

$$
q_{\text{raw}}(k) = \min\!\left(1,\; \frac{\max(0, g(k))}{d(k)}\right), \qquad q(k) = \alpha_b q_{\text{raw}}(k) + (1 - \alpha_b) q(k - 1)
$$

Original M4A flagged loss whenever $q(k) < 1 - \varepsilon$ ($\varepsilon = 0.10$), which caused a **stale-loss-evidence defect** on development seeds `0`–`9`: after a burst subsided, depressed $q(k)$ still triggered moves onto weaker paths. Post-hoc revision **`r1`** (`fresh_loss_evidence=True`) requires both smoothed and current shortfall:

$$
\text{lossy}(k) \iff \big(q(k) < 1 - \varepsilon\big) \;\land\; \big(q_{\text{raw}}(k) < 1 - \varepsilon\big)
$$

Using managed share $m_\ell = \min(\text{share}, x_\ell)$ on active links ($\text{share} = d(k)q(k)$ if lossy, else $d(k)$) and $m_\ell = 0$ on inactive links, background traffic updates via $\hat{b}_\ell \leftarrow \alpha_b \max(0, x_\ell - m_\ell) + (1 - \alpha_b)\hat{b}_\ell$.

#### Counterfactual Utilization and Loss Override

Predicted bottleneck utilization for route $r \in R$ at demand $D$ is:

$$
\rho_r(D) = \max_{\ell \in r}\frac{\hat{b}_\ell + D}{C_\ell}
$$

Leave checks use $\rho_r = \rho_r(\hat{d}_H)$, while return safety uses the upper bound $\rho^+_{r_0} = \rho_{r_0}(d^+_H)$. If $\text{lossy}(k)$ holds with $d(k)q(k) > 0$, measured loss overrides active utilization: $\rho_a \leftarrow \max(\rho_a,\; d(k)/(d(k)q(k)))$ (or $+\infty$ if delivered rate is zero).

### 2.3 Decision Rule, Parameters, and Structural Guarantees

Each interval (`adaptiveflow/policies.py:AdaptiveFlowPolicy.decide`): (1) update predictor, $q(k)$, $\hat{b}_\ell$, $\rho_r$, loss override $\rho_a$, and $\rho^+_{r_0}$; (2) hold `over_since` while $\rho_a \ge \theta_{\text{high}}$ and `safe_since` while $a \neq r_0 \land \rho^+_{r_0} \le \theta_{\text{low}}$; (3) **leave** to $r^* = \arg\min_{r \neq a}(\rho_r, \mathbb{I}[r \neq r_0], r)$ if `over_since` $\ge T_{\text{leave}}$ and $\rho_a - \rho_{r^*} \ge \delta$; (4) else **return** to $r_0$ if `safe_since` $\ge T_{\text{ret}}$; (5) **gate** any switch by elapsed time $\ge \tau_d$ and $< N_{\max}$ switches in window $W$, resetting timers and $q = q_{\text{raw}} = 1.0$ on switch. Complexity is $O(|R|\cdot L)$ per interval with $O(|E|)$ state. Table 1 lists frozen parameters (`adaptiveflow/policies.py`, `adaptiveflow/predictor.py`).

**Table 1.** AdaptiveFlow frozen parameters. *Evidence label: design constants.*

|Symbol|Code Parameter|Default|Role|
|:---|:---|---:|:---|
|$\theta_{\text{high}}, \theta_{\text{low}}$|`high`, `low`|$0.8, 0.5$|Leave ceiling; counterfactual return threshold|
|$\delta$|`gain_margin`|$0.10$|Minimum predicted utilization gain to leave|
|$T_{\text{leave}}, T_{\text{ret}}$|`leave_hold_s`, `return_hold_s`|$0.5\text{ s}, 15.0\text{ s}$|Asymmetric leave vs. return hold timers|
|$\tau_d$|`min_dwell_s`|$2.0\text{ s}$|Minimum interval between switches|
|$N_{\max}, W$|`switch_budget`, `budget_window_s`|$4 / 30.0\text{ s}$|Sliding-window hard switch cap|
|$H, \varepsilon, \alpha_b$|`horizon`, `loss_tolerance`, `background_alpha`|$4\text{ ($2.0\text{ s}$)}, 0.10, 0.3$|Horizon; loss threshold; EWMA smoothing|
|$\alpha, \beta, \phi, \gamma, z$|`HoltPredictor` defaults|$0.5, 0.3, 0.9, 0.2, 1.0$|Damped-trend smoother and residual scale|

The asymmetry $T_{\text{leave}} = 0.5\text{ s} \ll T_{\text{ret}} = 15.0\text{ s}$ reflects asymmetric risk: leaving congestion is urgent, whereas returning to $r_0$ only restores a preference. Unit tests (`tests/test_adaptiveflow.py`) verify: **G1 (Bounded switching)** $N_{\text{sw}}(T) \le \min(\lfloor T/\tau_d \rfloor + 1,\; N_{\max}\lceil T/W \rceil)$; **G2 (No return under stationary overload)** if $D/\min_{\ell \in r_0} C_\ell > \theta_{\text{low}}$ with zero background and exact telemetry, AdaptiveFlow never returns to $r_0$; and **G3 (Conservative uncertainty)** raising $z$ only enlarges $d^+_H$, delaying returns without triggering leaves.

---

## 3. Implementation

AdaptiveFlow, both offline link models and the analysis code are implemented in Python (`adaptiveflow/`); the live path uses MapleLeaf's OS-Ken OpenFlow 1.3 controller (`mapleleaf/`) on Mininet with Open vSwitch, Linux `tc` HTB/netem link shaping, and `iperf3`/`ping` traffic and measurement (host and tool versions in Section 3.4).

### 3.1 Fluid versus Queue-Aware Link Models

Two offline models share the simulator (`adaptiveflow/simulator.py`):

1. **Fluid model (M4A/M4B, `adaptiveflow/network.py`):** Immediately drops excess above $\max(0, C_\ell - b_\ell)$ with zero buffering and an assumed swap outage $\tau_{\text{sw}}$ (default $0.1\text{ s}$).
2. **Queue-aware model (M4C, `adaptiveflow/queueing.py`):** Mininet's `TCLink(bw, delay, use_htb=True)` without `max_queue_size` installs an HTB shaper above a Linux `netem` qdisc with default `limit` = **$1{,}000$ packets**. HTB and port counters meter Ethernet frames: each $1{,}024$-byte `iperf3` UDP payload carries $8\text{ (UDP)} + 20\text{ (IPv4)} + 14\text{ (Ethernet)}$ header bytes = **$1{,}066$ bytes/frame** (frame factor $1{,}066/1{,}024 \approx 1.041$). `QueueingNetwork` puts one $1{,}000$-packet FIFO ($8{,}528{,}000\text{ bits}$) on each core link, serving backlog before fresh traffic with proportional mixing (assumptions Q1–Q5; **zero fitted parameters**). By default, abandoned-route backlog keeps draining; sensitivity flag `drop_stranded=True` tests the opposite extreme where rule removal discards stranded packets. New metrics are queueing delay (demand-weighted mean and unweighted p95) and `reorder_exposed_pct` (cumulative share of traffic still queued on the old route at switch instants).

### 3.2 Live Controller Integration and Instrumentation (Offline-Verified)

Project milestones M5A–M6A.1 integrated all four arms into MapleLeaf's OpenFlow 1.3 controller and runners (`mapleleaf/{controller,policy_loop,runner}.py`, `adaptiveflow/{live_binding,block_runner,session_runner}.py`). `mapleleaf/` never imports `adaptiveflow`, loading engines strictly via `MAPLELEAF_POLICY_ENGINE` (`adaptiveflow.live_binding:build_engine`) with fail-closed identity validation.

M6A.1 adds a shared capture layer (`mapleleaf/{capture_writer,measurement_collection}.py`) collecting: (i) persisted shared wall/monotonic `clock_anchor.json`; (ii) directional `rx_bytes`/`tx_bytes` on all $10$ switch ports with gap ($> 1.5\times$ nominal) and counter-reset blocking; (iii) per-poll drift (`raw/controller_polls.jsonl`, nominal $0.5\text{ s}$); (iv) `tc -s -j qdisc`/`class` JSON snapshots checking `iproute2 > 6.1.0`, HTB `rate`, and netem `limit == 1000`; (v) receiver `iperf3 -s -1 -J` JSON for loss and per-stream `out_of_order` (cross-checked against client JSON within $0.5\text{ pp}$); (vi) `ping -D` RTT filtering `(DUP!)`; and (vii) host environment and `/proc/<pid>/stat` CPU records. **All M6A.1 components are verified exclusively offline** ($1{,}346$ tests on Ubuntu at `244f4d1`: $1{,}308$ passed, $38$ optional Matplotlib tests skipped); live execution awaits M6A.2 validation.

### 3.3 Offline Evaluation Suite and Seed Discipline

The M4B/M4C suite (`adaptiveflow/suite.py`) crosses **four topologies** (bottleneck Mbit/s: `dominant-alternate` $(10, 100)$, `balanced` $(10, 10)$, `weaker-alternate` $(10, 6)$, `three-balanced` $(10, 10, 10)$) with **six $120\text{ s}$ workloads** at $\Delta = 0.5\text{ s}$ (`steady-overload` $14\text{ Mbit/s}$ from $t=10\text{ s}$; `onoff-bursty` $3 \leftrightarrow 13\text{ Mbit/s}$, mean $8\text{ s}$ sojourns; `sinusoid` $8 + 5\sin(2\pi t/60)\text{ Mbit/s}$; `moving-background` $7\text{ Mbit/s}$ managed + $5\text{ Mbit/s}$ hopping background every mean $20\text{ s}$; `near-threshold` mean $8.5\text{ Mbit/s}$, s.d. $0.7$; `light` $4\text{ Mbit/s}$), yielding **24 paired cases**. Seeds are strictly partitioned: **development (`0`–`9`)** for debugging, **M4B held-out (`1000`–`1029`, 30 seeds)** for frozen evaluation, and **M4C confirmation (`2000`–`2029`, 30 seeds)** for fluid-vs-queue comparison and `R1_RULE`. Results report $95\%$ percentile bootstrap intervals over seeds (simulation-seed variability only) alongside **hindsight best static** and **clairvoyant** bounds. `R1_RULE` (`adaptiveflow/m4c.py`) adopts `r1` only if, at zero outage in both models: (a) upper $95\%$ loss-difference bound $\le +0.10\text{ pp}$, (b) upper $95\%$ route-change bound $\le 0$, and (c) no topology has a lower $95\%$ loss bound $> +0.25\text{ pp}$.

### 3.4 Historical Baseline Setup and Validation Split

Historical live runs executed on an isolated Ubuntu 24.04.5 LTS host (`amd64`, kernel `7.0.0-44-generic`, Mininet `2.3.0-1.1`, OVS `3.3.9`, `iperf3` `3.16`, `os-ken==5.0.0`) on `diamond-v1` using `diamond-baseline-udp-v1` at seed `42` (`mapleleaf/workload.py`): four UDP flows (`f1`–`f4`, ports `5001`–`5004`, $1{,}024$-byte payloads), uncongested $[10, 30)\text{ s}$ ($5.2\text{ Mbit/s}$) and congested $[40, 60)\text{ s}$ ($14.7\text{ Mbit/s}$) in a $60\text{ s}$ trial. M4C splits runs (`adaptiveflow/validation.py`) into **calibration** (`m2b-run-001/002`, conventional, zero switches) and **evaluation** (`m3.2-run-006/007`, reactive). Validation is **not blind** (reported summaries were known and $0\%$ reactive loss motivated zero outage), but zero parameters were fitted.

### 3.5 Pre-Registered Prospective Protocol (`mapleleaf-m4c-protocol-v1` + Amendment 1)

Protocol `mapleleaf-m4c-protocol-v1` (`docs/m4c-experimental-protocol.md`) and pre-pilot **Amendment 1** (`docs/m4c-protocol-amendment-1.md`, approved 2026-12-04) freeze the prospective study (Figure 1):

- **Design:** `diamond-v1` $(10, 100)$ and `diamond-balanced-v1` $(10, 10)$ crossed with four arms (`conventional`, `reactive`, `adaptiveflow-r1`, `adaptiveflow-r1-no-forecast`) under unchanged `generate_workload(seed, bottleneck_bps=10_000_000)` ($60\text{ s}$ trials). Amendment 1 §6.6 records exact generated congested payload rates: $13.20$–$14.70\text{ Mbit/s}$ (pilot `3001`–`3003`), $12.75$–$14.90\text{ Mbit/s}$ (primary `3001`–`3020`), and $13.45$–$15.05\text{ Mbit/s}$ (reserve `3021`–`3040`; combined $12.75$–$15.05\text{ Mbit/s}$).
- **Blocking and Cooldown:** Each block runs all four arms consecutively in one session on one `(seed, topology)` using deterministic `arm_order(seed)`, alternating topology by seed parity, with a **$30\text{ s}$ inter-trial cooldown** after verified teardown and a single FIFO reserve pool (`3021`–`3040`) for pre-outcome capture exclusions. Amendment 1 §6.1 documents finite-sample arm-position imbalance across `3001`–`3020` (positions 1/2/3/4: `conventional` 4/7/5/4, `reactive` 8/1/6/5, `adaptiveflow-r1` 6/3/6/5, `adaptiveflow-r1-no-forecast` 2/9/3/6) and requires position/order-drift checks.
- **Internal Pilot and Sizing:** The first $n_p = 3$ eligible blocks per topology (`3001`–`3003`) form a retained pilot verifying topologies, `tc` HTB/netem `limit 1000`, four-arm startup/teardown (including healthy zero-switch dynamic runs), and capture integrity. A separate reordered-UDP check verifies `iperf3` per-stream `out_of_order` reporting; only a confirmed tool limitation triggers the fallback dropping `H3a`/`H3b`. Final sample size $N \in [10, 20]$ (common across topologies) is locked once from pilot paired-difference standard deviations $\hat{\sigma}_k$ (`ddof=1`), quantiles $z_{0.99} = 2.326$ and $z_{0.80} = 0.842$, and smallest effects $\Delta_k \in \{5\text{ changes},\; 5\text{ pp loss},\; 1\text{ pp reordering}\}$:

$$
N = \min\!\left(20,\; \max\!\left(10,\; \max_{k \in \mathcal{H}_{\text{active}}} \left\lceil \left(\frac{(2.326 + 0.842)\,\hat{\sigma}_k}{\Delta_k}\right)^2 \right\rceil\right)\right)
$$

- **Confirmatory & Secondary Analysis:** Five one-sided (left-tailed) primary hypotheses test fewer changes for `adaptiveflow-r1` vs. `reactive` (`H1a`, `H1b`), lower congested loss vs. `conventional` on `diamond-v1` (`H2`), and less reordering vs. `reactive` (`H3a`, `H3b`, dropped only under fallback), via exact conditional Wilcoxon signed-rank tests [20] with Holm step-down control [22] at FWER $\alpha = 0.05$ ($m \ge 7$ nonzero pairs needed for the 5-test $0.01$ step since $2^{-7} = 0.0078125$; $m \ge 6$ for the 3-test $0.05/3$ step). Effect sizes report Hodges–Lehmann Walsh medians [21] and exact $95\%$ rank-inversion CIs [23]. Secondary estimation-only analyses (`S1`–`S5`) cover loss vs. reactive (`S1`), forecast ablation (`S2`), p95 RTT (`S3`), reactive vs. conventional (`S4`), and 24-cell matched-seed model scoring (`S5`: $\pm 3\text{ pp}$ loss, $\pm 30\%$ or $\pm 1$ changes, $\pm 25\%$ p95 RTT).
- **Frozen Predictions:** Primary (`protocol/m4c/predictions.json`, SHA-256 `34437123a804d3ebd7e03e11fa956e49edc3c9726280e04f3463d5c37fef86f8`) and reserve (`protocol/m4c/predictions-reserve-3021-3040.json`, SHA-256 `e0428ae14d3c53ae24a8dad22ae14326e138efbc975c3ea5aa657a7a9c2aa7c2`) predictions use explicit left-to-right summation (`mapleleaf/numeric.py`) to eliminate CPython 3.12+ Neumaier [19] drift (initially $23$ differences on Python 3.14.4), achieving byte-identical reproduction of all $2{,}880$ files across $480$ mock runs on Python 3.11.2 and 3.14.10 (`docs/m5f-numerical-reproducibility.md`).

![**Figure 1.** Design of the frozen live protocol (schematic). Each block uses one workload seed and runs all four arms in an order randomised from the block seed. The first three blocks are a variance pilot that fixes the final number of blocks (10 to 20) by a pre-declared formula; they are not used to fit anything. Model predictions are registered before the first trial and compared with the measurements afterwards.](../analysis/simulated/figures/m4c-protocol-design.png)

---

## 4. Evaluation & Results

**Evidence Policy:** To prevent conflating simulation output, software fixtures, and live measurements, every quantity in this paper carries an explicit provenance label—*measured (operator-reported recorded summary)* from prior Ubuntu Mininet runs (`m2b-run-001/002`, `m3.2-run-006/007`), *simulated* from our offline fluid or queue-aware models, *pre-registered prediction (simulated)*, or *protocol/design constant*—mapped to an exact repository source in `paper/claims-ledger.md`. Synthetic dry-run fixtures are strictly excluded from empirical results. All figures are regenerated by `scripts/run_m4c.py` and committed in `analysis/simulated/figures/` (PNG, PDF, and SVG); except for the recorded baselines (`RECORDED_M4B`) in Figure 2 and the schematic in Figure 1, every value plotted is simulated, and no figure shows a measured AdaptiveFlow trial.

### 4.1 Measured Historical Baselines and Data-Provenance Audit

Only conventional (`m2b-run-001/002`) and reactive (`m3.2-run-006/007`) policies have live Mininet trials on the operator's Ubuntu host. Because raw per-run live files remain on that host, the sole measured Mininet values in the repository are the **operator-reported recorded summaries** in `adaptiveflow/validation.py:RECORDED_M4B` and `docs/m4c-model-refinement.md` §1 (Table 2).

> **Provenance audit (excluded synthetic fixtures):** Development-host fixture directories named `m2b-run-001`, `m2b-run-002`, `m3.2-run-006` and `m3.2-run-007` contain only `execution_mode: "offline-dry-run"` / `experiment_id: "m3.3-synthetic-fixture"` plumbing fixtures, and the accompanying `m4b-study-001` extract is simulated with unverified provenance. Per `docs/m6a2-submission-contract.md`, they are completely excluded from all empirical results.

**Table 2.** Historical Mininet baselines on `diamond-v1` (seed `42`, $60\text{ s}$, $14.7\text{ Mbit/s}$ congested payload). *Evidence label: **measured (operator-reported recorded summary)** (`RECORDED_M4B`) vs. M4B fluid trace replay (**simulated**, `docs/m4c-model-refinement.md` §1).*

|Policy|Runs|Role|Rec. Cong. Loss (%) *(measured)*|Rec. Changes *(measured)*|M4B Fluid Replay Loss (%) *(sim.)*|M4B Replay Changes *(sim.)*|
|:---|:---|:---|---:|---:|---:|---:|
|Conventional|`m2b-run-001/002`|Calibration|$31.70$|$0$|$34.33$|$0$|
|Reactive|`m3.2-run-006/007`|Evaluation|$0.0$ *(reported $0\%$)*|$15$|$16.51$|$13$|

**Mandatory caveats (`RECORDED_M4B`):** (1) Loss is congested-phase UDP loss; (2) whether each summary is a single trial or the mean of two runs was not stated; (3) per-run uncongested loss, goodput, and RTT reside only on Ubuntu; (4) there are only two recorded runs per policy, which rules out statistical inference; and (5) `m3.2-run-006/007` manifests await read-only audit on Ubuntu (`docs/m5c-instrumentation-readiness.md`). Still, live static routing suffers $31.70\%$ congested loss, live reactive routing reports $0\%$ congested-phase loss with $15$ recorded route changes, and M4B's fluid model over-predicted both ($+2.63\text{ pp}$ conventional; $+16.51\text{ pp}$ reactive).

### 4.2 Queue-Aware Model Validation and Swap-Outage Inference

Table 3 and Figure 2 compare the fluid and zero-fitted-parameter queue models against `RECORDED_M4B` on planned seed-`42` demand in frame bits (`adaptiveflow/validation.py`, `docs/m4c-model-refinement.md` §3).

**Table 3.** Calibration/evaluation comparison on `diamond-v1` (seed `42`, frame factor $1.041$, zero fitted parameters). *Evidence label: **simulated** vs. **measured (operator-reported recorded summary)**.*

|Split|Policy|Model|$\tau_{\text{sw}}$ (s)|Backlog Fate|Sim. Loss (%)|Rec. Loss (%)|Error (pp)|Sim. / Rec. Chg|
|:---|:---|:---|---:|:---|---:|---:|---:|---:|
|Calibration|Conventional|Fluid|any|N/A|$34.65$|$31.70$|$+2.95$|$0 / 0$|
|Calibration|Conventional|**Queue**|any|N/A|**$31.87$**|$31.70$|**$+0.17$**|$0 / 0$|
|Evaluation|Reactive|Fluid|$0.1$|N/A|$16.72$|$0.0$|$+16.72$|$13 / 15$|
|Evaluation|Reactive|Fluid|$0.0$|N/A|$6.93$|$0.0$|$+6.93$|$16 / 15$|
|Evaluation|Reactive|Queue|$0.1$|Drain|$7.50$|$0.0$|$+7.50$|$16 / 15$|
|Evaluation|Reactive|**Queue**|**$0.0$**|**Drain**|**$0.00$**|$0.0$|**$0.00$**|$16 / 15$|
|Sensitivity|Reactive|Queue|$0.0$|Discard (`drop_stranded`)|$6.93$|$0.0$|$+6.93$|$16 / 15$|
|Sensitivity|Reactive|Queue|$0.1$|Discard (`drop_stranded`)|$10.93$|$0.0$|$+10.93$|$16 / 15$|

![**Figure 2.** Congested-phase loss and route changes of the recorded baseline trials (black) and of two offline models with two swap-outage assumptions (hatched). Left: conventional routing, the calibration set (no parameter was fitted to it). Right: reactive routing, the evaluation set. Recorded values are those reported from the M4B run; simulated values replay the planned workload (seed 42) converted to frame bits. The queue model uses the emulator's default 1000-packet netem buffer; the fluid model has no buffer. The comparison is not blind: the recorded values were known when the queue model was written.](../analysis/simulated/figures/m4c-model-validation.png)

Three findings emerge from this calibration/evaluation check:

**Un-fitted buffering resolves calibration error.** Adding netem's $1{,}000$-packet FIFO shrinks conventional planned-demand error from $+2.95\text{ pp}$ to $+0.17\text{ pp}$ ($31.87\%$ vs. $31.70\%$): the queue buffers $1{,}000$ packets ($\approx 8.2\text{ Mbit}$ payload) during congestion and drains them afterward ($\approx 2.8\text{ pp}$ of the $2.95\text{ pp}$ gap).

**Reactive agreement requires near-zero outage and backlog drainage.** At $\tau_{\text{sw}} = 0\text{ s}$, the fluid model still loses $6.93\%$, and the queue model at $\tau_{\text{sw}} = 0.1\text{ s}$ loses $7.50\%$. Reaching $0.00\%$ requires $\tau_{\text{sw}} \approx 0\text{ s}$ *and* draining old-route backlog (the draining mechanism is shown in Figure 3); discarding stranded backlog (`drop_stranded=True`) lifts loss to $6.93\%$ ($0\text{ s}$) and $10.93\%$ ($0.1\text{ s}$). Route changes agree within $\pm 30\%$ ($16$ vs. $15$).

![**Figure 3.** Queue-model time series for the planned workload on diamond-v1 (simulated, no swap outage). Top: offered and delivered rate. Bottom: backlog of the bottleneck buffer in packets; shaded intervals are on the default route. Conventional routing fills the 1000-packet buffer and then drops; reactive routing returns to the default route for single intervals, fills part of the buffer, and lets it drain while traffic is on the alternate route, so nothing is dropped.](../analysis/simulated/figures/m4c-queue-mechanism.png)

**Conditional swap-outage bound (`outage_bound`).** Sweeping `OUTAGE_GRID_S` ($\{0, 10^{-4}, 3\times 10^{-4}, 10^{-3}, 3\times 10^{-3}, 0.01, 0.03, 0.1, 0.3\}\text{ s}$) under queue draining (Figure 4), the largest consistent outage is $0\text{ s}$ (inconsistent at $0.1\text{ ms}$) if `"0 %"` has two-decimal precision ($< 0.005\%$), or $3\text{ ms}$ (inconsistent at $10\text{ ms}$) if integer-rounded ($< 0.5\%$)—ruling out M4B's $0.1\text{ s}$ assumption under this replay. An independent RTT check (predicting up to $\approx 853\text{ ms}$ full-buffer queueing delay for conventional vs. far lower for reactive) awaits trace-driven replay on Ubuntu (`docs/m4c-recorded-validation.md`).

![**Figure 4.** Reactive congested-phase loss predicted for the planned workload as a function of the assumed route-swap outage (simulated). The recorded reactive loss was reported as 0 %; the shaded bands mark predictions consistent with that value if it was rounded to two decimals or to an integer. This bound is an inference from the evaluation trials and was not used to set any parameter compared against those trials.](../analysis/simulated/figures/m4c-outage-bound.png)

### 4.3 Simulated Four-Arm Comparison and the Queue-Model Reversal

Tables 4 and 5 and Figure 5 compare all four arms across the 24 synthetic cases on M4B held-out (`1000`–`1029`) and M4C confirmation (`2000`–`2029`) seeds (`docs/m4b-model-validation.md` §4, `docs/m4c-model-refinement.md` §4).

**Table 4.** Suite-wide four-arm comparison across 24 cases ($120\text{ s}$, 30 seeds; mean $[95\%\text{ bootstrap CI}]$). *Evidence label: **simulated** on synthetic demand.*

|Study & Model|Policy / Bound|Loss (%)|Route Changes|Flaps / Flow-Mods|p95 Delay (ms)|Reorder-Exp. (%)|
|:---|:---|---:|---:|---:|---:|---:|
|**M4B Fluid** ($\tau_{\text{sw}}=0.1\text{ s}$, 1000–1029)|Conventional|$11.48\;[11.17, 11.83]$|$0$|$0 / 0$|—|—|
||Reactive|$15.10\;[14.94, 15.26]$|$58.48\;[57.62, 59.41]$|$56.82 / 702$|—|—|
||AdaptiveFlow (orig.)|$7.75\;[7.67, 7.83]$|$1.87\;[1.77, 1.98]$|$0.43 / 22$|—|—|
||AF, no forecast|$7.80\;[7.72, 7.88]$|$2.13\;[2.02, 2.24]$|$0.53 / 26$|—|—|
||*Hindsight / Clairvoyant*|$8.11 / 7.25$|$0 /$ —|—|—|—|
|**M4C Fluid** ($\tau_{\text{sw}}=0.1\text{ s}$, 2000–2029)|Conventional|$11.61\;[11.27, 11.96]$|$0$|—|—|—|
||Reactive|$15.21\;[14.99, 15.45]$|$59.42\;[58.14, 60.75]$|—|—|—|
||AdaptiveFlow (orig.)|$7.74\;[7.62, 7.87]$|$1.71\;[1.63, 1.79]$|—|—|—|
||AdaptiveFlow `r1`|$7.64\;[7.51, 7.77]$|$0.84\;[0.76, 0.93]$|—|—|—|
|**M4C Queue** ($\tau_{\text{sw}}=0\text{ s}$, 2000–2029)|Conventional|$9.00\;[8.74, 9.27]$|$0$|—|$561\;[556, 566]$|$0.00$|
||**Reactive**|**$0.00\;[0.00, 0.00]$**|$96.93\;[94.98, 98.98]$|—|**$159\;[158, 160]$**|$9.60\;[9.47, 9.74]$|
||AdaptiveFlow (orig.)|$6.21\;[6.06, 6.37]$|$1.67\;[1.61, 1.72]$|—|$362\;[359, 365]$|$0.57\;[0.55, 0.60]$|
||**AdaptiveFlow `r1`**|$6.23\;[6.08, 6.39]$|**$1.34\;[1.29, 1.40]$**|—|$361\;[358, 364]$|**$0.43\;[0.41, 0.45]$**|

**Table 5.** Per-topology simulated breakdown: M4B fluid ($\tau_{\text{sw}}=0.1\text{ s}$, loss % / changes) vs. M4C zero-outage queue (loss % / p95 delay ms). *Evidence label: **simulated** on synthetic demand.*

|Topology (Mbit/s)|M4B Conv.|M4B Reactive|M4B AF orig.|M4B Hind. / Clairv. (%)|M4C Queue: Reactive|M4C Queue: AF `r1`|
|:---|---:|---:|---:|---:|---:|---:|
|`dominant-alternate` (10, 100)|$11.60 / 0$|$7.74 / 47.5$|$0.32 / 1.1$|$0.00 / 0.00$|$0.00\%$|**$0.00\% / 0\text{ ms}$**|
|`balanced` (10, 10)|$11.60 / 0$|$14.19 / 57.8$|$9.78 / 2.2$|$10.96 / 9.28$|**$0.00\%$**|$7.91\% / 449\text{ ms}$|
|`weaker-alternate` (10, 6)|$11.60 / 0$|$24.39 / 71.2$|$11.35 / 2.4$|$11.57 / 10.44$|**$0.00\%$**|$9.11\% / 567\text{ ms}$|
|`three-balanced` (10, 10, 10)|$11.10 / 0$|$14.07 / 57.3$|$9.55 / 1.7$|$9.93 / 9.28$|**$0.00\%$**|$7.90\% / 428\text{ ms}$|

![**Figure 5.** The comparison between policies depends on the link model (simulated, M4C confirmation seeds 2000-2029, synthetic suite). Rows: fluid model with the M4B assumptions (0.1 s outage) and queue model without outage. Columns: loss, 95th percentile queueing delay (queue model only) and route changes, per topology. Bars are means over seeds; whiskers are 95 % bootstrap intervals over seeds.](../analysis/simulated/figures/m4c-model-dependence.png)

Four conclusions follow:

1. **M4B's loss advantage over reactive routing was model-dependent:** At $\tau_{\text{sw}} = 0.1\text{ s}$, AdaptiveFlow beat reactive by $7.35\text{ pp}$ (difference $-7.35\text{ pp}$ $[-7.45, -7.25]$), largely because each of reactive's $58.48$ changes incurred the assumed $0.1\text{ s}$ outage. In M4B's 10-seed outage sweep (`docs/m4b-model-validation.md` §6.2) the gap narrows to $\approx 2.5\text{ pp}$ at $0\text{ s}$ ($7.67\%$ vs. $10.19\%$), where reactive also beats conventional ($10.19\%$ vs. $11.42\%$), and reactive loss climbs to $13.68\%$ ($0.05\text{ s}$), $15.09\%$ ($0.1\text{ s}$), $21.92\%$ ($0.25\text{ s}$), and $33.24\%$ ($0.5\text{ s}$). In the zero-outage queue model the ranking against reactive reverses (Figure 5; item 2). The original AdaptiveFlow's advantage over conventional ($-3.73\text{ pp}$ $[-4.04, -3.47]$ in M4B) persists in the queue model ($6.21\%$ vs. $9.00\%$; `adaptiveflow-r1` $6.23\%$) but is concentrated on `dominant-alternate`.
2. **Unintended time-division multipath makes reactive lossless at $\tau_{\text{sw}} = 0\text{ s}$:** In the zero-outage queue model, reactive visits the congested link briefly, partially fills its $1{,}000$-packet FIFO, and switches away while that queue drains—achieving **$0.00\%$ loss on all four topologies** and $159\text{ ms}$ suite-mean p95 delay. AdaptiveFlow refuses to split and therefore drops excess load on non-dominant topologies ($7.91\%$–$9.11\%$). At $0.1\text{ s}$ outage in the queue model, reactive loss jumps back to $8.95\%$.
3. **Robust AdaptiveFlow advantages:** In the M4C queue model, `adaptiveflow-r1` cuts route changes $\approx 70\times$ ($1.34$ vs. $96.93$) and reordering exposure $\approx 20\times$ ($0.43\%$ vs. $9.60\%$), and achieves $0.00\%$ loss and $0\text{ ms}$ delay on `dominant-alternate`. In the M4B fluid model, original AdaptiveFlow cut route changes $\approx 31\times$ and flow-mods ($22$ vs. $702$). Original AdaptiveFlow is nearly invariant across $\tau_{\text{sw}} \in [0, 0.25]\text{ s}$ ($7.67\%$–$7.99\%$ loss, $1.9$ changes in M4B), though telemetry noise raises churn from $1.9$ ($0\%$ s.d.) to $6.6$ ($10\%$) and $12.6$ ($20\%$).
4. **Tight single-path headroom:** M4B's clairvoyant bound ($7.25\%$) is only $0.86\text{ pp}$ below hindsight static ($8.11\%$), and AdaptiveFlow stays within $0.3\text{ pp}$ of conventional in $16$ of $24$ cases.

### 4.4 Ablation, Post-Hoc Revision `r1`, Forecasting Defect, and Negative Cases

Table 6 summarizes the M4B $2\times 2$ factorial ablation (`docs/m4b-model-validation.md` §5) and M4C forecasting effect (`docs/m4c-model-refinement.md` §6).

**Table 6.** Top: M4B $2\times 2$ factorial (fluid, $\tau_{\text{sw}}=0.1\text{ s}$, seeds 1000–1029). Bottom: M4C forecasting effect (on minus off, $\tau_{\text{sw}}=0\text{ s}$, seeds 2000–2029). *Evidence label: **simulated** on synthetic demand.*

|M4B Factorial Metric|F on, S on|F off, S on|F on, S off|F off, S off|Forecast Main|Stability Main|Interaction|
|:---|---:|---:|---:|---:|---:|---:|---:|
|Loss (%)|$7.75$|$7.80$|$12.50$|$12.40$|$+0.03\;[+0.01, +0.04]$|**$-4.68\;[-4.76, -4.60]$**|$-0.15\;[-0.17, -0.12]$|
|Route changes|$1.87$|$2.13$|$59.89$|$58.76$|$+0.44\;[+0.33, +0.55]$|**$-57.33\;[-58.19, -56.49]$**|$-1.39\;[-1.61, -1.17]$|
|Flaps|$0.43$|$0.53$|$58.22$|$57.06$|$+0.53\;[+0.42, +0.65]$|**$-57.16\;[-58.01, -56.31]$**|$-1.26\;[-1.48, -1.04]$|

|M4C Forecasting (On $-$ Off, $\tau_{\text{sw}}=0\text{ s}$)|Model|$\Delta$ Loss (pp)|$\Delta$ Route Changes|
|:---|:---|---:|---:|
|AdaptiveFlow (orig.)|Fluid / Queue|$-0.03\;[-0.05, -0.01]$ / $+0.09\;[+0.06, +0.11]$|$-0.27\;[-0.33, -0.21]$ / $-0.32\;[-0.38, -0.25]$|
|AdaptiveFlow `r1`|Fluid / Queue|$-0.01\;[-0.03, -0.00]$ / **$+0.03\;[+0.01, +0.04]$**|$-0.14\;[-0.18, -0.10]$ / **$+0.27\;[+0.20, +0.33]$**|

**Stability drives the effect.** Disabling stability rules reverts AdaptiveFlow to reactive oscillation ($58.76$–$59.89$ changes; main effect $-4.68\text{ pp}$ loss, $-57.33$ changes). Single-component removals show **counterfactual return** ($+0.51\text{ pp}$, $+1.99$ changes) and **gain margin** ($+0.49\text{ pp}$, $+4.21$ changes) matter most, followed by return hold ($+0.10\text{ pp}$, $+0.71$ changes). Removing dwell and budget alone had near-zero effect ($-0.03\text{ pp}$, $+0.05$ changes) due to redundancy, though both remain required for G1. Removing loss evidence saved $1.23$ changes at $+0.07\text{ pp}$ loss.

**Adoption of `r1` (`docs/m4c-model-refinement.md` §5).** On fresh M4C seeds (`2000`–`2029`) at zero outage, `r1` minus original passed every `R1_RULE` threshold (Figure 6) in fluid ($-0.07\text{ pp}$ $[-0.08, -0.06]$, $-0.86$ $[-0.91, -0.80]$ changes; worst topology `three-balanced`, lower bound $0.00$) and queue ($+0.02\text{ pp}$ $[+0.02, +0.03]$, $-0.32$ $[-0.35, -0.29]$ changes; worst `weaker-alternate`, lower bound $+0.06$, point $+0.09$), with the caveat that `r1` loses $+0.02\text{ pp}$ more in the queue model and its authors set the rule margins.

![**Figure 6.** Paired difference between the r1 revision and the original AdaptiveFlow per topology (simulated, confirmation seeds 2000-2029, no swap outage), in the fluid and the queue model. Markers are means over seeds; bars are 95 % bootstrap intervals over seeds. Dotted lines are the thresholds of the adoption rule fixed before the study was run.](../analysis/simulated/figures/m4c-r1-vs-original.png)

**Forecasting shows no benefit and a step-overshoot defect.** Under M4C's queue model, forecasting increases loss for original ($+0.09\text{ pp}$) and `r1` ($+0.03\text{ pp}$) and increases `r1` changes ($+0.27$). With frame-scaled demand, the uncongested-phase step from $0$ to $5.41\text{ Mbit/s}$ causes `HoltPredictor` to overshoot to $8.3\text{ Mbit/s}$, crossing $\theta_{\text{high}} = 0.8$ and leaving a $54\%$-utilized default link prematurely (Figure 7; `docs/m4c-model-refinement.md` §6; hidden at $5.2\text{ Mbit/s}$ payload rate in M4A). The frozen protocol retains it to test directly via `adaptiveflow-r1-no-forecast` (`S2`).

![**Figure 7.** Forecasting defect (simulated). At the start of the uncongested phase the offered load steps from 0 to 5.41 Mbit/s (5.2 Mbit/s of payload in frame bits) on the 10 Mbit/s bottleneck. The damped-trend forecast overshoots to 8.3 Mbit/s, the predicted utilization crosses the 0.8 leave threshold, and AdaptiveFlow leaves the default route although it is 54 % utilized. With 5.2 Mbit/s the overshoot stays just below the threshold, which is why the M4A test did not catch it.](../analysis/simulated/figures/m4c-forecast-overshoot.png)

**Negative cases (M4B, `docs/m4b-model-validation.md` §7).** Original AdaptiveFlow lost more than conventional on `weaker-alternate / onoff-bursty` ($+2.30\text{ pp}$ $[2.02, 2.61]$, stale loss evidence), `balanced / onoff-bursty` ($+0.26\text{ pp}$ $[0.24, 0.28]$), `three-balanced / onoff-bursty` ($+0.26\text{ pp}$ $[0.23, 0.29]$), and `dominant-alternate / near-threshold` ($+0.03\text{ pp}$ $[0.01, 0.04]$); and more than reactive on `balanced / moving-background` ($+1.33\text{ pp}$ $[1.07, 1.63]$) and `three-balanced / moving-background` ($+0.64\text{ pp}$ $[0.50, 0.80]$). In M4A's `constrained-alternate` scenario ($9\text{ Mbit/s}$ on $10\text{ Mbit/s}$), conventional loses $0.00\%$ while AdaptiveFlow switches at $0.9$ utilization and loses $1.16\%$.

### 4.5 Pre-Registered Model Predictions for the Prospective Study

Table 7 summarizes frozen primary predictions (`protocol/m4c/predictions.json`, `docs/m4c-experimental-protocol.md` §9).

**Table 7.** Pre-registered predictions for `mapleleaf-m4c-protocol-v1` (mean over primary seeds `3001`–`3020`, $\tau_{\text{sw}}=0\text{ s}$, frame bits). *Evidence label: **pre-registered prediction (simulated)**; not live measurements.*

|Topology|Arm|Queue Loss (%)|Fluid Loss (%)|Queue / Fluid Chg|Queue p95 (ms)|Queue Reorder (%)|
|:---|:---|---:|---:|---:|---:|---:|
|`diamond-v1`|`conventional`|$28.13$|$31.07$|$0.0 / 0.0$|$853$ *(852.80)*|$0.00$|
|`diamond-v1`|`reactive`|$0.00$|$6.21$|$16.0 / 16.0$|$227$ *(227.02)*|$4.38$|
|`diamond-v1`|`adaptiveflow-r1`|$0.00$|$0.00$|$1.0 / 1.0$|$0$|$0.00$|
|`diamond-v1`|`adaptiveflow-r1-no-forecast`|$0.00$|$1.55$|$1.0 / 1.0$|$0$|$1.09$|
|`diamond-balanced-v1`|`conventional`|$28.13$|$31.07$|$0.0 / 0.0$|$853$ *(852.80)*|$0.00$|
|`diamond-balanced-v1`|`reactive`|$0.00$|$31.07$|$40.0 / 40.0$|$227$ *(227.02)*|$21.90$|
|`diamond-balanced-v1`|`adaptiveflow-r1`|$28.13$|$31.07$|$0.0 / 0.0$|$853$ *(852.80)*|$0.00$|
|`diamond-balanced-v1`|`adaptiveflow-r1-no-forecast`|$28.13$|$31.07$|$0.0 / 0.0$|$853$ *(852.80)*|$0.00$|

Table 7 sets two falsifiable live tests: on `diamond-v1`, `adaptiveflow-r1` predicts $0.00\%$ reorder exposure versus $1.09\%$ for `adaptiveflow-r1-no-forecast` specifically because forecast overshoot moves `adaptiveflow-r1` during the uncongested phase (testable via `first_switch_phase`); and on `diamond-balanced-v1`, the queue model predicts $0.00\%$ reactive loss ($40.0$ changes, $21.90\%$ reordering) versus $31.07\%$ under the fluid model, while both AdaptiveFlow arms make $0.0$ changes ($28.13\%$ loss, $0.00\%$ reordering).

### 4.6 Prospective Registered Study — Results Pending

**Status (2026-12-04):** Neither M6A.2 non-pilot operator validation (seeds outside `3001`–`3040`), the internal pilot (`3001`–`3003`), nor the confirmatory prospective study ($N \in [10, 20]$ blocks per topology) was executed before submission. Consequently:

- **AdaptiveFlow has zero measured Mininet trials**; all AdaptiveFlow figures herein are simulations or pre-registered predictions.
- **No confirmatory hypothesis (`H1a`–`H3b`) has been tested on measured data**, and no live statistical significance is claimed.
- **Implementation status:** All four arms, live capture, cooldown/purpose gating, and exact nonparametric analysis code are complete and verified offline at M6A.1 (`244f4d1`: $1{,}346$ tests on Ubuntu, $1{,}308$ passed, $38$ optional skipped; `docs/m6a2-submission-contract.md`).

No additional measured results were obtained before submission.

### 4.7 Threats to Validity and Limitations

#### Empirical and Emulator Limitations

1. **No live AdaptiveFlow trials:** Live Ubuntu behavior of `tc -j -s class` JSON fields, `iperf3 -s -1 -J` flush and `out_of_order` reporting, cross-process clock agreement ($\le 0.1\text{ s}$), controller CPU/poll drift, and OVS teardown remain unverified (`docs/m6a1-operator-runbook.md`).
2. **Non-blind validation and unmeasured switch mechanics:** The $1{,}000$-packet netem limit is inferred from Mininet defaults, zero outage was motivated by operator-reported $0\%$ reactive loss of unknown precision, and abandoned-queue packet fate (`drain` vs. `drop_stranded`) during OVS swaps is unmeasured.
3. **Host-local historical raw data:** Only `RECORDED_M4B` summaries exist in the repository; raw traces, RTTs, and manifests for `m2b-run-001/002` and `m3.2-run-006/007` reside on the Ubuntu host.

#### Algorithmic and Protocol Limitations

4. **Single-path whole-aggregate scope:** Without traffic splitting, AdaptiveFlow cannot match multipath throughput when demand exceeds every single path.
5. **Open-loop UDP only:** Open-loop UDP does not capture how closed-loop TCP would respond to the reorder exposure reactive routing creates (a simulated suite mean of $9.60\%$, and a prediction of $21.90\%$ on `diamond-balanced-v1`) [13].
6. **Model approximations and proxy mismatch:** `QueueingNetwork` omits $5\text{ ms}$ propagation delay, $15\text{ kB}$ HTB burst, and per-packet scheduling; queue-filling transients can depress $q_{\text{raw}}(k)$ before drops occur; and whole-trial `reorder_exposed_pct` is not directly comparable to congested-phase `iperf3` `out_of_order` (hence excluded from `S5`).
7. **Protocol caveats (Amendment 1 §2, §6):** Normal-approximation sizing from a 3-block pilot ($\text{df}=2$) is a bounded rule rather than an exact $80\%$ Wilcoxon power guarantee; `arm_order(seed)` has finite-sample position imbalance; M6A.1 reverse-path checks compare access-link volumes rather than per-candidate return routes; and `adaptiveflow/amendment_analysis.py` tags outputs `synthetic-offline` pending measured-analysis integration.

---

## 5. Conclusions

We designed **AdaptiveFlow**, a lightweight $O(|R|\cdot L)$ stability-aware SDN routing policy built on counterfactual utilization estimation and bounded-rate switching controls, and subjected it to offline validation and pre-registered experimental preparation.

First, **link-model fidelity reverses routing-policy loss rankings.** Modeling Mininet's un-fitted $1{,}000$-packet netem FIFO and $1{,}066$-byte framing cuts conventional calibration error from $+2.95\text{ pp}$ to $+0.17\text{ pp}$ ($31.87\%$ vs. $31.70\%$) and reconciles $0\%$ reactive evaluation loss at zero swap outage. Under this queue model, reactive oscillation behaves as unintended time-division multipath that is lossless across all topologies for buffered UDP, overturning earlier fluid-model conclusions.

Second, **AdaptiveFlow's robust simulated advantage is stability, reordering suppression, and control-plane economy—not general loss reduction or forecasting.** On M4C confirmation seeds (zero-outage queue model), `adaptiveflow-r1` cuts route changes $\approx 70\times$ ($1.34$ vs. $96.93$) and reordering exposure $\approx 20\times$ ($0.43\%$ vs. $9.60\%$) while achieving $0.00\%$ loss and $0\text{ ms}$ delay on `dominant-alternate`. Damped-trend forecasting adds no benefit and introduces a step-overshoot defect.

Third, **provenance discipline and pre-registration must precede live claims.** AdaptiveFlow has not yet been evaluated in measured Mininet trials; with all four arms, instrumentation, and byte-reproducible predictions verified offline, executing the frozen prospective Mininet study will provide the decisive measured test of AdaptiveFlow and the data-plane dynamics exposed by our queue model.

### 5.1 Future Work

1. **M6A.2 operator validation:** Run all nine acceptance criteria in `docs/m6a1-operator-runbook.md` §5 on non-pilot seeds (`9001`, `9002`), including `tc -j` queue verification, the controlled reordered-UDP `iperf3` test, and the read-only manifest audit of runs `006`/`007`.
2. **Prospective registered study:** After authorization, run pilot `3001`–`3003`, lock $N \in [10, 20]$ once, complete confirmatory blocks on both topologies, score `S5`, and test `H1a`–`H3b`.
3. **Swap micro-benchmarks and TCP/multipath extensions:** Measure per-packet OVS swap outage and stranded-backlog fate, compare against consistent updates [10], and extend to TCP and flowlet-aware [14] or weighted multipath splitting.

---

## References

[1] N. McKeown, T. Anderson, H. Balakrishnan, G. Parulkar, L. Peterson, J. Rexford, S. Shenker, and J. Turner, "OpenFlow: Enabling Innovation in Campus Networks," *ACM SIGCOMM Comput. Commun. Rev.*, vol. 38, no. 2, pp. 69–74, Apr. 2008. DOI: `10.1145/1355734.1355746`.

[2] D. Kreutz, F. M. V. Ramos, P. E. Veríssimo, C. E. Rothenberg, S. Azodolmolky, and S. Uhlig, "Software-Defined Networking: A Comprehensive Survey," *Proc. IEEE*, vol. 103, no. 1, pp. 14–76, Jan. 2015. DOI: `10.1109/JPROC.2014.2371999`.

[3] B. Lantz, B. Heller, and N. McKeown, "A Network in a Laptop: Rapid Prototyping for Software-Defined Networks," in *Proc. 9th ACM SIGCOMM Workshop Hot Topics Netw. (HotNets-IX)*, Oct. 2010, Art. 19, pp. 1–6. DOI: `10.1145/1868447.1868466`.

[4] N. Handigol, B. Heller, V. Jeyakumar, B. Lantz, and N. McKeown, "Reproducible Network Experiments Using Container-Based Emulation," in *Proc. 8th ACM CoNEXT*, Dec. 2012, pp. 253–264. DOI: `10.1145/2413176.2413206`.

[5] B. Pfaff, J. Pettit, T. Koponen, E. Jackson, A. Zhou, J. Rajahalme, J. Gross, A. Wang, J. Stringer, P. Shelar, K. Amidon, and M. Casado, "The Design and Implementation of Open vSwitch," in *Proc. 12th USENIX NSDI*, May 2015, pp. 117–130.

[6] M. Al-Fares, S. Radhakrishnan, B. Raghavan, N. Huang, and A. Vahdat, "Hedera: Dynamic Flow Scheduling for Data Center Networks," in *Proc. 7th USENIX NSDI*, Apr. 2010.

[7] S. Jain, A. Kumar, S. Mandal, J. Ong, L. Poutievski, A. Singh, S. Venkata, J. Wanderer, J. Zhou, M. Zhu, J. Zolla, U. Hölzle, S. Stuart, and A. Vahdat, "B4: Experience with a Globally-Deployed Software Defined WAN," in *Proc. ACM SIGCOMM*, Aug. 2013, pp. 3–14. DOI: `10.1145/2486001.2486019`.

[8] C.-Y. Hong, S. Kandula, R. Mahajan, M. Zhang, V. Gill, M. Nanduri, and R. Wattenhofer, "Achieving High Utilization with Software-Driven WAN," in *Proc. ACM SIGCOMM*, Aug. 2013, pp. 15–26. DOI: `10.1145/2486001.2486012`.

[9] A. R. Curtis, J. C. Mogul, J. Tourrilhes, P. Yalagandula, P. Sharma, and S. Banerjee, "DevoFlow: Scaling Flow Management for High-Performance Networks," in *Proc. ACM SIGCOMM*, Aug. 2011, pp. 254–265. DOI: `10.1145/2018436.2018466`.

[10] M. Reitblatt, N. Foster, J. Rexford, C. Schlesinger, and D. Walker, "Abstractions for Network Update," in *Proc. ACM SIGCOMM*, Aug. 2012, pp. 323–334. DOI: `10.1145/2342356.2342427`.

[11] A. Khanna and J. Zinky, "The Revised ARPANET Routing Metric," in *Proc. ACM SIGCOMM*, Aug./Sep. 1989, pp. 45–56. DOI: `10.1145/75247.75252`.

[12] C. E. Hopps, "Analysis of an Equal-Cost Multi-Path Algorithm," IETF RFC 2992, Nov. 2000. DOI: `10.17487/RFC2992`.

[13] J. C. R. Bennett, C. Partridge, and N. Shectman, "Packet Reordering is Not Pathological Network Behavior," *IEEE/ACM Trans. Netw.*, vol. 7, no. 6, pp. 789–798, Dec. 1999. DOI: `10.1109/90.811445`.

[14] S. Kandula, D. Katabi, S. Sinha, and A. Berger, "Dynamic Load Balancing Without Packet Reordering," *ACM SIGCOMM Comput. Commun. Rev.*, vol. 37, no. 2, pp. 51–62, Apr. 2007. DOI: `10.1145/1232919.1232925`.

[15] M. Alizadeh, T. Edsall, S. Dharmapurikar, R. Vaidyanathan, K. Chu, A. Fingerhut, V. T. Lam, F. Matus, R. Pan, N. Yadav, and G. Varghese, "CONGA: Distributed Congestion-Aware Load Balancing for Datacenters," in *Proc. ACM SIGCOMM*, Aug. 2014, pp. 503–514. DOI: `10.1145/2619239.2626316`.

[16] C. Raiciu, S. Barre, C. Pluntke, A. Greenhalgh, D. Wischik, and M. Handley, "Improving Datacenter Performance and Robustness with Multipath TCP," in *Proc. ACM SIGCOMM*, Aug. 2011, pp. 266–277. DOI: `10.1145/2018436.2018467`.

[17] C. C. Holt, "Forecasting seasonals and trends by exponentially weighted moving averages," *Int. J. Forecast.*, vol. 20, no. 1, pp. 5–10, 2004 (reprint of ONR Res. Memo. 52, 1957). DOI: `10.1016/j.ijforecast.2003.09.015`.

[18] E. S. Gardner, Jr. and E. McKenzie, "Forecasting Trends in Time Series," *Manage. Sci.*, vol. 31, no. 10, pp. 1237–1246, Oct. 1985. DOI: `10.1287/mnsc.31.10.1237`.

[19] A. Neumaier, "Rundungsfehleranalyse einiger Verfahren zur Summation endlicher Summen," *ZAMM*, vol. 54, no. 1, pp. 39–51, 1974. DOI: `10.1002/zamm.19740540106`.

[20] F. Wilcoxon, "Individual Comparisons by Ranking Methods," *Biometrics Bull.*, vol. 1, no. 6, pp. 80–83, Dec. 1945. DOI: `10.2307/3001968`.

[21] J. L. Hodges, Jr. and E. L. Lehmann, "Estimates of Location Based on Rank Tests," *Ann. Math. Stat.*, vol. 34, no. 2, pp. 598–611, Jun. 1963. DOI: `10.1214/aoms/1177704172`.

[22] S. Holm, "A Simple Sequentially Rejective Multiple Test Procedure," *Scand. J. Stat.*, vol. 6, no. 2, pp. 65–70, 1979. JSTOR: 4615733 (no DOI registered).

[23] D. F. Bauer, "Constructing Confidence Sets Using Rank Statistics," *J. Am. Stat. Assoc.*, vol. 67, no. 339, pp. 687–690, 1972. DOI: `10.1080/01621459.1972.10481279`.
