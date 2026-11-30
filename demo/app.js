/* MapleLeaf M-Demo — browser replay dashboard (vanilla JS, no dependencies).
 *
 * Loads demo/data/replay.json (path overridable with ?data=...), exported by
 * demo/export_replay.py from the recorded trial artifacts.  Every number on
 * screen comes from that file; nothing is invented here.  If the bundle has
 * "fixture": true an unmissable watermark is shown on every scene.
 *
 * The whole sequence is driven by ONE deterministic clock (state.t seconds,
 * 0..TOTAL): every scene is a pure function of t, so pause/resume/restart and
 * the ?t=<seconds> seek used by the screenshot tests are exact.
 */

"use strict";

/* ---------------------------------------------------------------- constants */

const STAGE_W = 1920, STAGE_H = 1080;

const SCENES = [
  { key: "topology",    label: "Topology",     dur: 10, title: "The diamond topology" },
  { key: "conventional", label: "Conventional", dur: 15, title: "Conventional routing" },
  { key: "reactive",    label: "Reactive",     dur: 20, title: "Reactive routing" },
  { key: "comparison",  label: "Performance",  dur: 15, title: "Measured comparison" },
  { key: "simulation",  label: "Simulation",   dur: 15, title: "AdaptiveFlow simulation" },
  { key: "takeaway",    label: "Takeaway",     dur: 5,  title: "Takeaway" },
];
for (let i = 0, acc = 0; i < SCENES.length; i += 1) { SCENES[i].start = acc; acc += SCENES[i].dur; }
const TOTAL = SCENES[SCENES.length - 1].start + SCENES[SCENES.length - 1].dur;

const POLICY_CONV = "conventional-shortest-path";
const POLICY_REACTIVE = "reactive-congestion-v1";
const POLICY_LABEL = { [POLICY_CONV]: "Conventional", [POLICY_REACTIVE]: "Reactive" };

const PHASE_LABEL = { uncongested: "Uncongested", congested: "Congested" };

const C = {
  conv: "#4da3ff", react: "#ff9440", teal: "#2bd9c8", amber: "#ffc24b",
  good: "#55e06f", bad: "#ff6b5e", text: "#eaf2ff", muted: "#9fb3ce", dim: "#64789a",
  grid: "rgba(157,190,236,0.14)",
  // route colours are deliberately NOT the policy colours
  routeDef: "#dbe4f3", routeAlt: "#b48cff",
};

/* ---------------------------------------------------------------- dom utils */

function el(tag, cls, html) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (html !== undefined) node.innerHTML = html;
  return node;
}
function svgEl(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const key in attrs || {}) node.setAttribute(key, attrs[key]);
  return node;
}
function clamp01(x) { return Math.max(0, Math.min(1, x)); }
function easeOut(x) { x = clamp01(x); return 1 - Math.pow(1 - x, 3); }
function fmt(v, digits) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return Number(v).toFixed(digits);
}
function fmtMs(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}
function fade(node, t, t0, dur) {
  node.style.opacity = String(clamp01((t - t0) / (dur === undefined ? 0.55 : dur)));
}
function pop(node, t, t0, dur) {
  const p = easeOut((t - t0) / (dur || 0.5));
  node.style.opacity = String(clamp01(p));
  node.style.transform = `scale(${(0.86 + 0.14 * clamp01(p)).toFixed(3)})`;
}
function capLabel(bps) {
  const mbit = bps / 1e6;
  return `${mbit >= 10 ? Math.round(mbit) : mbit} Mbit/s`;
}
function routeText(route) {
  return route.join(" \u2013 ");
}

/* -------------------------------------------------------------------- state */

const state = {
  data: null,
  t: 0,
  playing: false,
  started: false,
  finished: false,
  record: false,
  sceneIndex: -1,
};

/* ------------------------------------------------------------------ queries */

const D = () => state.data;
const trialsOf = (policy) => D().trials.filter((t) => t.policy_id === policy);
const convTrials = () => trialsOf(POLICY_CONV);
const reactTrials = () => trialsOf(POLICY_REACTIVE);
const allRunIds = () => {
  const cs = D().conventional_summary;
  const replayed = D().trials.map((t) => t.run_id);
  return cs ? [...cs.run_ids, ...replayed.filter((id) => !cs.run_ids.includes(id))] : replayed;
};
function phaseAt(trial, time) {
  for (const w of trial.phase_windows) {
    if (time >= w.start_s && time < w.end_s) return w;
  }
  return null;
}

/* ------------------------------------------------------------------ topology */

const TOPO_POS = { h1: [150, 380], s1: [500, 380], s2: [850, 195], s3: [850, 565], s4: [1200, 380], h2: [1420, 380] };
const TOPO_VIEW = "0 0 1500 760";
const linkId = (a, b) => [a, b].sort().join("-");

function buildTopology(svg, opts) {
  const topo = D().topology;
  const mini = !!(opts && opts.mini);
  svg.setAttribute("viewBox", TOPO_VIEW);
  const layers = {
    links: svgEl("g", {}),
    routes: svgEl("g", {}),
    nodes: svgEl("g", {}),
    tags: svgEl("g", {}),
  };
  svg.append(layers.links, layers.routes, layers.nodes, layers.tags);

  const linkEls = {};       // linkId -> {base, group}
  const nodeEls = {};       // id -> group
  const routeFlows = { default: [], alternate: [] };  // flowing overlay lines
  const routeLinkSets = { default: new Set(), alternate: new Set() };

  const defRoute = topo.default_route;
  const altRoute = topo.alternate_route;
  const routes = { default: defRoute, alternate: altRoute };
  for (const name of ["default", "alternate"]) {
    const route = routes[name];
    if (!route) continue;
    for (let i = 0; i + 1 < route.length; i += 1) routeLinkSets[name].add(linkId(route[i], route[i + 1]));
  }

  // links
  for (const link of topo.graph.links) {
    const [a, b] = link.endpoints;
    const id = linkId(a, b);
    const [x1, y1] = TOPO_POS[a], [x2, y2] = TOPO_POS[b];
    const isBottleneck = id === topo.bottleneck_link_id;
    const group = svgEl("g", {});
    const base = svgEl("line", {
      x1, y1, x2, y2,
      stroke: isBottleneck ? "rgba(255,194,75,0.55)" : "rgba(157,190,236,0.30)",
      "stroke-width": isBottleneck ? 7 : 5,
      "stroke-linecap": "round",
    });
    group.append(base);
    layers.links.append(group);
    linkEls[id] = { base, group, isBottleneck };

    if (!mini) {
      const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
      const cap = svgEl("text", {
        x: mx, y: my - 14, "text-anchor": "middle",
        class: "topo-link-cap", fill: isBottleneck ? C.amber : undefined,
      });
      cap.textContent = capLabel(link.capacity_bps);
      group.append(cap);
    } else if (isBottleneck) {
      const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
      const cap = svgEl("text", {
        x: mx, y: my - 12, "text-anchor": "middle",
        class: "topo-link-cap", fill: C.amber,
      });
      cap.textContent = capLabel(link.capacity_bps);
      group.append(cap);
    }
  }

  // nodes
  for (const node of topo.graph.nodes) {
    const [x, y] = TOPO_POS[node.id];
    const group = svgEl("g", {});
    if (node.kind === "host") {
      group.append(svgEl("rect", {
        x: x - 44, y: y - 30, width: 88, height: 60, rx: 12,
        fill: "#122c4d", stroke: "rgba(157,190,236,0.45)", "stroke-width": 2.5,
      }));
    } else {
      group.append(svgEl("circle", {
        cx: x, cy: y, r: 34, fill: "#0f2742",
        stroke: "rgba(157,190,236,0.45)", "stroke-width": 2.5,
      }));
    }
    const label = svgEl("text", { x, y: y + 8, "text-anchor": "middle", class: "topo-node-label" });
    label.textContent = node.id;
    group.append(label);
    if (!mini) {
      const kind = svgEl("text", { x, y: y + 66, "text-anchor": "middle", class: "topo-node-kind" });
      kind.textContent = node.kind.toUpperCase();
      group.append(kind);
    }
    layers.nodes.append(group);
    nodeEls[node.id] = group;
  }

  // bottleneck emphasis ring: painted first so route lines stay visible on it
  let bottleneckRing = null;
  if (!mini) {
    const [x1, y1] = TOPO_POS.s2, [x2, y2] = TOPO_POS.s4;
    bottleneckRing = svgEl("line", {
      x1, y1, x2, y2, stroke: C.amber, "stroke-width": 22,
      "stroke-linecap": "round", opacity: 0,
    });
    layers.routes.append(bottleneckRing);
  }

  // route overlays: soft halo + solid core line + flowing white dashes.
  // The alternate route is drawn in a parallel lane (perpendicular offset)
  // so both routes stay visible where they share links.
  const LANE_OFFSET = { default: 0, alternate: 11 };
  for (const name of ["default", "alternate"]) {
    const route = routes[name];
    if (!route) continue;
    const color = name === "default" ? C.routeDef : C.routeAlt;
    for (let i = 0; i + 1 < route.length; i += 1) {
      const id = linkId(route[i], route[i + 1]);
      const [ax, ay] = TOPO_POS[route[i]], [bx, by] = TOPO_POS[route[i + 1]];
      const dx = bx - ax, dy = by - ay;
      const len = Math.hypot(dx, dy) || 1;
      const ox = (-dy / len) * LANE_OFFSET[name];
      const oy = (dx / len) * LANE_OFFSET[name];
      const x1 = ax + ox, y1 = ay + oy, x2 = bx + ox, y2 = by + oy;
      const glow = svgEl("line", {
        x1, y1, x2, y2, stroke: color, "stroke-width": 16,
        "stroke-linecap": "round", opacity: 0,
        style: "transition: opacity 0.45s ease",
      });
      const core = svgEl("line", {
        x1, y1, x2, y2, stroke: color, "stroke-width": 6.5,
        "stroke-linecap": "round", opacity: 0,
        style: "transition: opacity 0.45s ease",
      });
      const flow = svgEl("line", {
        x1, y1, x2, y2, stroke: "#ffffff", "stroke-width": 4,
        "stroke-linecap": "round", "stroke-dasharray": "14 30",
        opacity: 0, style: "transition: opacity 0.45s ease",
      });
      layers.routes.append(glow, core, flow);
      routeFlows[name].push({ glow, core, flow, linkId: id });
    }
  }

  // route name tags
  let tags = {};
  if (!mini) {
    const mk = (x, y, text, color, anchor) => {
      const t1 = svgEl("text", { x, y, "text-anchor": anchor || "middle", class: "topo-route-tag", fill: color, opacity: 0 });
      t1.textContent = text;
      layers.tags.append(t1);
      return t1;
    };
    tags = {
      def: mk(850, 132, "default route (via s2)", C.routeDef),
      alt: mk(850, 690, "alternate route (via s3)", C.routeAlt),
      bn: mk(1080, 226, "10 Mbit/s bottleneck", C.amber, "start"),
    };
  }

  return {
    svg,
    linkEls,
    nodeEls,
    tags,
    mini,
    showRoute(name, visible, flowing) {
      for (const piece of routeFlows[name]) {
        piece.glow.setAttribute("opacity", visible ? "0.32" : "0");
        piece.core.setAttribute("opacity", visible ? "0.95" : "0");
        piece.flow.setAttribute("opacity", flowing ? "0.95" : "0");
      }
      if (tags[name === "default" ? "def" : "alt"]) {
        tags[name === "default" ? "def" : "alt"].setAttribute("opacity", visible ? "1" : "0");
      }
    },
    emphasizeBottleneck(amount) {  // 0..1
      if (bottleneckRing) bottleneckRing.setAttribute("opacity", String(0.42 * amount));
      if (tags.bn) {
        tags.bn.setAttribute("opacity", String(amount));
        tags.bn.setAttribute("y", String(226 + Math.sin(amount * 6.283) * 2));
      }
    },
    revealNode(id, opacityVal) { if (nodeEls[id]) nodeEls[id].style.opacity = String(opacityVal); },
    revealLink(id, opacityVal) { if (linkEls[id]) linkEls[id].group.style.opacity = String(opacityVal); },
    tick(t) {
      const offset = -((t * 44) % 44);
      for (const name of ["default", "alternate"]) {
        for (const piece of routeFlows[name]) piece.flow.setAttribute("stroke-dashoffset", String(offset));
      }
    },
    flashLink(id, amount) {
      let entry = linkEls[id];
      if (!entry && id && id.includes("-")) entry = linkEls[linkId(...id.split("-"))];
      if (!entry) return;
      entry.base.setAttribute("stroke", amount > 0 ? C.amber : (entry.isBottleneck ? "rgba(255,194,75,0.55)" : "rgba(157,190,236,0.30)"));
      entry.base.setAttribute("stroke-width", String((entry.isBottleneck ? 7 : 5) + 7 * amount));
    },
  };
}

/* ------------------------------------------------------------ chart frame */

/* Draws the static frame of a utilization chart and returns scale helpers. */
function chartFrame(svg, opts) {
  const { width, height, dur, phases, ymax, thresholds } = opts;
  const L = opts.left === undefined ? 66 : opts.left, R = opts.right === undefined ? 14 : opts.right;
  const T = opts.top === undefined ? 40 : opts.top, B = opts.bottom === undefined ? 46 : opts.bottom;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  const X = (t) => L + (t / dur) * (width - L - R);
  const Y = (v) => height - B - (v / ymax) * (height - T - B);

  // phase bands + labels
  for (const w of phases) {
    const band = svgEl("rect", {
      x: X(w.start_s), y: T, width: X(w.end_s) - X(w.start_s), height: height - T - B,
      fill: w.phase_id === "congested" ? "rgba(255,194,75,0.07)" : "rgba(157,190,236,0.055)",
    });
    svg.append(band);
    const label = svgEl("text", {
      x: (X(w.start_s) + X(w.end_s)) / 2, y: T - 12, "text-anchor": "middle",
      class: "axis-note",
    });
    label.textContent = `${PHASE_LABEL[w.phase_id] || w.phase_id} ${Math.round(w.start_s)}\u2013${Math.round(w.end_s)} s`;
    svg.append(label);
  }

  // y grid + labels
  const ySteps = opts.ySteps || [0, 0.25, 0.5, 0.75, 1.0];
  for (const v of ySteps) {
    if (v > ymax) continue;
    svg.append(svgEl("line", { x1: L, y1: Y(v), x2: width - R, y2: Y(v), stroke: C.grid, "stroke-width": 1 }));
    const label = svgEl("text", { x: L - 10, y: Y(v) + 7, "text-anchor": "end", class: "axis-note" });
    label.textContent = v.toFixed(2).replace(/0$/, "");
    svg.append(label);
  }
  // capacity line at 1.0
  if (ymax >= 1.0) {
    svg.append(svgEl("line", {
      x1: L, y1: Y(1.0), x2: width - R, y2: Y(1.0),
      stroke: "rgba(255,255,255,0.5)", "stroke-width": 1.6, "stroke-dasharray": "7 7",
    }));
    const cap = svgEl("text", { x: width - R - 4, y: Y(1.0) - 8, "text-anchor": "end", class: "axis-note", fill: "rgba(255,255,255,0.65)" });
    cap.textContent = "capacity 1.00";
    svg.append(cap);
  }
  // thresholds (reactive)
  for (const th of thresholds || []) {
    svg.append(svgEl("line", {
      x1: L, y1: Y(th.value), x2: width - R, y2: Y(th.value),
      stroke: th.value === 0.8 ? "rgba(255,150,80,0.75)" : "rgba(150,200,255,0.6)",
      "stroke-width": 1.4, "stroke-dasharray": th.value === 0.8 ? "9 7" : "2 6",
    }));
    const label = svgEl("text", { x: L + 6, y: Y(th.value) - 6, class: "axis-note", fill: th.value === 0.8 ? "rgba(255,150,80,0.9)" : "rgba(150,200,255,0.8)" });
    label.textContent = th.label;
    svg.append(label);
  }
  // x labels
  if (opts.xLabels !== false) {
    const xEvery = opts.xEvery || 10;
    for (let t = 0; t <= dur + 0.001; t += xEvery) {
      const label = svgEl("text", { x: X(t), y: height - B + 26, "text-anchor": "middle", class: "axis-note" });
      label.textContent = `${t}s`;
      svg.append(label);
    }
  }
  return { X, Y, L, R, T, B };
}

/* Trace polyline that grows with the replay clock. */
function growingTrace(svg, frame, series, opts) {
  const line = svgEl("polyline", {
    fill: "none", stroke: opts.color,
    "stroke-width": opts.width || 4,
    "stroke-linejoin": "round", "stroke-linecap": "round",
    "stroke-dasharray": opts.dashed || "none",
    opacity: opts.opacity === undefined ? 1 : opts.opacity,
  });
  svg.append(line);
  const cursor = svgEl("line", {
    y1: frame.T, y2: frame.Y(0), stroke: "rgba(255,255,255,0.55)", "stroke-width": 2,
    "stroke-dasharray": "3 5", opacity: 0.9,
  });
  svg.append(cursor);
  const dot = svgEl("circle", { r: opts.dotR || 7, fill: opts.color, opacity: 0.95 });
  svg.append(dot);

  function update(nowT) {
    const ts = series.t, vs = series.v;
    if (!ts.length) { line.setAttribute("points", ""); cursor.setAttribute("opacity", "0"); dot.setAttribute("opacity", "0"); return; }
    const points = [];
    for (let i = 0; i < ts.length; i += 1) {
      if (ts[i] <= nowT) points.push(`${frame.X(ts[i]).toFixed(1)},${frame.Y(vs[i]).toFixed(1)}`);
      else break;
    }
    // interpolated head sample exactly at nowT
    let hi = ts.findIndex((t) => t > nowT);
    if (hi > 0) {
      const t0 = ts[hi - 1], t1 = ts[hi];
      const frac = t1 === t0 ? 0 : (nowT - t0) / (t1 - t0);
      const v = vs[hi - 1] + frac * (vs[hi] - vs[hi - 1]);
      points.push(`${frame.X(nowT).toFixed(1)},${frame.Y(v).toFixed(1)}`);
    } else if (hi === -1 && ts.length && nowT >= ts[ts.length - 1]) {
      points.push(`${frame.X(ts[ts.length - 1]).toFixed(1)},${frame.Y(vs[ts.length - 1]).toFixed(1)}`);
    }
    line.setAttribute("points", points.join(" "));
    const headY = points.length ? Number(points[points.length - 1].split(",")[1]) : frame.Y(0);
    cursor.setAttribute("x1", frame.X(nowT)); cursor.setAttribute("x2", frame.X(nowT));
    cursor.setAttribute("opacity", nowT >= (series.t[0] || 0) ? "0.9" : "0");
    dot.setAttribute("cx", frame.X(nowT)); dot.setAttribute("cy", headY);
    dot.setAttribute("opacity", points.length ? "0.95" : "0");
  }
  return { update };
}

/* ------------------------------------------------------------------ scenes */

const BUILDERS = {};

function sceneHead(kicker, title, subtitle, badges) {
  const head = el("div", "scene-head");
  const left = el("div");
  left.append(el("div", "scene-kicker", kicker));
  left.append(el("div", "scene-title", title));
  if (subtitle) left.append(el("div", "scene-subtitle", subtitle));
  head.append(left);
  const right = el("div", "badges");
  for (const b of badges || []) right.append(el("div", `badge ${b.cls || ""}`, b.text));
  head.append(right);
  return head;
}

/* -- Scene 1: topology ----------------------------------------------------- */

BUILDERS.topology = function buildTopologyScene(root) {
  const topo = D().topology;
  const inner = el("div", "scene-inner");
  const head = sceneHead(
    "Scene 1 \u00b7 Recorded experiments, replayed",
    "The diamond topology",
    "Two disjoint paths through four OpenFlow switches \u2014 and one narrow link shared by the default path",
    [{ text: `TOPOLOGY SCENARIO \u2014 scenarios/diamond-v1.json (sha-verified at export)`, cls: "topo" }],
  );
  inner.append(head);

  const body = el("div");
  body.style.cssText = "display:flex; gap:44px; margin-top:24px; align-items:flex-start;";
  const svgBox = el("div");
  svgBox.style.cssText = "flex: 0 0 1120px;";
  const svg = svgEl("svg", { width: "1120", height: "566" });
  svgBox.append(svg);
  body.append(svgBox);

  const panel = el("div", "panel");
  panel.style.cssText = "flex: 1 1 auto; padding: 34px 36px; display:flex; flex-direction:column; gap:30px;";
  const facts = [
    "Six emulated nodes \u2014 two hosts (h1, h2) and four OpenFlow switches (s1\u2013s4)",
    `Default route: ${routeText(topo.default_route)} \u2014 the static shortest path`,
    `Alternate route: ${topo.alternate_route ? routeText(topo.alternate_route) : "\u2014"} \u2014 same length, idle capacity`,
    "One bottleneck: the s2\u2013s4 link carries 10 Mbit/s \u2014 one tenth of every other link",
  ].map((text) => {
    const row = el("div", "reveal");
    row.style.cssText = "display:flex; gap:18px; align-items:flex-start; font-size:27px; line-height:1.4; color:var(--text);";
    const dot = el("span");
    dot.style.cssText = "flex: 0 0 auto; width:14px; height:14px; border-radius:50%; background:var(--teal); margin-top:12px;";
    row.append(dot, el("span", undefined, text));
    panel.append(row);
    return row;
  });
  const note = el("div", "reveal");
  note.style.cssText = "font-size:21px; color:var(--dim); margin-top:6px;";
  note.textContent = "Workload (recorded trials): UDP flows f1\u2013f4 \u2014 light load 10\u201330 s, heavy load 40\u201360 s.";
  panel.append(note);
  body.append(panel);
  inner.append(body);
  root.append(inner);

  const topoArt = buildTopology(svg, {});
  const nodeOrder = [["h1", 0.4], ["h2", 0.6], ["s1", 0.95], ["s4", 0.95], ["s2", 1.35], ["s3", 1.35]];
  const linkOrder = [
    [linkId("h1", "s1"), 0.95], [linkId("h2", "s4"), 0.95],
    [linkId("s1", "s2"), 1.35], [linkId("s1", "s3"), 1.35],
    [linkId("s2", "s4"), 1.7], [linkId("s3", "s4"), 1.7],
  ];
  const factTimes = [1.9, 3.4, 5.9, 8.15];

  return function render(lt) {
    fade(root.querySelector(".scene-kicker"), lt, 0, 0.35);
    fade(root.querySelector(".scene-title"), lt, 0.1, 0.45);
    fade(root.querySelector(".scene-subtitle"), lt, 0.35, 0.5);
    fade(root.querySelector(".badge"), lt, 0.55, 0.4);
    for (const [id, t0] of nodeOrder) topoArt.revealNode(id, clamp01((lt - t0) / 0.5));
    for (const [id, t0] of linkOrder) topoArt.revealLink(id, clamp01((lt - t0) / 0.5));
    topoArt.showRoute("default", lt >= 3.2, lt >= 3.2 && lt < 9.4);
    topoArt.showRoute("alternate", lt >= 5.8, lt >= 5.8 && lt < 9.4);
    const bn = clamp01((lt - 8.0) / 0.6);
    topoArt.emphasizeBottleneck(bn * (0.85 + 0.15 * Math.sin(lt * 5.0)));
    for (let i = 0; i < facts.length; i += 1) fade(facts[i], lt, factTimes[i], 0.55);
    fade(note, lt, 8.6, 0.55);
    topoArt.tick(lt);
  };
};

/* -- Scene 2: conventional replay ------------------------------------------ */

/* Scene 2, summary variant: used when the bundle carries the conventional
   results from comparison_data.json instead of conventional run directories.
   Shows only what was recorded: per-phase aggregates per trial, per-trial
   route/decision/flow-mod counts, and the measured M3.3 figure.  There is no
   conventional time series in that source, so none is drawn or invented. */
function buildConventionalSummaryScene(root) {
  const cs = D().conventional_summary;
  const ref = reactTrials()[0];  // same workload: phase windows for labels only
  const windows = Object.fromEntries(ref.phase_windows.map((w) => [w.phase_id, w]));
  const runIds = cs.run_ids;

  const inner = el("div", "scene-inner");
  const head = sceneHead(
    "Scene 2 · Conventional routing — recorded results",
    "Static shortest path never moves",
    `Recorded Mininet trials ${runIds.join(" and ")} — per-phase results from comparison_data.json ` +
      "(conventional time series not in the supplied archives)",
    [{ text: `RECORDED MININET RESULTS — ${runIds.join(", ")}`, cls: "recorded" }],
  );
  inner.append(head);

  const body = el("div");
  body.style.cssText = "display:flex; gap:34px; margin-top:22px;";
  const left = el("div");
  left.style.cssText = "flex: 0 0 520px; display:flex; flex-direction:column; gap:20px;";

  const topoPanel = el("div", "panel");
  topoPanel.style.cssText = "padding:18px;";
  const topoLabel = el("div", "panel-label", "Active path (never changes)");
  topoLabel.style.cssText = "margin: 2px 4px 10px;";
  const topoSvg = svgEl("svg", { width: "484", height: "245" });
  topoPanel.append(topoLabel, topoSvg);
  left.append(topoPanel);

  const phasePanel = el("div", "panel");
  phasePanel.style.cssText = "padding:24px 28px;";
  const phaseLabel = el("div", "panel-label", "Workload phase");
  const phaseValue = el("div");
  phaseValue.style.cssText = "font-size:42px; font-weight:800; margin-top:8px;";
  const offered = el("div");
  offered.style.cssText = "font-size:23px; color:var(--muted); margin-top:6px;";
  phasePanel.append(phaseLabel, phaseValue, offered);
  left.append(phasePanel);

  const countPanel = el("div", "panel");
  countPanel.style.cssText = "padding:20px 28px;";
  countPanel.dataset.role = "conventional-counts";
  const perTrial = (key) => cs.trials.map((t) => key(t)).join(" · ");
  countPanel.append(
    el("div", "panel-label", "Per trial (recorded)"),
    (() => {
      const v = el("div");
      v.style.cssText = "font-size:26px; font-weight:700; margin-top:8px; color:var(--conv); line-height:1.45;";
      v.innerHTML =
        `route changes ${perTrial((t) => t.route_change_count)}<br>` +
        `decisions ${perTrial((t) => t.decision_count)}<br>` +
        `mid-trial flow mods ${perTrial((t) => t.rule_overhead.mid_trial_installs + t.rule_overhead.mid_trial_removes)}`;
      return v;
    })(),
  );
  left.append(countPanel);

  const right = el("div");
  right.style.cssText = "flex: 1 1 auto; display:flex; flex-direction:column; gap:20px;";
  const chartPanel = el("div", "panel");
  chartPanel.style.cssText = "padding:20px 26px 14px;";
  const fig = cs.figure;
  const chartLabel = el("div", "chart-caption", fig
    ? `Measured figure (M3.3): ${fig.name} — blue: conventional, orange: reactive`
    : "Bottleneck utilization per phase — conventional trials (comparison_data.json)");
  chartLabel.style.cssText = "margin-bottom:10px;";
  chartPanel.append(chartLabel);
  let chartArt = null;
  if (fig) {
    const frame = el("div");
    frame.style.cssText = "height:452px; background:#ffffff; border-radius:10px; display:flex; align-items:center; justify-content:center; overflow:hidden;";
    const img = document.createElement("img");
    img.src = fig.src;
    img.alt = fig.caption || fig.name;
    img.dataset.role = "conventional-figure";
    img.style.cssText = "max-width:100%; max-height:100%; display:block;";
    frame.append(img);
    chartPanel.append(frame);
    chartArt = frame;
  } else {
    const svg = svgEl("svg", { width: "1216", height: "452" });
    chartPanel.append(svg);
    chartArt = svg;
    const util = (pid) => cs.phases[pid] && cs.phases[pid].bottleneck_utilization_ratio;
    const ymax = 1.2;
    const H = 380, top = 30, x0 = 120;
    const Y = (v) => top + H - (v / ymax) * H;
    for (const v of [0, 0.5, 1.0]) {
      svg.append(svgEl("line", { x1: x0, x2: 1190, y1: Y(v), y2: Y(v), stroke: v === 1 ? C.dim : "rgba(255,255,255,0.08)", "stroke-dasharray": v === 1 ? "6 6" : "" }));
      const t = svgEl("text", { x: x0 - 14, y: Y(v) + 7, "text-anchor": "end", fill: C.dim, "font-size": 20 });
      t.textContent = v.toFixed(1);
      svg.append(t);
    }
    ["uncongested", "congested"].forEach((pid, i) => {
      const u = util(pid);
      if (!u || u.mean === null) return;
      const bx = x0 + 160 + i * 520;
      svg.append(svgEl("rect", { x: bx, y: Y(u.mean), width: 260, height: Y(0) - Y(u.mean), fill: C.conv, rx: 8 }));
      u.values.forEach((v, k) => { if (v !== null) svg.append(svgEl("circle", { cx: bx + 90 + k * 80, cy: Y(v), r: 9, fill: "#fff", stroke: C.conv, "stroke-width": 3 })); });
      const t = svgEl("text", { x: bx + 130, y: Y(0) + 34, "text-anchor": "middle", fill: C.muted, "font-size": 22 });
      t.textContent = `${PHASE_LABEL[pid]} — mean ${fmt(u.mean, 2)}`;
      svg.append(t);
    });
  }
  right.append(chartPanel);

  const tiles = el("div", "tiles");
  const tileDefs = [
    { key: "goodput_mbit_s", label: "Goodput (Mbit/s)", digits: 2, color: C.conv },
    { key: "loss_pct", label: "Packet loss (%)", digits: 2, color: C.bad },
    { key: "rtt_mean_ms", label: "Mean RTT (ms)", digits: 2, color: C.amber },
  ];
  const tileEls = tileDefs.map((def) => {
    const tile = el("div", "panel tile dimmed");
    tile.append(el("div", "tile-label", def.label));
    const value = el("div", "tile-value", "—");
    value.style.color = def.color;
    value.dataset.role = "conventional-value";
    value.dataset.metric = def.key;
    const note = el("div", "tile-note", "");
    tile.append(value, note);
    tiles.append(tile);
    return { tile, value, note, def };
  });
  right.append(tiles);

  body.append(left, right);
  inner.append(body);
  root.append(inner);

  const topoArt = buildTopology(topoSvg, { mini: true });
  // Two reveal steps (no time axis is implied): uncongested, then congested.
  const steps = [{ pid: "uncongested", t0: 1.2 }, { pid: "congested", t0: 7.0 }];

  return function render(lt) {
    topoArt.showRoute("default", true, true);
    topoArt.tick(lt);
    fade(chartArt, lt, 0.4, 0.6);
    fade(countPanel, lt, 0.8, 0.5);
    const step = [...steps].reverse().find((s) => lt >= s.t0);
    if (!step) {
      phaseValue.textContent = "Recorded per-phase results";
      phaseValue.style.color = C.dim;
      offered.textContent = "comparison_data.json";
      for (const { tile, value, note } of tileEls) {
        tile.className = "panel tile dimmed"; value.textContent = "—"; note.textContent = "";
      }
      return;
    }
    const phase = cs.phases[step.pid] || {};
    const w = windows[step.pid];
    phaseValue.textContent = w ? `${PHASE_LABEL[step.pid]} (${Math.round(w.start_s)}–${Math.round(w.end_s)} s)` : PHASE_LABEL[step.pid];
    phaseValue.style.color = step.pid === "congested" ? C.amber : C.text;
    const off = phase.offered_rate_mbit_s;
    offered.textContent = off && off.mean !== null
      ? `offered load ${fmt(off.mean, 1)} Mbit/s (recorded mean)` : "offered load not recorded";
    const e = easeOut((lt - step.t0) / 0.9);
    for (const { tile, value, note, def } of tileEls) {
      const m = phase[def.key];
      tile.className = "panel tile live";
      if (!m || m.mean === null || m.mean === undefined) {
        value.textContent = "—"; note.textContent = "not recorded";
        continue;
      }
      value.textContent = e >= 1 ? fmt(m.mean, def.digits) : fmt(m.mean * e, def.digits);
      note.textContent = `mean of ${m.n} trials: ${m.values.map((v) => fmt(v, def.digits)).join(" · ")}`;
    }
  };
}

BUILDERS.conventional = function buildConventionalScene(root) {
  if (!convTrials().length && D().conventional_summary) return buildConventionalSummaryScene(root);
  const trials = convTrials();
  const focus = trials[0];
  const dim = trials[1];
  const speed = focus.trial_duration_s / SCENES[1].dur;
  const other = dim ? `, ${dim.run_id} drawn dim` : "";

  const inner = el("div", "scene-inner");
  const head = sceneHead(
    "Scene 2 \u00b7 Conventional routing \u2014 recorded trial replay",
    "Static shortest path never moves",
    `Recorded Mininet trial ${focus.run_id}${other}`,
    [
      { text: `RECORDED MININET REPLAY \u2014 ${trials.map((t) => t.run_id).join(", ")}`, cls: "recorded" },
      { text: `replayed at ${speed}\u00d7 speed`, cls: "speed" },
    ],
  );
  inner.append(head);

  const body = el("div");
  body.style.cssText = "display:flex; gap:34px; margin-top:22px;";
  const left = el("div");
  left.style.cssText = "flex: 0 0 520px; display:flex; flex-direction:column; gap:20px;";

  const topoPanel = el("div", "panel");
  topoPanel.style.cssText = "padding:18px;";
  const topoLabel = el("div", "panel-label", "Active path (never changes)");
  topoLabel.style.cssText = "margin: 2px 4px 10px;";
  const topoSvg = svgEl("svg", { width: "484", height: "245" });
  topoPanel.append(topoLabel, topoSvg);
  left.append(topoPanel);

  const phasePanel = el("div", "panel");
  phasePanel.style.cssText = "padding:24px 28px;";
  const phaseLabel = el("div", "panel-label", "Workload phase");
  const phaseValue = el("div");
  phaseValue.style.cssText = "font-size:42px; font-weight:800; margin-top:8px;";
  const offered = el("div");
  offered.style.cssText = "font-size:23px; color:var(--muted); margin-top:6px;";
  phasePanel.append(phaseLabel, phaseValue, offered);
  left.append(phasePanel);

  const routePanel = el("div", "panel");
  routePanel.style.cssText = "padding:20px 28px;";
  const routeLabel = el("div", "panel-label", "Route");
  const routeValue = el("div");
  routeValue.style.cssText = "font-size:30px; font-weight:700; margin-top:6px; color:var(--conv);";
  routePanel.append(routeLabel, routeValue);
  left.append(routePanel);

  const right = el("div");
  right.style.cssText = "flex: 1 1 auto; display:flex; flex-direction:column; gap:20px;";

  const chartPanel = el("div", "panel");
  chartPanel.style.cssText = "padding:20px 26px 14px;";
  const chartLabel = el("div", "chart-caption",
    `Bottleneck utilization \u2014 link ${focus.bottleneck_link_id} (recorded counters)`);
  chartLabel.style.cssText = "margin-bottom:8px;";
  const ymax = Math.max(1.2, ...focus.util_v, ...(dim ? dim.util_v : []), 0) * 1.0;
  const chartSvg = svgEl("svg", { width: "1216", height: "452" });
  chartPanel.append(chartLabel, chartSvg);
  right.append(chartPanel);

  const tiles = el("div", "tiles");
  const tileDefs = [
    { key: "goodput", label: "Goodput (Mbit/s)", digits: 2, color: C.conv },
    { key: "loss", label: "Packet loss (%)", digits: 2, color: C.bad },
    { key: "rtt", label: "Mean RTT (ms)", digits: 2, color: C.amber },
  ];
  const tileEls = tileDefs.map((def) => {
    const tile = el("div", "panel tile dimmed");
    tile.append(el("div", "tile-label", def.label));
    const value = el("div", "tile-value", "\u2014");
    value.style.color = def.color;
    const note = el("div", "tile-note", "no workload phase");
    tile.append(value, note);
    tiles.append(tile);
    return { tile, value, note, def };
  });
  right.append(tiles);

  body.append(left, right);
  inner.append(body);
  root.append(inner);

  const topoArt = buildTopology(topoSvg, { mini: true });
  const frame = chartFrame(chartSvg, {
    width: 1216, height: 452, dur: focus.trial_duration_s,
    phases: focus.phase_windows, ymax, ySteps: [0, 0.25, 0.5, 0.75, 1.0],
  });
  const traces = [growingTrace(chartSvg, frame,
    { t: focus.util_t, v: focus.util_v }, { color: C.conv, width: 4.5 })];
  if (dim) {
    traces.unshift(growingTrace(chartSvg, frame,
      { t: dim.util_t, v: dim.util_v }, { color: C.conv, width: 2.5, dashed: "2 9", opacity: 0.45 }));
  }

  function metricFor(phase) {
    if (!phase) return null;
    const p = focus.phases[phase.phase_id];
    if (!p) return null;
    return {
      goodput: p.goodput_mbit_s, loss: p.loss_pct, rtt: p.rtt_avg_ms,
      offered: p.offered_rate_bps / 1e6,
    };
  }

  return function render(lt) {
    const trialTime = Math.min(focus.trial_duration_s, lt * speed);
    topoArt.showRoute("default", true, true);
    topoArt.tick(lt);
    routeValue.textContent = routeText(focus.expected_route);

    for (const trace of traces) trace.update(trialTime);

    const phase = phaseAt(focus, trialTime);
    const m = metricFor(phase);
    if (phase && m) {
      phaseValue.textContent = `${PHASE_LABEL[phase.phase_id]} (${Math.round(phase.start_s)}\u2013${Math.round(phase.end_s)} s)`;
      phaseValue.style.color = phase.phase_id === "congested" ? C.amber : C.text;
      offered.textContent = `offered load ${m.offered.toFixed(1)} Mbit/s over flows f1\u2013f4`;
      const p = clamp01((trialTime - phase.start_s) / (0.9 * speed));
      const e = easeOut(p);
      for (const { value, note, def, tile } of tileEls) {
        tile.className = "panel tile live";
        const raw = m[def.key];
        value.textContent = raw === null || raw === undefined ? "\u2014" : fmt(raw * e, def.digits);
        note.textContent = `recorded ${PHASE_LABEL[phase.phase_id].toLowerCase()} phase aggregate`;
      }
    } else {
      let label = "Ramp-in";
      if (trialTime >= 30 && trialTime < 40) label = "Between phases";
      else if (trialTime >= focus.trial_duration_s) label = "Trial complete";
      phaseValue.textContent = label;
      phaseValue.style.color = C.dim;
      offered.textContent = trialTime >= focus.trial_duration_s
        ? "trial finished" : "no active workload \u2014 no offered load";
      for (const { value, note, tile } of tileEls) {
        tile.className = "panel tile dimmed";
        value.textContent = "\u2014";
        note.textContent = "no active workload phase";
      }
    }
  };
};

/* -- Scene 3: reactive replay ----------------------------------------------- */

BUILDERS.reactive = function buildReactiveScene(root) {
  const trials = reactTrials();
  const focus = trials[0];
  const speed = focus.trial_duration_s / SCENES[2].dur;
  const allMax = Math.max(1.2, ...trials.flatMap((t) => t.util_v));

  const inner = el("div", "scene-inner");
  const head = sceneHead(
    "Scene 3 \u00b7 Reactive routing \u2014 recorded trial replay",
    "Congestion-aware switching \u2014 and oscillation",
    `Recorded Mininet trials ${trials.map((t) => t.run_id).join(" and ")} \u2014 the controller reacts at 0.8 / 0.5 utilization thresholds`,
    [
      { text: `RECORDED MININET REPLAY \u2014 ${trials.map((t) => t.run_id).join(", ")}`, cls: "recorded" },
      { text: `replayed at ${speed}\u00d7 speed`, cls: "speed" },
    ],
  );
  inner.append(head);

  const body = el("div");
  body.style.cssText = "display:flex; gap:32px; margin-top:20px;";
  const left = el("div");
  left.style.cssText = "flex: 0 0 500px; display:flex; flex-direction:column; gap:18px;";

  const topoPanel = el("div", "panel");
  topoPanel.style.cssText = "padding:16px;";
  const topoLabel = el("div", "panel-label", `Active path \u2014 ${focus.run_id}`);
  topoLabel.style.cssText = "margin: 0 4px 8px;";
  const topoSvg = svgEl("svg", { width: "468", height: "237" });
  topoPanel.append(topoLabel, topoSvg);
  left.append(topoPanel);

  const counterPanel = el("div", "panel");
  counterPanel.style.cssText = "padding:22px 30px;";
  const counterLabel = el("div", "panel-label", `Route changes \u2014 ${trials.length === 2 ? "both" : "all " + trials.length} reactive trials combined`);
  const counterValue = el("div");
  counterValue.style.cssText = "font-size:96px; font-weight:800; color:var(--react); font-variant-numeric:tabular-nums; margin-top:4px;";
  const counterNote = el("div");
  counterNote.style.cssText = "font-size:20px; color:var(--dim);";
  counterNote.textContent = "sum of the recorded decision logs; per-trial counts at right";
  counterPanel.append(counterLabel, counterValue, counterNote);
  left.append(counterPanel);

  const right = el("div");
  right.style.cssText = "flex: 1 1 auto; display:flex; flex-direction:column; gap:18px;";

  const LANE_SVG_H = 248;
  const laneEls = trials.map((trial, index) => {
    const lane = el("div", "panel");
    lane.style.cssText = "padding:14px 22px;";
    const row = el("div");
    row.style.cssText = "display:flex; align-items:baseline; justify-content:space-between; margin-bottom:4px;";
    const name = el("div", "chart-caption", `Trial ${index + 1} \u2014 ${trial.run_id}`);
    const counter = el("div");
    counter.style.cssText = "font-size:48px; font-weight:800; color:var(--react); font-variant-numeric:tabular-nums;";
    counter.textContent = "0";
    counter.dataset.role = "route-change-count";
    counter.dataset.runId = trial.run_id;
    row.append(name, counter);
    const svg = svgEl("svg", { width: "1236", height: String(LANE_SVG_H) });
    lane.append(row, svg);
    right.append(lane);
    return { trial, lane, counter, svg };
  });

  body.append(left, right);
  inner.append(body);
  root.append(inner);

  const topoArt = buildTopology(topoSvg, { mini: true });

  const lanes = laneEls.map(({ trial, counter, svg }) => {
    const frame = chartFrame(svg, {
      width: 1236, height: LANE_SVG_H, dur: trial.trial_duration_s,
      phases: trial.phase_windows, ymax: allMax, xLabels: false,
      thresholds: [{ value: 0.8, label: "high 0.8" }, { value: 0.5, label: "low 0.5" }],
      top: 28, bottom: 60, ySteps: [0, 0.5, 1.0],
    });
    const trace = growingTrace(svg, frame, { t: trial.util_t, v: trial.util_v },
      { color: C.react, width: 3.5, dotR: 5 });
    // route strip under the chart
    const stripY0 = 192, stripH = 30;
    const strip = svgEl("g", {});
    svg.append(strip);
    for (const seg of trial.route_segments) {
      const isDefault = seg.route.join("|") === D().topology.default_route.join("|");
      strip.append(svgEl("rect", {
        x: frame.X(seg.start_s), y: stripY0,
        width: Math.max(1, frame.X(seg.end_s) - frame.X(seg.start_s)), height: stripH,
        rx: 4, fill: isDefault ? C.routeDef : C.routeAlt,
        stroke: "rgba(255,255,255,0.14)", "stroke-width": 1,
      }));
    }
    for (const change of trial.route_changes) {
      strip.append(svgEl("line", {
        x1: frame.X(change.elapsed_s), x2: frame.X(change.elapsed_s),
        y1: stripY0 - 6, y2: stripY0 + stripH + 6,
        stroke: "#ffffff", "stroke-width": 2.5,
      }));
    }
    const stripLabel = svgEl("text", { x: frame.L, y: stripY0 + stripH + 22, class: "axis-note" });
    stripLabel.textContent = "active route \u2014 light: default via s2 \u00b7 violet: alternate via s3";
    svg.append(stripLabel);
    const nowLine = svgEl("line", {
      y1: frame.T, y2: stripY0 + stripH + 4, stroke: "rgba(255,255,255,0.75)", "stroke-width": 2.5,
    });
    svg.append(nowLine);
    return { trial, counter, trace, frame, nowLine };
  });

  let flashedLink = null;

  return function render(lt) {
    const trialTime = Math.min(focus.trial_duration_s, lt * speed);

    // focused lane drives the topology
    let activeSeg = focus.route_segments[0];
    for (const seg of focus.route_segments) {
      if (trialTime >= seg.start_s) activeSeg = seg;
    }
    const onDefault = activeSeg.route.join("|") === D().topology.default_route.join("|");
    topoArt.showRoute("default", onDefault, onDefault);
    topoArt.showRoute("alternate", !onDefault, !onDefault);
    const recent = focus.route_changes
      .filter((c) => c.elapsed_s <= trialTime)
      .reduce((m, c) => Math.max(m, c.elapsed_s), -1);
    const flashing = recent >= 0 && (trialTime - recent) / speed < 0.55;
    const flashId = flashing
      ? (focus.route_changes.find((c) => c.elapsed_s === recent) || {}).trigger_link_id : null;
    if (flashedLink !== flashId) {
      if (flashedLink) topoArt.flashLink(flashedLink, 0);
      if (flashId) topoArt.flashLink(flashId, 1);
      flashedLink = flashId;
    }
    topoArt.tick(lt);

    let totalCount = 0;
    for (const lane of lanes) {
      const count = lane.trial.route_changes.filter((c) => c.elapsed_s <= trialTime).length;
      totalCount += count;
      lane.counter.textContent = String(count);
      const lastChange = lane.trial.route_changes
        .filter((c) => c.elapsed_s <= trialTime)
        .reduce((m, c) => Math.max(m, c.elapsed_s), -1);
      const since = (lastChange < 0) ? 9 : (trialTime - lastChange) / speed;
      lane.counter.style.transform = `scale(${(1 + 0.22 * Math.max(0, 1 - since / 0.4)).toFixed(3)})`;
      lane.trace.update(trialTime);
      lane.nowLine.setAttribute("x1", lane.frame.X(trialTime));
      lane.nowLine.setAttribute("x2", lane.frame.X(trialTime));
      lane.nowLine.setAttribute("opacity", "0.8");
    }
    counterValue.textContent = String(totalCount);
  };
};

/* -- Scene 4: measured comparison ------------------------------------------- */

BUILDERS.comparison = function buildComparisonScene(root) {
  const pub = D().published.comparison;
  const verif = D().verification;

  const inner = el("div", "scene-inner");
  const head = sceneHead(
    "Scene 4 \u00b7 Measured performance \u2014 published values",
    "Congested phase: conventional vs reactive",
    `Published measured values \u2014 congested phase (40\u201360 s), ${pub.n_by_policy[POLICY_CONV]} trials per policy, ${pub.seed_text}`,
    [{ text: `RECORDED MININET TRIALS \u2014 ${allRunIds().join(", ")}`, cls: "recorded" }],
  );
  inner.append(head);

  const legend = el("div");
  legend.style.cssText = "display:flex; gap:36px; margin:14px 6px 10px; font-size:25px; font-weight:700;";
  for (const [pid, color] of [[POLICY_CONV, C.conv], [POLICY_REACTIVE, C.react]]) {
    const item = el("div", undefined, `${POLICY_LABEL[pid]}`);
    item.style.cssText = `color:${color}; display:flex; align-items:center; gap:12px;`;
    const swatch = el("span");
    swatch.style.cssText = `width:26px; height:26px; border-radius:7px; background:${color}; display:inline-block;`;
    item.prepend(swatch);
    legend.append(item);
  }
  inner.append(legend);

  const rowsBox = el("div");
  rowsBox.style.cssText = "display:flex; flex-direction:column; gap:8px;";
  const metricDefs = [
    { key: "goodput_mbit_s", label: "Goodput (Mbit/s)", digits: 2 },
    { key: "loss_pct", label: "Packet loss (%)", digits: 2 },
    { key: "rtt_mean_ms", label: "Mean RTT (ms)", digits: 2 },
    { key: "route_changes", label: "Route changes per trial", digits: 0 },
    { key: "flow_mods_mid_trial", label: "Mid-trial flow mods per trial", digits: 0 },
  ];
  const rows = metricDefs.map((def) => {
    const values = {
      [POLICY_CONV]: pub[POLICY_CONV][def.key],
      [POLICY_REACTIVE]: pub[POLICY_REACTIVE][def.key],
    };
    const max = Math.max(values[POLICY_CONV], values[POLICY_REACTIVE], 1e-9);
    const row = el("div", "reveal");
    row.style.cssText = "display:grid; grid-template-columns:430px 1fr; align-items:center; gap:24px;";
    const label = el("div");
    label.style.cssText = "font-size:28px; color:var(--muted); font-weight:600;";
    label.textContent = def.label;
    row.append(label);
    const bars = el("div");
    bars.style.cssText = "display:flex; flex-direction:column; gap:6px;";
    const barPairs = [POLICY_CONV, POLICY_REACTIVE].map((pid) => {
      const line = el("div");
      line.style.cssText = "display:flex; align-items:center; gap:20px;";
      const track = el("div");
      track.style.cssText = "flex: 0 0 900px; height:36px; border-radius:9px; background:rgba(255,255,255,0.05); position:relative; overflow:hidden;";
      const bar = el("div");
      bar.style.cssText = `height:100%; width:0%; border-radius:9px; background:${pid === POLICY_CONV ? C.conv : C.react}; box-shadow:0 0 24px ${pid === POLICY_CONV ? "rgba(77,163,255,0.35)" : "rgba(255,148,64,0.35)"};`;
      track.append(bar);
      const value = el("div");
      value.style.cssText = `font-size:44px; line-height:1.05; font-weight:800; color:${pid === POLICY_CONV ? C.conv : C.react}; font-variant-numeric:tabular-nums; min-width:230px;`;
      value.textContent = "0";
      value.dataset.role = "published-value";
      value.dataset.policy = pid;
      value.dataset.metric = def.key;
      line.append(track, value);
      bars.append(line);
      return { pid, bar, value, track };
    });
    row.append(bars);
    rowsBox.append(row);
    return { row, def, values, max, barPairs };
  });
  inner.append(rowsBox);

  const chipRow = el("div");
  chipRow.style.cssText = "display:flex; justify-content:space-between; align-items:center; gap:24px; margin-top:14px;";
  const reactPub = pub[POLICY_REACTIVE];
  const totals = el("div");
  totals.dataset.role = "published-totals";
  totals.style.cssText = "font-size:24px; color:var(--muted); white-space:nowrap;";
  totals.innerHTML = `Reactive totals, both trials combined: <b style="color:var(--react)">${fmt(reactPub.route_changes_total, 0)}</b> route changes \u00b7 <b style="color:var(--react)">${fmt(reactPub.flow_mods_mid_trial_total, 0)}</b> flow mods`;
  chipRow.append(totals);
  const chip = el("div", "verify-chip pass");
  const cells = verif.comparison || [];
  const nPass = cells.filter((c) => c.status === "PASS").length;
  if (verif.comparison_all_pass) {
    chip.textContent = `Verified: all ${cells.length} export-time checks PASS against these artifacts`;
  } else if (verif.consistency && verif.consistency_all_pass === false) {
    chip.className = "verify-chip fail";
    chip.textContent = "Check: reactive raw logs disagree with comparison_data.json \u2014 see export_replay.py output";
  } else {
    chip.className = "verify-chip fail";
    chip.textContent = `Check: ${nPass}/${cells.length} export-time checks PASS for this dataset \u2014 see export_replay.py output`;
  }
  chipRow.append(chip);
  inner.append(chipRow);
  root.append(inner);

  return function render(lt) {
    fade(root.querySelector(".scene-head"), lt, 0.05, 0.4);
    fade(legend, lt, 0.35, 0.4);
    rows.forEach((r, i) => {
      const t0 = 0.55 + i * 0.55;
      fade(r.row, lt, t0, 0.45);
      const p = easeOut((lt - t0 - 0.15) / 1.15);
      for (const pair of r.barPairs) {
        const target = r.values[pair.pid];
        const frac = target / r.max;
        pair.bar.style.width = `${(frac * 100 * p).toFixed(2)}%`;
        pair.bar.style.opacity = target === 0 ? "0.45" : "1";
        if (target === 0) pair.bar.style.width = `${Math.max(1.2, 1.2 * p)}%`;
        const shown = target * p;
        // published display format: loss reads "0" (never "0.00"), counts are integers
        if (r.def.key === "loss_pct" && target === 0) pair.value.textContent = "0";
        else if (p >= 1) pair.value.textContent = fmt(target, r.def.digits);
        else pair.value.textContent = fmt(shown, r.def.digits);
      }
    });
    fade(chipRow, lt, 3.6, 0.6);
  };
};

/* -- Scene 5: simulation ----------------------------------------------------- */

BUILDERS.simulation = function buildSimulationScene(root) {
  const pub = D().published.simulation;
  const verif = D().verification;

  const inner = el("div", "scene-inner");
  inner.style.paddingTop = "36px";

  const banner = el("div");
  banner.style.cssText = "text-align:center; font-size:40px; font-weight:900; letter-spacing:0.12em; color:#140e02; background:var(--amber); padding:16px 0; border-radius:12px;";
  banner.textContent = "SIMULATED \u2014 NOT LIVE MEASUREMENTS";
  inner.append(banner);

  const sub = el("div", "reveal");
  sub.style.cssText = "text-align:center; font-size:27px; color:var(--muted); margin-top:14px;";
  sub.textContent = pub.subtitle;
  inner.append(sub);

  const body = el("div");
  body.style.cssText = "display:flex; gap:44px; margin-top:26px; align-items:stretch;";

  const metricDefs = [
    { key: "loss_pct", label: "Modeled loss (%)", digits: 2, lower: "reactive" },
    { key: "route_changes", label: "Mean route changes", digits: 2, lower: "reactive" },
    { key: "flow_mods", label: "Mean flow modifications", digits: 0, lower: "reactive" },
  ];
  const rowsBox = el("div");
  rowsBox.style.cssText = "flex: 1 1 auto; display:flex; flex-direction:column; gap:16px; padding-top:10px;";
  const legend = el("div", "reveal");
  legend.style.cssText = "display:flex; gap:44px; font-size:24px; font-weight:700; margin-bottom:4px;";
  for (const [name, color] of [["Reactive (modeled)", C.react], ["AdaptiveFlow (modeled)", C.teal]]) {
    const item = el("div", undefined, name);
    item.style.cssText = `color:${color}; display:flex; align-items:center; gap:12px;`;
    const swatch = el("span");
    swatch.style.cssText = `width:24px; height:24px; border-radius:6px; background:${color}; display:inline-block;`;
    item.prepend(swatch);
    legend.append(item);
  }
  rowsBox.append(legend);

  const rows = metricDefs.map((def) => {
    const reactive = pub.reactive[def.key];
    const adaptive = pub.adaptiveflow[def.key];
    const max = Math.max(reactive, adaptive, 1e-9);
    const row = el("div", "reveal");
    row.style.cssText = "display:grid; grid-template-columns:420px 1fr; gap:22px; align-items:center;";
    const label = el("div");
    label.style.cssText = "font-size:26px; color:var(--muted); font-weight:600;";
    label.textContent = def.label;
    row.append(label);
    const bars = el("div");
    bars.style.cssText = "display:flex; flex-direction:column; gap:8px;";
    const barPairs = [
      { v: reactive, color: C.react, glow: "rgba(255,148,64,0.3)" },
      { v: adaptive, color: C.teal, glow: "rgba(43,217,200,0.3)" },
    ].map((pair) => {
      const line = el("div");
      line.style.cssText = "display:flex; align-items:center; gap:18px;";
      const track = el("div");
      track.style.cssText = "flex: 0 0 520px; height:44px; border-radius:9px; background:rgba(255,255,255,0.05); overflow:hidden;";
      const bar = el("div");
      bar.style.cssText = `height:100%; width:0%; border-radius:9px; background:${pair.color}; box-shadow:0 0 22px ${pair.glow};`;
      track.append(bar);
      const value = el("div");
      value.style.cssText = `font-size:48px; line-height:1.08; font-weight:800; color:${pair.color}; font-variant-numeric:tabular-nums; min-width:180px;`;
      value.textContent = "0";
      line.append(track, value);
      bars.append(line);
      return { ...pair, bar, value };
    });
    row.append(bars);
    rowsBox.append(row);
    return { row, def, barPairs, max };
  });

  const calloutCol = el("div");
  calloutCol.style.cssText = "flex: 0 0 560px; display:flex; flex-direction:column; gap:22px; justify-content:center;";
  const callout = el("div", "panel pop-in");
  callout.style.cssText = "text-align:center; padding:48px 34px; border:2px solid rgba(43,217,200,0.55); background:rgba(10,40,38,0.55);";
  // split the published highlight once: "96.8% fewer modeled route changes"
  const highlightParts = pub.highlight.match(/^(\S+)\s+(.*)$/);
  const calloutBig = el("div");
  calloutBig.style.cssText = "font-size:96px; font-weight:900; color:var(--teal); line-height:1;";
  calloutBig.textContent = highlightParts ? highlightParts[1] : pub.highlight;
  const calloutText = el("div");
  calloutText.style.cssText = "font-size:30px; font-weight:700; margin-top:14px;";
  calloutText.textContent = highlightParts ? highlightParts[2] : "";
  const calloutSub = el("div");
  calloutSub.style.cssText = "font-size:22px; color:var(--muted); margin-top:10px;";
  calloutSub.textContent = `AdaptiveFlow ${pub.adaptiveflow.route_changes} vs Reactive ${pub.reactive.route_changes} mean route changes (modeled)`;
  callout.append(calloutBig, calloutText, calloutSub);
  calloutCol.append(callout);

  const fine = el("div", "reveal");
  fine.style.cssText = "font-size:20px; color:var(--dim); line-height:1.5;";
  const studyChecked = verif.study_checked;
  const studyLine = studyChecked
    ? (verif.study_all_pass ? "M4B study numbers re-verified against study.json at export time."
      : "M4B study numbers NOT fully verified against study.json at export time \u2014 check the export log.")
    : "M4B study artifacts not available at export time \u2014 simulation numbers shown as published, not re-verified.";
  fine.textContent = ("Offline fluid-model simulation on synthetic demand \u2014 no packets, no Mininet, no live network. "
    + "Modeled baselines, not measurements of the recorded trials. " + studyLine);
  calloutCol.append(fine);

  body.append(rowsBox, calloutCol);
  inner.append(body);

  const bottomNote = el("div", "reveal");
  bottomNote.style.cssText = "position:absolute; left:54px; right:54px; bottom:96px; font-size:19px; color:var(--dim);";
  bottomNote.textContent = "Never place these modeled numbers next to the measured scene-4 values without the banner above.";
  root.append(inner, bottomNote);

  return function render(lt) {
    fade(banner, lt, 0, 0.35);
    fade(sub, lt, 0.3, 0.4);
    fade(legend, lt, 0.7, 0.4);
    rows.forEach((r, i) => {
      const t0 = 0.9 + i * 0.75;
      fade(r.row, lt, t0, 0.45);
      const p = easeOut((lt - t0 - 0.1) / 1.2);
      for (const pair of r.barPairs) {
        pair.bar.style.width = `${(pair.v / r.max * 100 * p).toFixed(2)}%`;
        pair.value.textContent = fmt(pair.v * p, r.def.digits);
      }
    });
    pop(callout, lt, 7.2, 0.7);
    fade(fine, lt, 7.8, 0.5);
    fade(bottomNote, lt, 8.1, 0.5);
  };
};

/* -- Scene 6: takeaway -------------------------------------------------------- */

BUILDERS.takeaway = function buildTakeawayScene(root) {
  const inner = el("div", "scene-inner");
  const card = el("div");
  card.style.cssText = "height:100%; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:44px; text-align:center;";
  const kicker = el("div", "reveal");
  kicker.style.cssText = "font-size:26px; letter-spacing:0.3em; color:var(--teal); font-weight:700; text-transform:uppercase;";
  kicker.textContent = "Takeaway";
  const quote = el("div");
  quote.style.cssText = "font-size:76px; font-weight:800; line-height:1.22; max-width:1560px;";
  const words = "Better routing means knowing when to change paths and when to stay.".split(" ");
  const wordEls = words.map((word) => {
    const span = el("span", "reveal");
    span.textContent = word + " ";
    quote.append(span);
    return span;
  });
  const wordmark = el("div", "reveal");
  wordmark.style.cssText = "font-size:30px; color:var(--muted); font-weight:700; letter-spacing:0.08em;";
  wordmark.innerHTML = "Maple<em style='color:var(--teal); font-style:normal'>Leaf</em> \u00b7 AdaptiveFlow";
  const meta = el("div", "reveal");
  meta.style.cssText = "font-size:20px; color:var(--dim); position:absolute; bottom:110px; left:0; right:0; text-align:center;";
  meta.textContent = `recorded trials ${allRunIds().join(", ")} \u00b7 exported ${D().exported_at} \u00b7 replay data sha-verified at export`;
  card.append(kicker, quote, wordmark);
  inner.append(card, meta);
  root.append(inner);

  return function render(lt) {
    fade(kicker, lt, 0.2, 0.4);
    wordEls.forEach((span, i) => fade(span, lt, 0.5 + i * 0.16, 0.35));
    fade(wordmark, lt, 2.6, 0.5);
    fade(meta, lt, 3.1, 0.5);
  };
};

/* ---------------------------------------------------------------- HUD & controls */

const hud = {
  fill: document.getElementById("progress-fill"),
  wrap: document.getElementById("progress-wrap"),
  time: document.getElementById("time-text"),
  sceneName: document.getElementById("scene-name"),
  play: document.getElementById("btn-play"),
  restart: document.getElementById("btn-restart"),
  fullscreen: document.getElementById("btn-fullscreen"),
  record: document.getElementById("btn-record"),
  pausedChip: document.getElementById("paused-chip"),
};

function buildProgressMarkers() {
  for (const scene of SCENES.slice(1)) {
    const marker = el("div", "progress-marker");
    marker.style.left = `${(scene.start / TOTAL) * 100}%`;
    hud.wrap.append(marker);
  }
}

function updateHud() {
  hud.fill.style.width = `${(state.t / TOTAL) * 100}%`;
  hud.time.textContent = `${fmtMs(state.t)} / ${fmtMs(TOTAL)}`;
  const scene = SCENES[state.sceneIndex];
  hud.sceneName.textContent = scene ? `${state.sceneIndex + 1}/6 \u00b7 ${scene.label}` : "";
  hud.play.textContent = state.finished ? "\u21bb Replay" : (state.playing ? "Pause" : "Play");
  hud.pausedChip.style.display = (state.started && !state.playing && !state.record && !state.finished) ? "block" : "none";
}

function setPlaying(play) {
  if (play && state.finished) { state.t = 0; state.finished = false; }
  if (play && !state.started) { begin(); return; }
  state.playing = play && state.t < TOTAL;
  updateHud();
}

function seek(t) {
  state.t = Math.max(0, Math.min(TOTAL, t));
  state.finished = state.t >= TOTAL;
  state.playing = state.playing && !state.finished;
  updateHud();
}

// Standard Fullscreen API, with the webkit-prefixed fallback that Safari
// before 16.4 needs.  Older implementations return undefined, not a Promise.
function fullscreenElement() {
  return document.fullscreenElement || document.webkitFullscreenElement || null;
}
function toggleFullscreen() {
  const root = document.documentElement;
  const call = fullscreenElement()
    ? (document.exitFullscreen || document.webkitExitFullscreen)
    : (root.requestFullscreen || root.webkitRequestFullscreen);
  if (!call) return;
  const result = call.call(fullscreenElement() ? document : root);
  if (result && typeof result.catch === "function") result.catch(() => {});
}

function setRecord(on) {
  state.record = on;
  document.body.classList.toggle("record", on);
  hud.record.textContent = `Recording mode: ${on ? "on" : "off"}`;
  hud.record.classList.toggle("on", on);
  updateHud();
}

/* ------------------------------------------------------------------ rendering */

const built = {};
const sceneNodes = {};
for (const scene of SCENES) sceneNodes[scene.key] = document.getElementById(`scene-${scene.key}`);

function activateScene(index) {
  if (state.sceneIndex === index) return;
  if (state.sceneIndex >= 0) sceneNodes[SCENES[state.sceneIndex].key].classList.remove("active");
  state.sceneIndex = index;
  if (index < 0) return;
  const scene = SCENES[index];
  const node = sceneNodes[scene.key];
  if (!built[scene.key]) {
    built[scene.key] = BUILDERS[scene.key](node);
    node.classList.add("active");  // build while visible for one clean frame
  }
  node.classList.add("active");
}

function renderFrame(t) {
  let index = SCENES.length - 1;
  for (let i = 0; i < SCENES.length; i += 1) {
    if (t < SCENES[i].start + SCENES[i].dur) { index = i; break; }
  }
  if (state.started) activateScene(index);
  if (state.sceneIndex >= 0 && built[SCENES[state.sceneIndex].key]) {
    const scene = SCENES[state.sceneIndex];
    built[scene.key](Math.max(0, t - scene.start));
  }
  updateHud();
}

let lastNow = null;
function loop(now) {
  if (lastNow !== null && state.playing) {
    const dt = Math.min(0.25, (now - lastNow) / 1000);
    state.t += dt;
    if (state.t >= TOTAL) {
      state.t = TOTAL;
      state.playing = false;
      state.finished = true;
    }
  }
  lastNow = now;
  renderFrame(state.t);
  requestAnimationFrame(loop);
}

/* -------------------------------------------------------------- start / data */

function begin() {
  state.started = true;
  document.getElementById("scene-start").classList.remove("active");
  if (state.t >= TOTAL) { state.t = 0; state.finished = false; }
  state.playing = true;
  updateHud();
}

function showError(message) {
  const screen = document.getElementById("error-screen");
  document.getElementById("error-text").innerHTML = message;
  document.getElementById("error-cmd").textContent =
    "cd ~/mapleleaf   # the MapleLeaf repo checkout\n" +
    "python3 demo/export_replay.py --artifacts artifacts --out demo/data/replay.json\n" +
    "# or, from artifact archives (macOS, see demo/MAC.md):\n" +
    "python3 demo/import_archive.py ~/Downloads/mapleleaf-artifacts.tar.gz\n" +
    "python3 demo/serve.py\n" +
    "# then open http://127.0.0.1:8000/";
  screen.classList.add("show");
}

function validateData(data) {
  if (!data || data.schema !== "mapleleaf.demo-replay-v1") {
    throw new Error("the file is not a mapleleaf.demo-replay-v1 replay bundle");
  }
  if (!Array.isArray(data.trials) || !data.trials.length) throw new Error("no trials in bundle");
  if (!data.trials.some((t) => t.policy_id === POLICY_REACTIVE)) throw new Error(`no ${POLICY_REACTIVE} trial in bundle`);
  const cs = data.conventional_summary;
  if (!data.trials.some((t) => t.policy_id === POLICY_CONV)
      && !(cs && Array.isArray(cs.run_ids) && cs.run_ids.length && cs.phases)) {
    throw new Error(`no ${POLICY_CONV} trial or conventional summary in bundle`);
  }
  if (!data.published || !data.published.comparison || !data.published.simulation) {
    throw new Error("published comparison/simulation block missing");
  }
}

function buildStartScreen() {
  const cs = D().conventional_summary;
  const nReact = reactTrials().length;
  const what = cs && !convTrials().length
    ? `${cs.run_ids.length} recorded conventional Mininet trials (per-phase results) and ${nReact} recorded reactive trials (replayed from their logs)`
    : `${D().trials.length} recorded Mininet trials of conventional and reactive routing`;
  document.getElementById("start-sub").textContent =
    `A replay of completed research: ${what}, ` +
    `then the offline AdaptiveFlow simulation \u2014 six scripted scenes, ${Math.round(TOTAL)} seconds.`;
  const meta = document.getElementById("start-meta");
  meta.textContent = `data: ${allRunIds().join(" \u00b7 ")} \u2014 ${D().dataset.seed_text} \u2014 exported ${D().exported_at}`;
  if (D().fixture) {
    meta.textContent += "  \u2014 synthetic fixture data";
  }
}

function buildWatermarkTile() {
  const svg = document.getElementById("wm-tile");
  const defs = svgEl("defs", {});
  const pattern = svgEl("pattern", {
    id: "wm-pattern", width: "760", height: "420", patternUnits: "userSpaceOnUse",
    patternTransform: "rotate(-20)",
  });
  const text = svgEl("text", {
    x: "0", y: "60",
    fill: "rgba(255,194,75,0.13)",
    "font-size": "34", "font-weight": "800", "letter-spacing": "0.08em",
  });
  text.textContent = "TEST FIXTURE DATA \u2014 NOT RESEARCH MEASUREMENTS \u00b7 ";
  pattern.append(text);
  defs.append(pattern);
  svg.append(defs);
  svg.append(svgEl("rect", { width: "1920", height: "1080", fill: "url(#wm-pattern)" }));
}

/* ------------------------------------------------------------------- events */

function installEvents() {
  document.getElementById("play-button").addEventListener("click", begin);
  hud.play.addEventListener("click", () => setPlaying(!state.playing));
  hud.restart.addEventListener("click", () => { state.t = 0; state.finished = false; state.started = true; document.getElementById("scene-start").classList.remove("active"); state.playing = true; updateHud(); });
  hud.fullscreen.addEventListener("click", toggleFullscreen);
  hud.record.addEventListener("click", () => setRecord(!state.record));
  hud.wrap.addEventListener("click", (event) => {
    const rect = hud.wrap.getBoundingClientRect();
    seek(((event.clientX - rect.left) / rect.width) * TOTAL);
  });
  document.addEventListener("keydown", (event) => {
    if (event.target && /^(INPUT|TEXTAREA|BUTTON)$/.test(event.target.tagName) && event.code === "Space") return;
    switch (event.code) {
      case "Space":
        event.preventDefault();
        if (!state.started) begin(); else setPlaying(!state.playing);
        break;
      case "KeyR":
        state.t = 0; state.finished = false;
        if (!state.started) begin(); else { state.playing = true; }
        updateHud();
        break;
      case "KeyF": toggleFullscreen(); break;
      case "KeyH": setRecord(!state.record); break;
      default: break;
    }
  });
}

/* ------------------------------------------------------------------- scaling */

function fitStage() {
  const scale = Math.min(window.innerWidth / STAGE_W, window.innerHeight / STAGE_H);
  document.getElementById("stage").style.transform = `translate(-50%, -50%) scale(${scale})`;
}

/* ---------------------------------------------------------------------- init */

function init() {
  const params = new URLSearchParams(location.search);
  if (D().fixture) {
    document.body.classList.add("fixture");
    buildWatermarkTile();
  }
  buildStartScreen();
  buildProgressMarkers();
  installEvents();
  fitStage();
  window.addEventListener("resize", fitStage);

  const tParam = params.get("t");
  if (tParam !== null && tParam !== "") {
    const tValue = Number(tParam);
    if (Number.isFinite(tValue)) {
      state.started = true;
      document.getElementById("scene-start").classList.remove("active");
      seek(tValue);
      renderFrame(state.t);
    }
  }
  if (params.get("record") === "1") setRecord(true);
  if (params.get("autoplay") === "1") {
    if (!state.started) begin();
    else { state.playing = true; updateHud(); }
  }
  requestAnimationFrame((now) => { lastNow = now; requestAnimationFrame(loop); });
}

(function main() {
  const params = new URLSearchParams(location.search);
  const dataPath = params.get("data") || "data/replay.json";
  fetch(dataPath, { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status} fetching ${dataPath}`);
      return response.json();
    })
    .then((data) => {
      // Wait for the bundled font so the first frame uses the final layout
      // (never blocks for more than 3 s; the fallback stack is acceptable).
      const fontReady = (document.fonts && document.fonts.load)
        ? Promise.race([
            Promise.all([document.fonts.load('400 24px "MapleLeaf Sans"'),
                         document.fonts.load('800 24px "MapleLeaf Sans"')]),
            new Promise((resolve) => setTimeout(resolve, 3000)),
          ]).catch(() => {})
        : Promise.resolve();
      return fontReady.then(() => data);
    })
    .then((data) => {
      validateData(data);
      state.data = data;
      try {
        init();
      } catch (error) {
        console.error("demo init failed", error);
        showError(`The replay bundle loaded, but the demo failed to build: <b>${error.message}</b>. `
          + "This is a demo bug, not a data problem — please report it.");
        throw error;
      }
    })
    .catch((error) => {
      showError(
        `The demo could not load <b>${dataPath}</b>: ${error.message}. ` +
        "It replays only real exported artifacts and never falls back to invented data. " +
        "Export the replay bundle first on the machine that holds the artifacts:");
    });
  // test hook (screenshot/keyboard tests read this; nothing here fabricates data)
  window.__demoState = state;
})();
