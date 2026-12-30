# M4C figure captions

## m4c-model-validation

Congested-phase loss and route changes of the recorded baseline trials (black) and of two offline models with two swap-outage assumptions (hatched). Left: conventional routing, the calibration set (no parameter was fitted to it). Right: reactive routing, the evaluation set. Recorded values are those reported from the M4B run; simulated values replay the planned workload (seed 42) converted to frame bits. The queue model uses the emulator's default 1000-packet netem buffer; the fluid model has no buffer. The comparison is not blind: the recorded values were known when the queue model was written.

## m4c-queue-mechanism

Queue-model time series for the planned workload on diamond-v1 (simulated, no swap outage). Top: offered and delivered rate. Bottom: backlog of the bottleneck buffer in packets; shaded intervals are on the default route. Conventional routing fills the 1000-packet buffer and then drops; reactive routing returns to the default route for single intervals, fills part of the buffer, and lets it drain while traffic is on the alternate route, so nothing is dropped.

## m4c-outage-bound

Reactive congested-phase loss predicted for the planned workload as a function of the assumed route-swap outage (simulated). The recorded reactive loss was reported as 0 %; the shaded bands mark predictions consistent with that value if it was rounded to two decimals or to an integer. This bound is an inference from the evaluation trials and was not used to set any parameter compared against those trials.

## m4c-model-dependence

The comparison between policies depends on the link model (simulated, M4C confirmation seeds 2000-2029, synthetic suite). Rows: fluid model with the M4B assumptions (0.1 s outage) and queue model without outage. Columns: loss, 95th percentile queueing delay (queue model only) and route changes, per topology. Bars are means over seeds; whiskers are 95 % bootstrap intervals over seeds.

## m4c-r1-vs-original

Paired difference between the r1 revision and the original AdaptiveFlow per topology (simulated, confirmation seeds 2000-2029, no swap outage), in the fluid and the queue model. Markers are means over seeds; bars are 95 % bootstrap intervals over seeds. Dotted lines are the thresholds of the adoption rule fixed before the study was run.

## m4c-forecast-overshoot

Forecasting defect (simulated). At the start of the uncongested phase the offered load steps from 0 to 5.41 Mbit/s (5.2 Mbit/s of payload in frame bits) on the 10 Mbit/s bottleneck. The damped-trend forecast overshoots to 8.3 Mbit/s, the predicted utilization crosses the 0.8 leave threshold, and AdaptiveFlow leaves the default route although it is 54 % utilized. With 5.2 Mbit/s the overshoot stays just below the threshold, which is why the M4A test did not catch it.

## m4c-protocol-design

Design of the frozen live protocol. Each block uses one workload seed and runs all four arms in an order randomised from the block seed. The first three blocks are a variance pilot that fixes the final number of blocks (10 to 20) by a pre-declared formula; they are not used to fit anything. Model predictions are registered before the first trial and compared with the measurements afterwards.
