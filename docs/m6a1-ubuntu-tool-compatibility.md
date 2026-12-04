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
| iperf3 | receiver (server) JSON with per-stream `out_of_order` and received-packet counts | **to be confirmed on Ubuntu**; see the controlled capability check below |
| iputils ping | `-D` epoch-timestamped reply lines; `(DUP!)` duplicate marker | any recent iputils; **to be confirmed on Ubuntu** |
| Mininet (`mn`) | version string via `mn --version` | recorded only; no minimum |
| Open vSwitch (`ovs-vsctl`) | version string via `ovs-vsctl --version` | recorded only; no minimum |
| OS-Ken (`osken-manager`) | version via `osken-manager --version` | recorded only; **to be confirmed on Ubuntu** (that the flag is supported) |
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

**Blocks when absent:** a missing/ambiguous netem or HTB object, a
non-JSON or non-array output, or a rate whose value times 8 does not
match the configured link rate: `QdiscSampler` raises `CaptureError`
(`mapleleaf/capture_writer.py`), nothing is written for the failed
sample, and the collector blocks the queue-evidence class.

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
versions (`mn --version`, `ovs-vsctl --version`,
`osken-manager --version`, `iperf3 --version`, `tc -V`), per-CPU
`scaling_governor` (from `/sys/devices/system/cpu/cpu<N>/cpufreq/`),
`/proc/loadavg` and `/proc/meminfo`. A field that cannot be read is
recorded as `null` with a reason under `unreadable_fields` — never
dropped. Both stages are required for an M6A.1-layout capture; a
missing or malformed snapshot blocks readiness.

## Controller poll log

`raw/controller_polls.jsonl` (schema `mapleleaf.controller-poll-v1`, one
line per poll): nominal 0.5 s cadence; `interval_s` null on the first
poll; status one of `warm-up` / `decided` / `error`. An error poll, a
poll gap above 1.5x the nominal interval, incomplete coverage of the
trial, or an interface-read count that differs from the planned
interface count blocks readiness. Poll drift diagnostics (maximum and
mean interval) are recorded in the capture document's
`m6a1_diagnostics`.

## What blocks when absent (summary)

Every missing, inconsistent or unsupported evidence class blocks
readiness with an explicit reason: access-port telemetry (rx/tx for
every planned interface on every poll, interval gaps above 1.5x
nominal, counter reset/regression), the controller poll log, a missing
receiver report for a planned flow, receiver/client disagreement beyond
the documented rule, environment snapshots, first-switch/probe
diagnostics with self-inconsistent duplicate accounting.
