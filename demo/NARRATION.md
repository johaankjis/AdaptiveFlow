# MapleLeaf M-Demo — timed narration script

Total run: **80 s** (10 + 15 + 20 + 15 + 15 + 5), then the final frame holds.
Speak roughly one line per beat; timestamps are the demo clock (`?t=` uses
the same seconds). Record the whole take in one pass, then trim.

---

## Start screen (before pressing Play)

> This is MapleLeaf — a replay of completed routing research. Everything you
> are about to see is either a recorded Mininet experiment or a clearly
> labelled simulation. Nothing is live, nothing is invented.

*(press **Play**; press **H** for recording mode first if capturing)*

## Scene 1 — Topology (0–10 s)

- **0:00–0:03** — "The testbed is a diamond: two hosts, four OpenFlow
  switches, and two equal-length paths between them."
- **0:03–0:06** — "By default, traffic takes the shortest path through s2 —
  here, the light path."
- **0:06–0:08** — "An alternate route through s3, in violet, has idle capacity."
- **0:08–0:10** — "But one link decides everything: s2 to s4 carries only
  ten megabits per second — one tenth of every other link. The workload
  runs light for the first thirty seconds, then heavy from forty to sixty."

## Scene 2 — Conventional routing (10–25 s, clock 0:00–0:15 of scene)

**Which variant?** If the bundle was built from the four archives (reactive
runs + M3.3 figures + M4B study, no conventional run directories), Scene 2
shows recorded per-phase results and the measured M3.3 figure instead of a
replay: use **Variant B**. With all four run directories, use **Variant A**.

### Variant A — conventional trial replayed from its logs

- **10 s (0:00)** — "First, conventional shortest-path routing, replaying a
  real recorded trial at four times speed."
- **12.5 s (0:02.5)** — "The light phase barely tickles the bottleneck —
  goodput tracks the offered load and loss is near zero."
- **20 s (0:10)** — "Then the heavy phase starts: twelve to sixteen
  megabits per second offered into a ten-megabit link."
- **22.5 s (0:12.5)** — "The path never moves, so the excess is simply
  dropped: about a third of all packets, and round-trip times blow past
  three quarters of a second. These numbers are the recorded phase
  aggregates."

### Variant B — recorded results (four-archive input)

- **10 s (0:00)** — "First, conventional shortest-path routing. These are
  the two recorded conventional trials; we show their measured results
  rather than a replay."
- **11–17 s (0:01–0:07)** — "In the light phase the bottleneck is far from
  full: goodput tracks the offered load and loss is near zero."
- **17 s (0:07)** — "In the heavy phase, twelve to sixteen megabits per
  second are offered into a ten-megabit link."
- **20–25 s (0:10–0:15)** — "The path never moves — zero route changes in
  both trials — so the excess is dropped: about a third of all packets, and
  round-trip times past three quarters of a second. The figure is the
  measured utilization per phase from those trials."

## Scene 3 — Reactive routing (25–45 s, clock 0:00–0:20 of scene)

- **25 s (0:00)** — "Next, the reactive policy — also recorded, replayed at
  three times speed, both trials side by side."
- **27.5 s (0:02.5)** — "The controller watches the bottleneck. Above zero
  point eight utilization it switches to the alternate path; it only comes
  back below zero point five."
- **~34–36 s** — "Watch the counters and the path: every switch is a real
  decision from the recorded decision log. Each trial counts its own route
  changes; the big number is both trials combined."
- **~40 s (0:15)** — "It works — loss collapses — but it keeps reacting:
  the utilization bounces around the thresholds and the route flaps back
  and forth. Reacting is not the same as deciding."

## Scene 4 — Measured comparison (45–60 s, clock 0:00–0:15 of scene)

- **45 s (0:00)** — "Here is the congested-phase scoreboard, exactly as
  measured: two recorded trials per policy, seed forty-two."
- **~50 s (0:05)** — "Reactive routing delivers fourteen point six eight
  megabits per second with zero loss, versus nine point five nine and
  thirty-one point seven percent loss on the static path — and mean RTT
  falls from seven hundred seventy milliseconds to fifty-eight."
- **~55 s (0:10)** — "But the cost is motion: fifteen route changes and one
  hundred eighty mid-trial flow modifications in each reactive trial — thirty
  route changes and three hundred sixty modifications across both trials —
  against none."
  *(Add only if the export printed all PASS: "Each of these values was
  checked against the recorded artifacts when the replay was exported.")*

## Scene 5 — AdaptiveFlow simulation (60–75 s, clock 0:00–0:15 of scene)

- **60 s (0:00)** — "Now the simulation — and it is *only* a simulation: an
  offline model on synthetic demand, four topologies, six workloads,
  thirty held-out seeds. Not live measurements."
- **~64 s (0:04)** — "Against the modeled reactive baseline, AdaptiveFlow
  cuts modeled loss from fifteen point one percent to seven point seven
  five."
- **~68 s (0:08)** — "The striking number is stability: one point eight
  seven route changes on average instead of fifty-eight — ninety-six point
  eight percent fewer — and twenty-two flow modifications instead of seven
  hundred two. In the model, it changes less and loses less."

## Scene 6 — Takeaway (75–80 s)

- **75 s** — "Better routing means knowing when to change paths —
  and when to stay."

*(hold on the final frame; stop the recording after ~3–5 s of hold)*
