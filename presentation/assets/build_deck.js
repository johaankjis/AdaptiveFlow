/*
 * Build script for presentation/AdaptiveFlow.pptx (10 slides, 16:9).
 *
 * Usage (from the repository root):
 *   npm install pptxgenjs jszip      # once, anywhere on NODE_PATH
 *   node presentation/assets/build_deck.js
 *
 * Outputs:
 *   presentation/AdaptiveFlow.pptx
 *   presentation/speaker-notes.md   (generated from the same notes as the deck)
 *
 * Every visual in the deck is a native, editable PowerPoint element (text
 * boxes, shapes, tables). No raster figure is embedded. Measured Mininet
 * figures are NOT available on the build machine; their slots are labeled
 * placeholder frames (see presentation/figure-sources.md).
 */
const path = require("path");
const fs = require("fs");
const pptxgen = require("pptxgenjs");

const OUT_DIR = path.resolve(__dirname, "..");

// ---------------------------------------------------------------- palette
const NAVY = "14233F";
const INK = "2B3A55"; // body text
const MUTED = "5B677A";
const BG = "FAFBFC";
const WHITE = "FFFFFF";
const PANEL = "EEF2F7";
const RULE = "C9D2DE";
const BLUE = "2B6CB0";
const BLUE_TINT = "E3EDF8";
// Fixed policy colours, used everywhere a policy is named.
const CONV = "5B6B82"; // Conventional = slate / gray-blue
const CONV_TINT = "E9ECF1";
const REAC = "C2610C"; // Reactive = orange
const REAC_TINT = "FCEBDD";
const ADAP = "0F766E"; // AdaptiveFlow = teal
const ADAP_TINT = "DDF1EE";

const FONT = "Arial";
const W = 13.333;
const M = 0.6; // left/right margin
const CW = W - 2 * M; // content width

// ------------------------------------------------------------------ notes
const SLIDES = [
  {
    title: "AdaptiveFlow",
    time: "0:30",
    notes:
      "Good morning. We are Johaan, Carlson and John, and our project is AdaptiveFlow: lightweight, stability-aware congestion management in software-defined networks. " +
      "In the next twelve minutes we cover why we looked at this, what we built, what we measured on an emulated network, and what an offline simulation study suggests about our proposed policy. " +
      "One thing to keep in mind from the start: two of our three policies were tested live in Mininet. AdaptiveFlow itself has so far only been evaluated in an offline model.",
  },
  {
    title: "Introduction",
    time: "1:15",
    notes:
      "Software-defined networking separates the control plane, which decides where traffic goes, from the data plane, which forwards packets. " +
      "A central controller sees the whole network, collects statistics from the switches, and programs forwarding rules through a southbound protocol, in our case OpenFlow [1]. Applications such as routing policies sit on top and talk to the controller through a northbound interface. " +
      "Conventional shortest-path routing does not look at load. It keeps sending traffic over the shortest path even when that path is congested and another path is idle. " +
      "A controller can react to congestion by moving traffic, but every move costs rule updates and can disturb the flows. " +
      "That leads to our research question: can stability-aware SDN routing maintain competitive performance while reducing unnecessary route changes?",
  },
  {
    title: "Motivation & Challenges",
    time: "1:30",
    notes:
      "When offered load exceeds a link's capacity, queues build up, delay rises and packets are dropped, while an alternate path may sit underutilized. " +
      "The obvious fix is reactive routing: move traffic away when a link gets hot. The problem is oscillation. Once traffic moves away, the original path looks idle again, the policy moves back, and it congests again. " +
      "We saw exactly this in our measured Mininet runs: the reactive policy repeatedly switched routes during the congested phase in both reactive trials: 15 route changes in each trial, 30 across the two measured reactive runs, with 180 mid-trial flow modifications per trial, 360 in total. " +
      "The frame on the right is reserved for the measured route timeline figure, cmp-route-timeline.png, which is produced on the experiment machine and will be dropped in here. " +
      "There are two more constraints. The controller only sees what it polls, so monitoring is delayed and noisy, and every route change costs control-plane work in the form of flow-rule updates. " +
      "So the core trade-off is responsiveness versus stability.",
  },
  {
    title: "Literature Review",
    time: "1:15",
    notes:
      "Four works frame the project. " +
      "OpenFlow, by McKeown and colleagues in 2008 [1], introduced programmable forwarding: a standard interface that lets a controller install flow rules in switches. " +
      "Hedera, by Al-Fares and colleagues in 2010 [2], showed dynamic flow scheduling in data centers: a central scheduler moves large flows onto less-loaded paths. " +
      "B4, by Jain and colleagues in 2013 [4], describes centralized SDN traffic engineering on a wide-area network. " +
      "SWAN, by Hong and colleagues in 2013 [5], also does centralized traffic engineering and pays explicit attention to transient congestion while the network is being updated. " +
      "These systems show that centralized control can use capacity much better, and SWAN in particular shows that the act of changing routes has its own cost. " +
      "Our direction follows from that: we investigate lightweight stability-aware routing and the trade-off between performance and control overhead. We are studying this trade-off at small scale; we are not claiming a new result over these systems.",
  },
  {
    title: "Contributions",
    time: "0:45",
    notes:
      "This slide lists who did what. [Each presenter: state your individual contributions here; the cards on the slide are placeholders to be filled in before presenting.] " +
      "Together, the team produced three things: an SDN experimental framework, a comparative evaluation of routing policies, and the AdaptiveFlow research model.",
  },
  {
    title: "Implementation",
    time: "1:30",
    notes:
      "The stack is plain Python on top of Mininet [3] for emulation, Open vSwitch as the software switch, OpenFlow 1.3 as the southbound protocol, OS-Ken as the controller framework, iPerf3 for traffic generation and Matplotlib for figures. " +
      "The architecture is a loop. Telemetry, meaning link counters polled from the switches, feeds the routing policy. The policy's decision goes to the OS-Ken controller, which installs or swaps OpenFlow rules in the forwarding plane, Open vSwitch running inside Mininet. Traffic then flows, we evaluate performance, and the forwarding plane's counters feed back into telemetry. " +
      "The routing policy is a plain Python component behind a common interface, so every policy runs through the same controller and measurement path. " +
      "Status matters here. Conventional shortest-path routing and the reactive policy have both been tested live in Mininet. AdaptiveFlow exists as an offline model and simulation only. It has not been run on a switch.",
  },
  {
    title: "Demo",
    time: "2:00",
    notes:
      "This is the diamond topology used in the experiments. Host h1 sends four UDP flows, f1 to f4, to host h2 using iPerf3. " +
      "There are two routes through the diamond. The default, shortest-hop route goes h1, s1, s2, s4, h2, and its s2 to s4 link is limited to 10 megabits per second, so that link is the bottleneck. The alternate route goes h1, s1, s3, s4, h2 over 100 megabit links. Every switch-to-switch link has 5 milliseconds of delay; host links have 1 millisecond. " +
      "The workload has two phases. In the uncongested phase, from 10 to 30 seconds, the offered load is 4 to 8 megabits per second, below the bottleneck. In the congested phase, from 40 to 60 seconds, it is 12 to 16 megabits per second, above the bottleneck. " +
      "Under conventional routing all traffic stays on the default route and the alternate branch is unused. Under the reactive policy the controller moves traffic when the bottleneck utilization passes its threshold. " +
      "[Play the recorded demo or show the terminal screenshot here. The demo shows the conventional and reactive policies only. AdaptiveFlow has not been run live.]",
  },
  {
    title: "Results",
    time: "2:15",
    notes:
      "There are two separate kinds of evidence on this slide and they must not be mixed. " +
      "On the left are measurements from Mininet, conventional versus reactive, in the congested phase, two trials per policy with seed 42. Reactive routing raised goodput from 9.59 to 14.68 megabits per second, removed packet loss, which was 31.70 percent under conventional routing, and cut mean round-trip time from about 771 to about 58 milliseconds. P95 round-trip time fell from 872 to 258.5 milliseconds. The price is in the last two rows: zero route changes for conventional, 15 per trial for reactive, which is 30 across both trials, and 180 mid-trial flow modifications per reactive trial, 360 in total. " +
      "On the right are simulated results from our offline fluid model, reactive versus AdaptiveFlow. These use synthetic demand and are not measurements. Across four topologies, six workloads and 30 seeds per case, modeled loss was 15.10 percent for reactive and 7.75 percent for AdaptiveFlow. Mean route changes per trial dropped from 58.48 to 1.87, and mean flow-mods from 702 to 22. " +
      "That is 96.8 percent fewer modeled route changes. " +
      "The numbers on the two sides come from different settings, so they should not be compared with each other. The study report also has ablation and performance figures, which we can show in questions.",
  },
  {
    title: "Conclusion",
    time: "1:15",
    notes:
      "To conclude. First, reactive routing improved measured performance in Mininet: higher goodput, no loss, lower delay in the congested phase. " +
      "Second, it did so with frequent route switching, which is a form of instability and costs control-plane work. " +
      "Third, in simulation AdaptiveFlow shows promising reductions in modeled routing churn. " +
      "Fourth, the ablation study indicates that the stability mechanisms did most of the work. Removing the forecast barely changed the outcome: 1.87 versus 2.13 route changes and 7.75 versus 7.80 percent modeled loss. Removing the stability rules brought the route changes back to about 59. " +
      "Fifth, AdaptiveFlow has not been validated live; that is the main future work. " +
      "Sixth, the model's accuracy and the small set of topologies are limitations, and the study itself found cases where AdaptiveFlow lost slightly more than a baseline. " +
      "Our takeaway: efficient routing is about knowing both where to send traffic and when to avoid changing its path.",
  },
  {
    title: "References",
    time: "0:15",
    notes:
      "These are the references cited in the talk, numbered as on the earlier slides. Thank you. We are happy to take questions.",
  },
];

// ------------------------------------------------------------------ setup
const pres = new pptxgen();
pres.layout = "LAYOUT_WIDE"; // 13.333 x 7.5 in, 16:9
pres.title = "AdaptiveFlow";
pres.subject = "Lightweight Stability-Aware Congestion Management in Software-Defined Networks";
pres.author = "Johaan, Carlson, John";
pres.theme = { headFontFace: FONT, bodyFontFace: FONT };

const FOOTER_Y = 6.95;
const footerObjects = [
  {
    text: {
      text: "AdaptiveFlow  |  Computer Networking Architecture",
      options: { x: M, y: FOOTER_Y, w: 8, h: 0.3, fontSize: 12, color: MUTED, fontFace: FONT, margin: 0 },
    },
  },
];
const slideNumber = { x: W - M - 1.0, y: FOOTER_Y, w: 1.0, h: 0.3, fontSize: 12, color: MUTED, fontFace: FONT, align: "right" };

pres.defineSlideMaster({
  title: "TITLE",
  background: { color: BG },
  objects: [
    ...footerObjects,
    {
      placeholder: {
        options: { name: "title", type: "title", x: 0.8, y: 1.55, w: 6.6, h: 1.2, fontSize: 60, bold: true, color: NAVY, fontFace: FONT, align: "left", valign: "middle", margin: 0 },
        text: "",
      },
    },
  ],
  slideNumber,
});
pres.defineSlideMaster({
  title: "CONTENT",
  background: { color: BG },
  objects: [
    ...footerObjects,
    {
      placeholder: {
        options: { name: "title", type: "title", x: M, y: 0.4, w: CW, h: 0.8, fontSize: 34, bold: true, color: NAVY, fontFace: FONT, align: "left", valign: "middle", margin: 0 },
        text: "",
      },
    },
  ],
  slideNumber,
});

// ---------------------------------------------------------------- helpers
function newSlide(i) {
  const s = pres.addSlide({ masterName: i === 0 ? "TITLE" : "CONTENT" });
  s.addText(SLIDES[i].title, { placeholder: "title" });
  s.addNotes(SLIDES[i].notes);
  return s;
}
function text(s, t, o) {
  s.addText(t, Object.assign({ isTextBox: true, fontFace: FONT, fontSize: 18, color: INK, margin: 0, valign: "top" }, o));
}
function box(s, o) {
  s.addShape(o.round === false ? pres.ShapeType.rect : pres.ShapeType.roundRect, {
    x: o.x, y: o.y, w: o.w, h: o.h,
    fill: { color: o.fill || WHITE },
    line: o.line === null ? { type: "none" } : { color: o.line || RULE, width: o.lineW || 1, dashType: o.dash || "solid" },
    rectRadius: o.radius === undefined ? 0.08 : o.radius,
    objectName: o.name,
  });
}
/** Shape with centred text inside it. */
function labelBox(s, t, o) {
  s.addText(t, {
    shape: o.shape || pres.ShapeType.roundRect,
    x: o.x, y: o.y, w: o.w, h: o.h,
    fill: { color: o.fill || WHITE },
    line: o.line === null ? { type: "none" } : { color: o.line || RULE, width: o.lineW || 1, dashType: o.dash || "solid" },
    rectRadius: o.radius === undefined ? 0.08 : o.radius,
    fontFace: FONT, fontSize: o.fontSize || 18, bold: o.bold, italic: o.italic, color: o.color || NAVY,
    align: o.align || "center", valign: o.valign || "middle", margin: o.margin === undefined ? 0.06 : o.margin,
    objectName: o.name,
  });
}
/** Straight connector from (x1,y1) to (x2,y2). */
function seg(s, x1, y1, x2, y2, o = {}) {
  const line = { color: o.color || CONV, width: o.width || 1.5, dashType: o.dash || "solid" };
  if (o.arrow) line.endArrowType = "triangle";
  if (o.startArrow) line.beginArrowType = "triangle";
  s.addShape(pres.ShapeType.line, {
    x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x2 - x1), h: Math.abs(y2 - y1),
    flipH: x2 < x1, flipV: y2 < y1, line, objectName: o.name,
  });
}
function bullets(s, items, o) {
  const runs = items.map((it, i) => ({
    text: it,
    options: { bullet: { indent: 18 }, breakLine: i < items.length - 1, paraSpaceAfter: o.gap === undefined ? 10 : o.gap },
  }));
  text(s, runs, o);
}
/** Dashed, clearly labelled placeholder frame for a figure that is not available yet. */
function placeholder(s, x, y, w, h, headline, sub, name) {
  box(s, { x, y, w, h, fill: WHITE, line: BLUE, lineW: 1.5, dash: "dash", radius: 0.06, name });
  text(s, [
    { text: headline, options: { bold: true, color: BLUE, fontSize: 18, breakLine: true } },
    { text: sub, options: { color: MUTED, fontSize: 16 } },
  ], { x: x + 0.3, y, w: w - 0.6, h, align: "center", valign: "middle" });
}

/**
 * Diamond topology from scenarios/diamond-v1.json:
 * h1 - s1 - {s2 | s3} - s4 - h2. Returns node centres.
 */
function diamond(s, g, opt = {}) {
  const P = {
    h1: [g.x0, g.ym], s1: [g.x1, g.ym], s3: [g.x2, g.yt], s2: [g.x2, g.yb], s4: [g.x3, g.ym], h2: [g.x4, g.ym],
  };
  const links = [
    ["h1", "s1", CONV, 1.75], ["s4", "h2", CONV, 1.75],
    ["s1", "s3", opt.altColor || CONV, opt.altWidth || 1.75], ["s3", "s4", opt.altColor || CONV, opt.altWidth || 1.75],
    ["s1", "s2", opt.defColor || CONV, opt.defWidth || 1.75], ["s2", "s4", opt.bottleneckColor || opt.defColor || CONV, opt.bottleneckWidth || 1.75],
  ];
  links.forEach(([a, b, color, width]) => seg(s, P[a][0], P[a][1], P[b][0], P[b][1], { color, width, name: `link ${a}-${b}` }));
  const r = g.node / 2;
  Object.entries(P).forEach(([id, [cx, cy]]) => {
    const host = id.startsWith("h");
    labelBox(s, opt.labels === false ? "" : id, {
      shape: host ? pres.ShapeType.ellipse : pres.ShapeType.roundRect,
      x: cx - r, y: cy - r, w: g.node, h: g.node,
      fill: host ? WHITE : NAVY, line: NAVY, lineW: 1.5, radius: 0.08,
      color: host ? NAVY : WHITE, bold: true, fontSize: opt.fontSize || 18, margin: 0, name: `node ${id}`,
    });
  });
  return P;
}

// =============================================================== slide 1
{
  const s = newSlide(0);
  text(s, "Lightweight Stability-Aware Congestion Management in Software-Defined Networks", {
    x: 0.8, y: 2.85, w: 6.4, h: 1.2, fontSize: 24, color: BLUE,
  });
  text(s, [
    { text: "Presented by: Johaan | Carlson | John", options: { breakLine: true, paraSpaceAfter: 8 } },
    { text: "Course: Computer Networking Architecture", options: { breakLine: true, paraSpaceAfter: 8 } },
    { text: "Date: November 30, 2026", options: {} },
  ], { x: 0.8, y: 4.55, w: 6.4, h: 1.5, fontSize: 20, color: INK });

  // Restrained topology illustration (editable shapes; schematic only).
  box(s, { x: 7.75, y: 1.45, w: 4.98, h: 4.6, fill: PANEL, line: null, radius: 0.05, name: "illustration panel" });
  diamond(s, { x0: 8.35, x1: 9.3, x2: 10.24, x3: 11.18, x4: 12.13, ym: 3.75, yt: 2.45, yb: 5.05, node: 0.62 }, {
    labels: false, altColor: ADAP, altWidth: 3, defColor: CONV,
  });
}

// =============================================================== slide 2
{
  const s = newSlide(1);
  bullets(s, [
    "SDN separates the control plane from the data plane",
    "A centralized controller monitors the whole network",
    "Forwarding is programmable through OpenFlow rules [1]",
    "Conventional shortest-path routing ignores load: one path congests while another stays idle",
  ], { x: M, y: 1.55, w: 5.9, h: 3.9, fontSize: 20, gap: 14 });

  // SDN architecture diagram (editable).
  const dx = 7.1, dw = 5.63;
  const layer = (y, head, sub, fill, color) => {
    box(s, { x: dx, y, w: dw, h: 1.0, fill, line: null, name: head });
    text(s, [
      { text: head, options: { bold: true, fontSize: 20, color, breakLine: true } },
      { text: sub, options: { fontSize: 16, color } },
    ], { x: dx + 0.25, y, w: dw - 0.5, h: 1.0, valign: "middle" });
  };
  layer(1.5, "Application plane", "Routing policies, monitoring", BLUE_TINT, NAVY);
  layer(3.0, "Control plane", "SDN controller: global network view", NAVY, WHITE);
  layer(4.5, "Data plane", "OpenFlow switches forward packets", PANEL, NAVY);
  const ax = dx + 1.0;
  seg(s, ax, 2.5, ax, 3.0, { color: NAVY, width: 1.75, arrow: true, startArrow: true, name: "northbound arrow" });
  seg(s, ax, 4.0, ax, 4.5, { color: NAVY, width: 1.75, arrow: true, startArrow: true, name: "southbound arrow" });
  text(s, "Northbound API", { x: ax + 0.25, y: 2.5, w: 4.2, h: 0.5, fontSize: 16, color: MUTED, valign: "middle" });
  text(s, "Southbound API: OpenFlow [1]", { x: ax + 0.25, y: 4.0, w: 4.2, h: 0.5, fontSize: 16, color: MUTED, valign: "middle" });

  // Research question band.
  box(s, { x: M, y: 5.75, w: CW, h: 1.0, fill: ADAP_TINT, line: null, name: "research question band" });
  text(s, [
    { text: "Research question  ", options: { bold: true, color: ADAP, fontSize: 18 } },
    { text: "Can stability-aware SDN routing maintain competitive performance while reducing unnecessary route changes?", options: { italic: true, color: NAVY, fontSize: 18 } },
  ], { x: M + 0.3, y: 5.75, w: CW - 0.6, h: 1.0, valign: "middle" });
}

// =============================================================== slide 3
{
  const s = newSlide(2);
  bullets(s, [
    "Congestion brings packet loss and queueing delay",
    "Alternate paths stay underutilized",
    "Reactive rerouting can oscillate between routes",
    "Monitoring accuracy and control-plane overhead limit how well a controller can react",
  ], { x: M, y: 1.55, w: 5.3, h: 3.6, fontSize: 20, gap: 14 });
  box(s, { x: M, y: 5.3, w: 5.3, h: 1.4, fill: BLUE_TINT, line: null, name: "trade-off card" });
  text(s, [
    { text: "The trade-off", options: { bold: true, color: BLUE, fontSize: 18, breakLine: true } },
    { text: "Responsiveness vs. stability", options: { bold: true, color: NAVY, fontSize: 22 } },
  ], { x: M + 0.3, y: 5.3, w: 4.7, h: 1.4, valign: "middle" });

  const px = 6.4, pw = W - M - px;
  placeholder(s, px, 1.5, pw, 3.6,
    "Figure pending: cmp-route-timeline.png (measured, artifacts/figures-m3.3)",
    "Measured reactive route timeline from Mininet. Insert the image in this frame.",
    "PLACEHOLDER cmp-route-timeline");
  box(s, { x: px, y: 5.3, w: pw, h: 1.4, fill: REAC_TINT, line: null, name: "route changes card" });
  text(s, "15", { x: px + 0.3, y: 5.3, w: 1.3, h: 1.4, fontSize: 54, bold: true, color: REAC, valign: "middle" });
  text(s, [
    { text: "route changes per reactive trial, measured in Mininet", options: { bold: true, color: NAVY, fontSize: 18, breakLine: true } },
    { text: "30 across both trials; 180 flow modifications per trial (360 in total)", options: { color: INK, fontSize: 16 } },
  ], { x: px + 1.7, y: 5.3, w: pw - 1.95, h: 1.4, valign: "middle" });
}

// =============================================================== slide 4
{
  const s = newSlide(3);
  const works = [
    ["OpenFlow [1]", "McKeown et al. (2008)", "Programmable network forwarding"],
    ["Hedera [2]", "Al-Fares et al. (2010)", "Dynamic flow scheduling"],
    ["B4 [4]", "Jain et al. (2013)", "Centralized SDN traffic engineering"],
    ["SWAN [5]", "Hong et al. (2013)", "Managing transient congestion during network updates"],
  ];
  const cw = (CW - 0.3) / 2, ch = 1.85;
  works.forEach(([name, who, what], i) => {
    const x = M + (i % 2) * (cw + 0.3), y = 1.5 + Math.floor(i / 2) * (ch + 0.3);
    box(s, { x, y, w: cw, h: ch, fill: WHITE, line: RULE, name: `card ${name}` });
    text(s, [
      { text: name, options: { bold: true, fontSize: 24, color: NAVY } },
      { text: "   " + who, options: { fontSize: 18, color: MUTED, breakLine: true, paraSpaceAfter: 8 } },
      { text: what, options: { fontSize: 20, color: INK } },
    ], { x: x + 0.3, y, w: cw - 0.6, h: ch, valign: "middle" });
  });
  box(s, { x: M, y: 5.8, w: CW, h: 0.95, fill: BLUE_TINT, line: null, name: "research direction band" });
  text(s, [
    { text: "Research direction  ", options: { bold: true, color: BLUE, fontSize: 18 } },
    { text: "Investigating lightweight stability-aware routing and the performance-versus-control-overhead trade-off.", options: { color: NAVY, fontSize: 18 } },
  ], { x: M + 0.3, y: 5.8, w: CW - 0.6, h: 0.95, valign: "middle" });
}

// =============================================================== slide 5
{
  const s = newSlide(4);
  const names = ["Johaan", "Carlson", "John"];
  const cw = (CW - 0.6) / 3, ch = 3.3;
  names.forEach((n, i) => {
    const x = M + i * (cw + 0.3), y = 1.5;
    box(s, { x, y, w: cw, h: ch, fill: WHITE, line: RULE, name: `card ${n}` });
    labelBox(s, n[0], { shape: pres.ShapeType.ellipse, x: x + 0.35, y: y + 0.35, w: 0.8, h: 0.8, fill: NAVY, line: null, color: WHITE, bold: true, fontSize: 24, margin: 0, name: `avatar ${n}` });
    text(s, n, { x: x + 1.35, y: y + 0.35, w: cw - 1.6, h: 0.8, fontSize: 26, bold: true, color: NAVY, valign: "middle" });
    text(s, "[Individual contributions]", { x: x + 0.35, y: y + 1.5, w: cw - 0.7, h: 1.5, fontSize: 20, color: MUTED });
  });
  box(s, { x: M, y: 5.1, w: CW, h: 1.6, fill: PANEL, line: null, name: "shared contribution band" });
  text(s, [
    { text: "Shared contribution", options: { bold: true, color: BLUE, fontSize: 18, breakLine: true, paraSpaceAfter: 6 } },
    { text: "SDN experimental framework, comparative routing evaluation, and AdaptiveFlow research model.", options: { color: NAVY, fontSize: 22 } },
  ], { x: M + 0.3, y: 5.1, w: CW - 0.6, h: 1.6, valign: "middle" });
}

// =============================================================== slide 6
{
  const s = newSlide(5);
  // Stack chips.
  const chips = [["Python", 1.2], ["Mininet [3]", 1.75], ["Open vSwitch", 2.0], ["OpenFlow 1.3", 1.95], ["OS-Ken", 1.3], ["iPerf3", 1.2], ["Matplotlib", 1.55]];
  const gap = (CW - chips.reduce((a, c) => a + c[1], 0)) / (chips.length - 1);
  let cx = M;
  chips.forEach(([t, w]) => {
    labelBox(s, t, { x: cx, y: 1.45, w, h: 0.55, fill: BLUE_TINT, line: null, color: NAVY, fontSize: 18, radius: 0.27, margin: 0, name: `stack ${t}` });
    cx += w + gap;
  });

  // Architecture pipeline with feedback loop.
  const stages = [
    ["Telemetry", ""],
    ["Routing policy", ""],
    ["SDN controller", "OS-Ken"],
    ["Forwarding plane", "OVS / Mininet"],
    ["Performance evaluation", ""],
  ];
  const bw = 2.06, bg = (CW - 5 * bw) / 4, by = 2.5, bh = 1.15;
  stages.forEach(([head, sub], i) => {
    const x = M + i * (bw + bg);
    const runs = [{ text: head, options: { bold: true, fontSize: 18, color: WHITE, breakLine: !!sub } }];
    if (sub) runs.push({ text: sub, options: { fontSize: 16, color: WHITE } });
    labelBox(s, runs, { x, y: by, w: bw, h: bh, fill: NAVY, line: null, name: `stage ${head}` });
    if (i < 4) seg(s, x + bw + 0.05, by + bh / 2, x + bw + bg - 0.05, by + bh / 2, { color: NAVY, width: 2, arrow: true, name: `arrow ${i + 1}` });
  });
  const fx = M + 3 * (bw + bg) + bw / 2, tx = M + bw / 2, fy = by + bh + 0.5;
  seg(s, fx, by + bh, fx, fy, { color: BLUE, width: 2, dash: "dash", name: "feedback down" });
  seg(s, fx, fy, tx, fy, { color: BLUE, width: 2, dash: "dash", name: "feedback across" });
  seg(s, tx, fy, tx, by + bh + 0.04, { color: BLUE, width: 2, dash: "dash", arrow: true, name: "feedback up" });
  text(s, "Feedback loop: switch link counters return to telemetry", { x: tx + 0.3, y: fy + 0.08, w: fx - tx - 0.6, h: 0.35, fontSize: 16, color: BLUE, align: "center", valign: "middle" });

  // Status badges, in fixed policy colours.
  const badges = [
    ["Conventional", "Live-tested in Mininet", CONV, CONV_TINT],
    ["Reactive", "Live-tested in Mininet", REAC, REAC_TINT],
    ["AdaptiveFlow", "Offline model & simulation. NOT live-tested", ADAP, ADAP_TINT],
  ];
  const cw = (CW - 0.6) / 3, y = 5.05, h = 1.65;
  badges.forEach(([name, status, color, tint], i) => {
    const x = M + i * (cw + 0.3);
    box(s, { x, y, w: cw, h, fill: tint, line: null, name: `status ${name}` });
    s.addShape(pres.ShapeType.ellipse, { x: x + 0.3, y: y + 0.36, w: 0.28, h: 0.28, fill: { color }, line: { type: "none" }, objectName: `dot ${name}` });
    text(s, name, { x: x + 0.72, y: y + 0.2, w: cw - 1.0, h: 0.6, fontSize: 22, bold: true, color, valign: "middle" });
    text(s, status, { x: x + 0.3, y: y + 0.85, w: cw - 0.6, h: 0.7, fontSize: 18, color: NAVY });
  });
}

// =============================================================== slide 7
{
  const s = newSlide(6);
  // Editable diamond topology, faithful to scenarios/diamond-v1.json (schematic, no measured data).
  box(s, { x: M, y: 1.45, w: 6.5, h: 3.6, fill: WHITE, line: RULE, radius: 0.04, name: "topology panel" });
  const g = { x0: 1.15, x1: 2.5, x2: 3.85, x3: 5.2, x4: 6.55, ym: 3.25, yt: 2.25, yb: 4.25, node: 0.66 };
  diamond(s, g, { altColor: BLUE, altWidth: 2.25, defColor: NAVY, defWidth: 2.25, bottleneckColor: NAVY, bottleneckWidth: 5.5 });
  const lab = (t, x, y, w, align, bold) => text(s, t, { x, y, w, h: 0.3, fontSize: 14, color: bold ? NAVY : MUTED, bold: !!bold, align, valign: "middle" });
  lab("Alternate route (via s3)", 2.35, 1.53, 3.0, "center", true);
  lab("100 Mbit/s, 5 ms", 1.2, 2.2, 1.85, "right");
  lab("100 Mbit/s, 5 ms", 4.65, 2.2, 1.85, "left");
  lab("100 Mbit/s, 1 ms", 1.0, 2.55, 1.65, "center");
  lab("100 Mbit/s, 1 ms", 5.05, 2.55, 1.65, "center");
  lab("100 Mbit/s, 5 ms", 1.2, 3.98, 1.85, "right");
  text(s, [
    { text: "10 Mbit/s, 5 ms", options: { breakLine: true } },
    { text: "bottleneck" },
  ], { x: 4.65, y: 3.9, w: 2.3, h: 0.55, fontSize: 14, bold: true, color: NAVY, valign: "middle" });
  lab("Default route (via s2)", 2.35, 4.66, 3.0, "center", true);

  bullets(s, [
    "h1 sends UDP flows f1–f4 to h2 with iPerf3",
    "Default route h1–s1–s2–s4–h2: limited by the 10 Mbit/s s2–s4 link",
    "Alternate route h1–s1–s3–s4–h2: 100 Mbit/s links",
    "Uncongested phase, 10–30 s: 4–8 Mbit/s offered",
    "Congested phase, 40–60 s: 12–16 Mbit/s offered, above the bottleneck",
  ], { x: 7.45, y: 1.5, w: W - M - 7.45, h: 3.55, fontSize: 18, gap: 9 });

  placeholder(s, M, 5.3, CW, 1.45,
    "Recorded demo / terminal screenshot — to be inserted",
    "Conventional and Reactive runs in Mininet. AdaptiveFlow has not been run live.",
    "PLACEHOLDER recorded demo");
}

// =============================================================== slide 8
{
  const s = newSlide(7);
  const pw = (CW - 0.33) / 2, py = 1.4, ph = 5.4;
  const hdr = (t, fill) => ({ text: t, options: { bold: true, color: WHITE, fill: { color: fill }, align: "center", valign: "middle", fontSize: 16, fontFace: FONT } });
  const cellL = (t) => ({ text: t, options: { color: NAVY, align: "left", valign: "middle", fontSize: 16, fontFace: FONT, fill: { color: WHITE } } });
  const cellN = (t, bold) => ({ text: t, options: { color: NAVY, bold: !!bold, align: "center", valign: "middle", fontSize: 16, fontFace: FONT, fill: { color: WHITE } } });
  const border = { type: "solid", pt: 0.75, color: RULE };

  // ---- MEASURED
  const lx = M;
  box(s, { x: lx, y: py, w: pw, h: ph, fill: PANEL, line: null, radius: 0.03, name: "measured panel" });
  labelBox(s, "MEASURED — MININET", { x: lx + 0.25, y: py + 0.22, w: 3.3, h: 0.48, fill: NAVY, line: null, color: WHITE, bold: true, fontSize: 18, radius: 0.05, margin: 0, name: "measured label" });
  text(s, "Conventional vs Reactive", { x: lx + 0.25, y: py + 0.78, w: pw - 0.5, h: 0.36, fontSize: 16, color: MUTED, valign: "middle" });
  s.addTable([
    [hdr("Metric", NAVY), hdr("Conventional", CONV), hdr("Reactive", REAC)],
    [cellL("Goodput (Mbps)"), cellN("9.59"), cellN("14.68", true)],
    [cellL("Packet loss"), cellN("31.70%"), cellN("0%", true)],
    [cellL("Mean RTT (ms)"), cellN("770.79"), cellN("57.79", true)],
    [cellL("P95 RTT (ms)"), cellN("872"), cellN("258.5", true)],
    [cellL("Route changes / trial"), cellN("0", true), cellN("15")],
    [cellL("Flow mods / trial"), cellN("0", true), cellN("180")],
  ], { x: lx + 0.25, y: py + 1.28, w: pw - 0.5, colW: [2.2, 1.7, pw - 0.5 - 3.9], rowH: 0.46, border, margin: 0.08, objectName: "measured table" });
  text(s, "Two trials per policy, seed 42, congested phase. Reactive totals: 30 route changes, 360 mid-trial flow mods.", { x: lx + 0.25, y: py + 4.6, w: pw - 0.5, h: 0.6, fontSize: 14, color: MUTED, valign: "middle" });

  // ---- SIMULATED
  const rx = M + pw + 0.33;
  box(s, { x: rx, y: py, w: pw, h: ph, fill: WHITE, line: BLUE, lineW: 1.5, dash: "dash", radius: 0.03, name: "simulated panel" });
  labelBox(s, "SIMULATED — OFFLINE MODEL", { x: rx + 0.25, y: py + 0.22, w: 4.1, h: 0.48, fill: BLUE, line: null, color: WHITE, bold: true, fontSize: 18, radius: 0.05, margin: 0, name: "simulated label" });
  text(s, "Reactive vs AdaptiveFlow", { x: rx + 0.25, y: py + 0.78, w: pw - 0.5, h: 0.36, fontSize: 16, color: MUTED, valign: "middle" });
  s.addTable([
    [hdr("Metric", NAVY), hdr("Reactive", REAC), hdr("AdaptiveFlow", ADAP)],
    [cellL("Modeled loss"), cellN("15.10%"), cellN("7.75%", true)],
    [cellL("Mean route changes"), cellN("58.48"), cellN("1.87", true)],
    [cellL("Mean flow-mods"), cellN("702"), cellN("22", true)],
  ], { x: rx + 0.25, y: py + 1.28, w: pw - 0.5, colW: [2.3, 1.3, pw - 0.5 - 3.6], rowH: 0.52, border, margin: 0.08, objectName: "simulated table" });
  box(s, { x: rx + 0.25, y: py + 3.6, w: pw - 0.5, h: 1.0, fill: ADAP_TINT, line: null, name: "callout" });
  text(s, "96.8%", { x: rx + 0.45, y: py + 3.6, w: 2.05, h: 1.0, fontSize: 40, bold: true, color: ADAP, valign: "middle" });
  text(s, "fewer modeled route changes", { x: rx + 2.55, y: py + 3.6, w: pw - 3.0, h: 1.0, fontSize: 20, bold: true, color: NAVY, valign: "middle" });
  text(s, "Four topologies, six workloads, 30 seeds per case. Synthetic demand; not measurements.", { x: rx + 0.25, y: py + 4.7, w: pw - 0.5, h: 0.6, fontSize: 14, color: MUTED, valign: "middle" });
}

// =============================================================== slide 9
{
  const s = newSlide(8);
  const items = [
    ["Reactive routing improved measured performance.", REAC],
    ["Frequent route switching introduces instability.", REAC],
    ["AdaptiveFlow shows promising reductions in modeled routing churn.", ADAP],
    ["Stability mechanisms contributed more than forecasting in the simulation study.", ADAP],
    ["Live AdaptiveFlow validation remains future work.", NAVY],
    ["Model accuracy and topology diversity remain limitations.", NAVY],
  ];
  const rh = 0.86;
  items.forEach(([t, color], i) => {
    const y = 1.5 + i * rh;
    s.addShape(pres.ShapeType.ellipse, { x: M, y: y + 0.24, w: 0.24, h: 0.24, fill: { color }, line: { type: "none" }, objectName: `dot ${i + 1}` });
    text(s, t, { x: M + 0.5, y, w: 6.6, h: 0.72, fontSize: 20, color: NAVY, valign: "middle" });
  });
  box(s, { x: 8.2, y: 1.5, w: W - M - 8.2, h: 5.2, fill: NAVY, line: null, name: "takeaway card" });
  text(s, "Takeaway", { x: 8.6, y: 1.9, w: 3.7, h: 0.4, fontSize: 18, bold: true, color: "9FD8D2" });
  text(s, "Efficient routing is about knowing both where to send traffic and when to avoid changing its path.", {
    x: 8.6, y: 2.45, w: 3.75, h: 3.9, fontSize: 28, bold: true, color: WHITE, valign: "top",
  });
}

// =============================================================== slide 10
{
  const s = newSlide(9);
  const refs = [
    "N. McKeown et al., “OpenFlow: Enabling Innovation in Campus Networks,” ACM SIGCOMM CCR, 2008.",
    "M. Al-Fares et al., “Hedera: Dynamic Flow Scheduling for Data Center Networks,” USENIX NSDI, 2010.",
    "B. Lantz, B. Heller, and N. McKeown, “A Network in a Laptop: Rapid Prototyping for Software-Defined Networks,” ACM HotNets, 2010.",
    "S. Jain et al., “B4: Experience with a Globally Deployed Software Defined WAN,” ACM SIGCOMM, 2013.",
    "C. Y. Hong et al., “Achieving High Utilization with Software-Driven WAN,” ACM SIGCOMM, 2013.",
  ];
  const rh = 1.0;
  refs.forEach((r, i) => {
    const y = 1.55 + i * rh;
    text(s, `[${i + 1}]`, { x: M, y, w: 0.7, h: 0.8, fontSize: 20, bold: true, color: BLUE });
    text(s, r, { x: M + 0.8, y, w: CW - 0.8, h: 0.8, fontSize: 20, color: NAVY });
  });
}

// ------------------------------------------------------------- write out
function notesMarkdown() {
  const secs = (t) => { const [m, x] = t.split(":").map(Number); return m * 60 + x; };
  const total = SLIDES.reduce((a, sl) => a + secs(sl.time), 0);
  const fmt = (n) => `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
  let md = "# AdaptiveFlow: speaker notes\n\n";
  md += `Total planned time: **${fmt(total)}** (target 10–15 minutes). `;
  md += "These notes are also embedded in `AdaptiveFlow.pptx` as speaker notes. Generated by `assets/build_deck.js`.\n\n";
  md += "Ground rules while presenting: measured Mininet results cover Conventional and Reactive only. ";
  md += "AdaptiveFlow results are simulated on synthetic demand (offline model), not measurements, and AdaptiveFlow has not been run live.\n\n";
  md += "| Slide | Title | Time | Running total |\n|---:|---|---:|---:|\n";
  let run = 0;
  SLIDES.forEach((sl, i) => { run += secs(sl.time); md += `| ${i + 1} | ${sl.title} | ${sl.time} | ${fmt(run)} |\n`; });
  md += "\n";
  SLIDES.forEach((sl, i) => { md += `## Slide ${i + 1}: ${sl.title} (${sl.time})\n\n${sl.notes}\n\n`; });
  return md;
}

(async () => {
  const out = path.join(OUT_DIR, "AdaptiveFlow.pptx");
  await pres.writeFile({ fileName: out });
  // pptxgenjs writes empty folder entries into the package; some cloud
  // services refuse such files, so rewrite the zip without them.
  const JSZip = require("jszip");
  const zip = await JSZip.loadAsync(fs.readFileSync(out));
  Object.keys(zip.files).filter((n) => zip.files[n].dir).forEach((n) => { delete zip.files[n]; }); // zip.remove() would also drop the folder's files
  fs.writeFileSync(out, await zip.generateAsync({ type: "nodebuffer", compression: "DEFLATE", mimeType: "application/vnd.openxmlformats-officedocument.presentationml.presentation" }));
  fs.writeFileSync(path.join(OUT_DIR, "speaker-notes.md"), notesMarkdown());
  console.log("wrote", out);
})();
