# M6A.1 Ubuntu tool compatibility requirements

This document is the binding reference for which tool versions the
M6A.1 instrumentation requires on the Ubuntu emulation host, the exact
commands the capture writer and collector rely on, the fields each
command must emit, and what blocks when a requirement is absent.
Everything here is defined **offline**: no command below is executed by
the committed code in M6A.1; live behaviour must be confirmed on the
Ubuntu host. Items that cannot be verified offline are marked
**to be confirmed on Ubuntu**.

## Version summary

| Tool | Required capability | Version requirement |
|---|---|---|
| iproute2 (`tc`) | JSON output for `tc -j class show` and `tc -j qdisc show` with the layout below | later than **6.1.0** (class JSON output) |
| iperf3 | receiver (server) JSON with per-stream `out_of_order` and received-packet counts; `-s -1 -J` flush completeness at phase end (see below) | **to be confirmed on Ubuntu**; see the controlled capability check below |
| iputils ping | `-D` epoch-timestamped reply lines; `(DUP!)` duplicate marker | any recent iputils; **to be confirmed on Ubuntu** |
| Mininet (`mn`) | version string via `mn --version` | recorded only; no minimum |
| Open vSwitch (`ovs-vsctl`) | version string via `ovs-vsctl --version` | recorded only; no minimum |
| OS-Ken (Python package `os-ken`) | version recorded from **package metadata** (`importlib.metadata.version("os-ken")`, injected as the capture writer's `package_version` probe) | recorded only; `osken-manager` was **removed in os-ken >= 4** and is never probed |
| Python | the controller/runner interpreter | recorded (`platform.python_version()`) |

## `tc` / iproute2

Commands executed per planned queue interface (via the injected
root-namespace runner; the live backend allows only `tc` and `ip`):

```sh
tc -s -j qdisc show dev <if>      # e.g. s2-eth2, s3-eth2
tc -j -s class show dev <if>
```

Required fields, in the iproute2 JSON layout fixed in M5F:

- qdisc objects are identified by `kind`; the **netem** qdisc object
  must carry FLAT stats keys `backlog` (exact backlog in **bytes**) and
  `qlen` (backlog in **packets**), and `options.limit` (the netem queue
  limit in packets);
- the **HTB class** object must carry its `rate` as a **top-level key in
  bytes per second** (e.g. `1250000` for 10 Mbit/s): iproute2's JSON
  rate printer emits the kernel rate unchanged and only the text form
  converts to bits. `tc -V` (or `tc --version`) supplies the recorded
  iproute2 version.
- Class JSON output requires iproute2 **later than 6.1.0**. A `rate`
  that appears only under `options`, a rounded `Kb`/`Mb` text backlog,
  or a missing `options.limit` blocks collection with an explicit reason.

**Blocks when absent:** a missing or ambiguous netem or HTB object, or a
non-JSON or non-array output: `QdiscSampler` raises `CaptureError`
(`mapleleaf/capture_writer.py`), nothing is written for the failed
sample, and the collector blocks the queue-evidence class.

**Queue configuration hard stop (amendment §1.1(2)).** The capture plan
records the expected HTB rate (the link capacity of the queue's egress
interface) and netem limit (1000 packets) of every planned queue. The
collector blocks readiness when any snapshot's class `rate` times 8, or
its netem `limit`, differs from the plan.

## iperf3

The runner saves **both** JSON reports per planned (phase, flow):

- `raw/iperf3_server_<phase>_<flow>.json` — the **receiver (server)**
  report; the **only** source of received packets and `out_of_order`:
  `end.sum_received` (or receiver-marked `end.sum`) must carry integer
  `packets` (received) and `out_of_order`.
- `raw/iperf3_<phase>_<flow>.json` — the **client (sender)** report,
  used only as a cross-check: `end.sum_sent.packets` is the sent count.

Which side's JSON carries `out_of_order` and the received-packet
denominator is exactly this: **the receiver's**; the client report
cannot substitute for it. Whether the pinned Ubuntu iperf3 emits
`out_of_order` and `packets` in these shapes is **to be confirmed on
Ubuntu** via the controlled receiver capability test (amendment §1.2);
a receiver report that omits either field blocks the flow. Disagreement
beyond the documented rule blocks readiness: the receiver must not
receive more datagrams than the client sent, and the loss percentage
derived from client-sent and receiver-received must agree with the
receiver's own `lost_percent` within 0.5 percentage points.
**Duplicate vs out-of-order accounting:** iperf3 has no separate
duplicate counter; its receiver `out_of_order` counts every datagram
whose sequence does not advance the maximum seen so far, so duplicated
datagrams are counted inside `out_of_order` (it is an upper bound on
reordering, never the denominator). The received-packet denominator is
never adjusted for duplicates.

**`iperf3 -s -1 -J` flush completeness at phase end:** the server runs
with `-1` (one-off) so it terminates after a single connection and its
JSON report is flushed to disk **when the phase's client side ends the
test**. At phase end the runner waits up to 5 s for the server and saves
any non-empty output. It does not itself check that the report is
complete; the collector does. A receiver JSON that is missing, truncated (the
process still holding the file open at phase end), or lacking the
received-packet denominator blocks readiness for that flow. Whether the
pinned Ubuntu iperf3 flushes the complete JSON before the one-off server
exits is **to be confirmed on Ubuntu** via the controlled receiver
capability test.

## iputils ping

```sh
ping -D <destination>
```

Required output: reply lines prefixed with `[<epoch seconds>]`
(the `-D` timestamp), a statistics block, and `(DUP!)`-marked duplicate
replies. Duplicate replies add neither a received packet nor an RTT
sample (M5F behaviour): they are counted (`duplicate_replies` in the
capture diagnostics) and cross-checked against the statistics block's
`+N duplicates` clause; a mismatch blocks readiness. Probe coverage and
lost replies are reported per phase; nothing is imputed for missing
replies. Exact iputils version: **to be confirmed on Ubuntu**.

## Environment snapshot

`capture/environment_<before|after>.json` records, per stage: kernel
(`/proc/version`), OS release (`/etc/os-release`), Python version, tool
versions (`mn --version`, `ovs-vsctl --version`, `iperf3 --version`,
`tc -V`) and the **OS-Ken package version from package metadata** — the
capture writer records `package_version("os-ken")` (the runner wires
`importlib.metadata.version`); `osken-manager` no longer exists in
os-ken >= 4 and is never probed. The CPU list is read from
`/sys/devices/system/cpu/online` (comma-separated ids and `A-B` ranges,
e.g. `0-3,5`), never via `nproc`, and each listed CPU's
`scaling_governor` is then read from
`/sys/devices/system/cpu/cpu<N>/cpufreq/`. `/proc/loadavg` and
`/proc/meminfo` are recorded as read. A field that cannot be read —
including the os-ken version when the package is not installed (the
probe raises) — is recorded as `null` with a reason under
`unreadable_fields`, never dropped. Both stages are required for an
M6A.1-layout capture; a missing or malformed snapshot blocks readiness.

## Controller poll log

`raw/controller_polls.jsonl` (schema `mapleleaf.controller-poll-v1`, one
line per poll): nominal 0.5 s cadence; `interval_s` null on the first
poll; status one of `warm-up` / `decided` / `error`. An in-trial error
poll, an in-trial poll gap above 1.5x the nominal interval, incomplete
coverage of the trial, or an in-trial poll that did not read every
planned interface blocks readiness. Polls **after the trial end** (the
live controller keeps polling until teardown) are teardown diagnostics:
their error statuses, gaps crossing the trial end and missing interfaces
are recorded as non-blocking `teardown_notes` in the capture document's
`m6a1_diagnostics`. Poll drift diagnostics (maximum and mean interval)
are recorded there too.

## Qdisc sample coverage

`capture/qdisc_<queue_id>.json` must cover the trial: a gap between
consecutive samples above 1.5x the declared `qdisc_sample_interval_s`, a
first sample later than one declared interval after the anchor, or a
last sample more than 1.5 declared intervals before the trial end blocks
readiness — the queue evidence is incomplete and no occupancy is imputed
for the gap. A non-empty `capture/capture_errors.jsonl` (one
`mapleleaf.capture-error-v1` record per failed capture sample, written
by the runner) blocks readiness the same way.

## Controller CPU record

`capture/controller_cpu.json` (schema `mapleleaf.controller-cpu-v1`,
keys `schema`, `pid`, `clock_ticks_per_s`, `utime_ticks_start`,
`stime_ticks_start`, `utime_ticks_end`, `stime_ticks_end`,
`monotonic_start_s`, `monotonic_end_s`) records the controller process's
`/proc` CPU time in clock ticks around the trial. When present, the
collector reports the controller CPU seconds, the elapsed monotonic
seconds and the CPU fraction in `m6a1_diagnostics.controller_cpu`. Its
absence blocks readiness only when the plan layout is `m6a1` **and** the
execution mode is `live-mininet`; offline runs may omit it and the
diagnostic is `null`.

## What blocks when absent (summary)

Every missing, inconsistent or unsupported evidence class blocks
readiness with an explicit reason: access-port telemetry (rx/tx for
every planned interface on every poll, interval gaps above 1.5x
nominal, counter reset/regression), the controller poll log, a missing
receiver report for a planned flow, receiver/client disagreement beyond
the documented rule, environment snapshots, first-switch/probe
diagnostics with self-inconsistent duplicate accounting, qdisc sample
coverage (gaps above 1.5x the declared interval, incomplete trial
coverage, recorded capture errors) and — for a live-mininet M6A.1
capture only — the controller CPU record.
