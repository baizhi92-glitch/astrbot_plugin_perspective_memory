/* MemoryGraph v48 — A living map of real memories, impressions, and evidence. */
const MemoryBrain = (() => {
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  const FONT_STACK =
    '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Noto Sans SC", "Segoe UI", "Microsoft YaHei UI", sans-serif';

  const TAU = Math.PI * 2;
  const FRONT = { x: 0, y: 0 };
  const RELATION = {
    evidence: { label: "原话依据", tone: "source", dash: [] },
    reflection: { label: "她的思考", tone: "view", dash: [] },
    inference: { label: "她的推测", tone: "guess", dash: [3, 3] },
    previous: { label: "旧版来源", tone: "core", dash: [5, 3] },
    topic: { label: "共同话题", tone: "topic", dash: [1.5, 3] },
    reply: { label: "同轮对话", tone: "memory", dash: [2, 3] },
    speaker: { label: "说话者", tone: "person", dash: [] },
    about_person: { label: "共同经历", tone: "person", dash: [2, 2] },
    import_owner: { label: "旧库记忆归属", tone: "person", dash: [3, 3] },
    companion: { label: "伴侣回复", tone: "companion", dash: [] },
    companion_turn: { label: "同轮互动原话", tone: "view", dash: [3, 2] },
    companion_person: { label: "实际互动对象", tone: "person", dash: [2, 2] },
    companion_memory: { label: "原话依据记忆", tone: "companion", dash: [4, 2] },
    companion_view: { label: "原话依据印象", tone: "view", dash: [4, 2] },
    companion_topic: { label: "关联话题", tone: "topic", dash: [1.5, 2.5] },
  };

  function hash(str) {
    let h = 2166136261;
    const s = String(str || "");
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0) / 4294967295;
  }

  function toneOf(n) {
    if (!n) return "memory";
    if (n.core) return "core";
    if (n.mode === "inferred") return "guess";
    if (n.type === "companion") return "companion";
    return n.type || "memory";
  }

  function layerOf(n) {
    if (n.type === "source") return "evidence";
    if (n.type === "topic" || n.type === "person" || n.type === "companion") return "context";
    if (n.core) return "core";
    return "record";
  }

  function isDark() {
    const root = document.documentElement;
    const dt = root.getAttribute("data-panel-theme") || root.getAttribute("data-theme");
    if (dt === "dark") return true;
    if (dt === "light") return false;
    if (document.documentElement.classList.contains("dark")) return true;
    return Boolean(window.matchMedia?.("(prefers-color-scheme: dark)").matches);
  }

  function hexToRgbArr(hex) {
    const h = hex.replace("#", "");
    const n = parseInt(h.length === 3 ? h.split("").map((c) => c + c).join("") : h, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function hexRgb(hex) {
    const [r, g, b] = hexToRgbArr(hex);
    return `${r},${g},${b}`;
  }

  function shadeHex(hex, amt) {
    const [r, g, b] = hexToRgbArr(hex);
    const mix = (c) =>
      amt >= 0
        ? Math.round(c + (255 - c) * amt)
        : Math.round(c * (1 + amt));
    return `rgb(${clamp(mix(r), 0, 255)}, ${clamp(mix(g), 0, 255)}, ${clamp(mix(b), 0, 255)})`;
  }

  function palette(dark, stage) {
    const css = getComputedStyle(stage);
    const colors = {};
    for (const key of ["core", "memory", "source", "view", "topic", "person", "guess", "companion"]) {
      const value = css.getPropertyValue("--g-c-" + key).trim();
      colors[key] = /^#[0-9a-f]{6}$/i.test(value) ? value : dark ? "#dddbe1" : "#484650";
    }
    return {
      bg: dark ? "#0c0d10" : "#f4f1ef",
      matte: dark ? "#17151b" : "#fbf8f5",
      cold: dark ? "188,190,197" : "91,94,103",
      warm: dark ? "190,133,146" : "145,91,104",
      survey: dark ? "174,160,167" : "105,89,96",
      ink: dark ? "#eeeaf0" : "#28232b",
      quiet: dark ? "#b4abba" : "#625863",
      glass: dark ? "rgba(18,16,22,.91)" : "rgba(251,248,246,.95)",
      edgeDim: dark ? "#cabec2" : "#4d3b3e",
      edgeDimAlpha: dark ? .075 : .08,
      nodeShadow: dark ? "rgba(0,0,0,.57)" : "rgba(36,28,36,.2)",
      innerCut: dark ? "#17151b" : "#f4f1ef",
      label: dark ? "#f0edf1" : "#27222b",
      labelSub: dark ? "#c0b9c6" : "#58505d",
      labelBg: dark ? "rgba(15,14,18,.94)" : "rgba(251,248,246,.96)",
      calloutBg: dark ? "rgba(19,17,22,.91)" : "rgba(251,248,246,.95)",
      calloutBorder: dark ? "rgba(221,210,227,.13)" : "rgba(69,50,68,.14)",
      colors,
    };
  }

  // The same record keeps its coordinates while categories are toggled. We
  // compare like with like: extra people, topics and quotes do not change a
  // memory's activity percentile. Tied observations have the same rank.
  function ranks(items, value) {
    const ordered = items.slice().sort((a, b) => value(a) - value(b));
    const result = new Map();
    for (let start = 0; start < ordered.length;) {
      let end = start + 1;
      while (end < ordered.length && value(ordered[end]) === value(ordered[start])) end++;
      const fraction = ordered.length === 1 ? .5 : (start + end - 1) / (2 * (ordered.length - 1));
      for (let i = start; i < end; i++) result.set(ordered[i].id, fraction);
      start = end;
    }
    return result;
  }

  function asTime(v) {
    if (!v) return 0;
    const t = Number(v);
    if (Number.isFinite(t)) return t > 1e12 ? t / 1000 : Math.max(0, t);
    return typeof v === "string" ? (Date.parse(v) || 0) / 1000 : 0;
  }

  const GOLDEN = 2.399963229728653;
  const isRecord = n => n.type === "memory" || n.type === "view";
  const unitValue = (v, fallback) => v != null && Number.isFinite(Number(v)) ? clamp(Number(v), 0, 1) : fallback;
  const countOf = n => Math.max(0, Number(n.source_count) || 0, n.evidence_ids?.length || 0);
  const activity = n => Math.max(asTime(n.last_accessed_at), asTime(n.observed_at), asTime(n.updated_at), asTime(n.created_at)) || asTime(n.date);

  function features(n, recency) {
    const importance = unitValue(n.importance, .55);
    const confidence = unitValue(n.confidence, .55);
    const support = clamp(Math.log1p(countOf(n)) / Math.log(25), 0, 1);
    const access = clamp(Math.log1p(Math.max(0, Number(n.access_count) || 0)) / Math.log(21), 0, 1);
    const quality = .44 * importance + .20 * confidence + .16 * support + .12 * recency + .08 * access;
    const strength = n.core ? .86 + .14 * quality : .85 * quality;
    return { strength, importance, confidence, support, recency, access };
  }

  function buildRelationshipLayout(nodes, edges, compact = false, axis = "strength") {
    const grouped = nodes.some(n => n.members);
    const pts = new Map();
    const records = nodes.filter(isRecord);
    const sources = nodes.filter(n => n.type === "source");
    const byId = new Map(nodes.map(n => [n.id, n]));
    const neighbors = new Map(nodes.map(n => [n.id, []]));
    const pairs = new Map();
    for (const e of edges) {
      if (!byId.has(e.source) || !byId.has(e.target)) continue;
      neighbors.get(e.source).push(e.target);
      neighbors.get(e.target).push(e.source);
      if (e.type === "reply") pairs.set(e.target, e.source);
    }
    const large = nodes.length > 180;
    const wide = compact ? .64 : 1;
    const spread = clamp(Math.sqrt(nodes.length / 140), 1, 3);
    const scopes = [...new Set(nodes.map(n => n.scope || ""))].sort();
    const lanes = new Map(scopes.map((scope, i) => {
      const size = scopes.length === 1 ? 0 : Math.sqrt((i + .5) / scopes.length);
      return [scope, { x: Math.cos(i * GOLDEN) * 78 * size, y: Math.sin(i * GOLDEN) * 110 * size }];
    }));
    const lane = n => lanes.get(n.scope || "");
    const stamp = new Map(nodes.map(n => [n.id, activity(n)]));
    const olderFirst = (a,b) => stamp.get(a.id) - stamp.get(b.id) || String(a.id).localeCompare(String(b.id));
    const chron = ranks(records.filter(n => stamp.get(n.id)), n => stamp.get(n.id));
    const metrics = new Map();
    for (const n of records) metrics.set(n.id, features(n, chron.get(n.id) ?? .5));
    const score = n => metrics.get(n.id)[axis] ?? metrics.get(n.id).strength;
    const compare = axis === "access" ? n => Number(n.access_count) || 0 :
      axis === "support" ? countOf : score;
    const depth = ranks(records, compare);
    const tied = new Map();
    for (const rank of depth.values()) tied.set(rank, (tied.get(rank) || 0) + 1);
    function place(n, x, y, z, salience = .5) {
      // Coordinates are kept in local units until all centroids are resolved.
      pts.set(n.id, {
        id: n.id, layer: layerOf(n), x, y, z, salience, vx: 0, vy: 0, vz: 0,
        degree: neighbors.get(n.id).length, seed: hash(n.id) * TAU,
      });
    }

    // X separates perspectives and experiences; Y places recent activity above
    // older records. Z combines the actual value with its midrank so a narrow
    // range is still readable in profile. Ties share a layer, not a fake rank.
    const shell = new Map();
    records.sort(olderFirst).forEach((n, i) => {
      const m = metrics.get(n.id);
      const a = (i + .5) * GOLDEN + hash(n.id) * .28;
      const row = records.length === 1 ? .5 : i / (records.length - 1);
      const lift = axis === "recency" ? .46 * Math.cos(a * .69) :
        (.5 - (.54 * m.recency + .46 * row));
      const phase = Math.cos(a) * Math.sqrt(Math.max(.25, 1 - 3.2 * lift * lift));
      const side = n.type === "view" ? 1 : -1;
      const base = n.core ? 19 + phase * 19 :
        74 + (1 - m.strength) * 117 + phase * 79 + (1 - m.importance) * 32;
      const x = n.core ? base * Math.sin(a) : side * Math.max(45, base + lane(n).x);
      const y = lane(n).y + lift * 258 + Math.sin(a) * (n.core ? 18 : 31);
      const ratio = depth.get(n.id);
      // Fan ties within their percentile band without inventing a score.
      const band = Math.max(0, tied.get(ratio) - 2) / records.length;
      const z = (ratio - .5) * 350 + (score(n) - .5) * 153 + band * Math.sin(a * 1.41) * 149;
      place(n, x, y, z, m.strength);
      shell.set(n.id, 0);
    });

    // Each turn orbits the record it supports. A reply with only a turn edge
    // follows the other utterance; shared evidence sits between its parents.
    const sourceTime = ranks(sources, n => stamp.get(n.id));
    const owners = n => neighbors.get(n.id).filter(id => isRecord(byId.get(id)));
    const raw = sources.sort(olderFirst).sort((a,b) => Number(pairs.has(a.id)) - Number(pairs.has(b.id)));
    raw.forEach((n, i) => {
      const parent = pairs.get(n.id);
      const linked = owners(n);
      const lead = parent && pts.get(parent);
      const sameTurn = lead && (!linked.length || linked.some(id => neighbors.get(parent).includes(id)));
      if (sameTurn) {
        const a = lead.seed + i * GOLDEN;
        place(n, Math.min(-8, lead.x + Math.cos(a) * 13), lead.y + (Math.sin(a) < 0 ? -12 : 12),
          lead.z + Math.cos(a * 2) * 14, lead.salience);
      } else if (linked.length) {
        const center = key => linked.reduce((sum, id) => sum + pts.get(id)[key], 0) / linked.length;
        const k = shell.get(linked[0]);
        shell.set(linked[0], k + 1);
        const a = pts.get(linked[0]).seed + k * GOLDEN;
        const r = 23 + Math.min(68, Math.sqrt(k) * 7);
        place(n, Math.min(-18, center("x") - 6 + Math.cos(a) * r),
          center("y") + Math.sin(a) * r, center("z") + Math.cos(a * 1.64) * r, center("salience"));
      } else {
        const a = i * GOLDEN + hash(n.id);
        const t = sourceTime.get(n.id);
        place(n, -Math.max(30, 159 + lane(n).x + Math.cos(a) * 111),
          lane(n).y + Math.sin(a) * 132 + (.5 - t) * 56, (t - .5) * 393 + Math.cos(a * .47) * 21);
      }
    });

    // Allocate room for hubs around the centroids of their actual neighbours.
    // A speaker with many scattered quotes must not collapse onto every topic.
    const hubs = nodes.filter(n => n.type === "topic" || n.type === "person");
    const space = clamp((nodes.length - 160) / 460, 0, 1);
    const perType = {person: [], topic: []};
    for (const n of hubs) perType[n.type].push(n);
    const placed = {person: 0, topic: 0};
    hubs.sort((a,b) => String(a.id).localeCompare(String(b.id))).forEach((n,i) => {
      const linked = neighbors.get(n.id).map(id => pts.get(id)).filter(Boolean);
      const center = key => linked.reduce((sum,p) => sum + p[key], 0) / Math.max(1, linked.length);
      const index = placed[n.type]++, count = perType[n.type].length;
      const a = (large ? index : i) * GOLDEN + hash(n.id) * .46;
      const t = Math.sqrt(large ? (index + .75) / count : (i + .75) / hubs.length);
      const radius = (large ? 128 : 88) * t;
      const x = (n.type === "person" ? 152 : 96) + center("x") * .13 + lane(n).x * .5;
      const load = space * clamp(Math.sqrt(count / (n.type === "person" ? 50 : 160)), 0, 1);
      place(n, Math.max(24, x + radius * (.65 + .42 * load) * Math.cos(a)),
        center("y") * (.74 - .26 * load) + radius * (1 + .31 * load) * Math.sin(a),
        center("z") * .82 + radius * (.85 + .36 * load) * Math.cos(a * 1.77));
    });
    // Give each function its own gentle horizontal lane while preserving the
    // data-driven shape of the group and its relationship-based 3D depth.
    const functionOffset = n => n.core ? 0 :
      n.type === "source" ? -76 :
      n.type === "memory" ? -32 :
      n.type === "view" ? 32 :
      n.type === "topic" ? 96 :
      n.type === "person" ? 160 : 0;
    if (space > 0) {
      // Preserve neighbourhoods and chronology, but redistribute the middle
      // quantiles where clusters of messages usually pile up. The rank blend
      // is computed once per layout. No force simulation in the frame loop.
      const layers = new Map();
      for (const [id,p] of pts) {
        const n = byId.get(id);
        if (n.core) continue;
        if (!layers.has(n.type)) layers.set(n.type, []);
        layers.get(n.type).push(p);
      }
      const target = {
        source: [-159, 140, 211], memory: [-124, 96, 202],
        person: [166, 43, 171], topic: [87, 115, 190], view: [71, 58, 171],
      };
      for (const [type, layer] of layers) {
        const [cx, rx, ry] = target[type];
        const amount = space * clamp(Math.sqrt(layer.length / 55), .32, 1);
        layer.sort((a,b) => a.y - b.y);
        layer.forEach((p,i) => {
          const rank = (i + .5) * 2 / layer.length - 1;
          p.y += (ry * rank - p.y) * .62 * amount;
        });
        layer.sort((a,b) => a.x - b.x);
        layer.forEach((p,i) => {
          const rank = (i + .5) * 2 / layer.length - 1;
          const taper = Math.sqrt(Math.max(.43, 1 - .56 * (p.y / ry) ** 2));
          p.x += (cx + rx * rank * taper - p.x) * .74 * amount;
        });
      }
    }
    // Inside a single branch, the selected family gets the central field.
    // Retain the data-driven Z coordinate; keep outside links in a side lane.
    const branch = nodes.filter(n => n.branchOrder != null && pts.has(n.id));
    if (branch.length) {
      const flip = ["person","topic","view"].includes(branch[0].type) ? -1 : 1;
      const linked = nodes.filter(n => n.context && pts.has(n.id));
      const cols = Math.ceil(Math.sqrt(branch.length * (compact ? .66 : 1.55)));
      const rows = Math.ceil(branch.length / cols);
      const dx = Math.min(125, 425 / Math.max(1,cols-1));
      const dy = Math.min(92, 305 / Math.max(1,rows-1));
      branch.forEach((n,i) => {
        const p = pts.get(n.id), row = Math.floor(i / cols);
        const rowSize = Math.min(cols, branch.length - row * cols);
        p.x = (i % cols - (rowSize-1)/2 + (row%2 ? .1 : -.1)) * dx + Math.cos(p.seed) * 5;
        p.y = (row - (rows-1)/2) * dy + Math.sin(p.seed) * 6;
        if (grouped) {
          // Bow ordered rows around the branch. Keep the metric on Z and
          // the original reading order in flat mode, including leaf rows.
          const u = (2 * (i % cols) - rowSize + 1) / Math.max(1, rowSize - 1);
          const angle = i * GOLDEN + p.seed;
          p.sweep = dx * (.21 * Math.cos(angle) - .17 * u * u * u) * wide * spread;
          p.rise = dy * (.36 * (u * u - .4) + .23 * Math.sin(angle)) * spread;
        }
      });
      linked.forEach((n,i) => {
        const p = pts.get(n.id);
        p.x = flip * ((cols-1) * dx/2 + 138 + 13 * Math.cos(p.seed));
        p.y = (i - (linked.length-1)/2) * Math.min(95, 295 / Math.max(1,linked.length-1));
      });
    }
    for (const [id, p] of pts) {
      p.anchorX = p.x = (p.x + (branch.length ? 0 : functionOffset(byId.get(id)))) * wide * spread;
      p.anchorY = p.y *= spread;
      p.anchorZ = p.z *= wide * spread * (grouped ? 1.25 : 1);
    }
    const arr = [...pts.values()];
    // Resolve collisions in actual 3D, so rotating the map does not expose a
    // flat stack. A local voxel grid keeps this bounded for large libraries.
    const clearance = p =>
      (p.layer === "core" ? 19 : p.layer === "evidence" ? 12 : 16) * (large ? .78 : 1);
    const cell = 64;
    const radii = new Float64Array(arr.length);
    for (let i = 0; i < arr.length; i++) radii[i] = clearance(arr[i]);
    for (let pass = 0; pass < (large ? 5 : 9); pass++) {
      const grid = new Map();
      let changes = 0;
      for (let i = 0; i < arr.length; i++) {
        const a = arr[i];
        const ix = Math.floor(a.x / cell), iy = Math.floor(a.y / cell), iz = Math.floor(a.z / cell);
        const key = ix + iy * 2048 + iz * 4194304;
        for (let dz = -1; dz <= 1; dz++) for (let dy = -1; dy <= 1; dy++) for (let dxCell = -1; dxCell <= 1; dxCell++) {
          const group = grid.get(key + dxCell + dy * 2048 + dz * 4194304);
          if (!group) continue;
          for (let k = Math.max(0, group.length - 32); k < group.length; k++) {
            const j = group[k], b = arr[j], dx = a.x - b.x, dy = a.y - b.y, dz3 = a.z - b.z;
            const square = dx * dx + dy * dy + dz3 * dz3;
            const sum = radii[i] + radii[j];
            if (square >= (sum - .1) ** 2) continue;
            const dist = Math.sqrt(square);
            const gap = sum - dist;
            const angle = a.seed + b.seed;
            const nx = dist ? dx / dist : Math.cos(angle);
            const ny = dist ? dy / dist : Math.sin(angle);
            const nz = dist ? dz3 / dist : Math.sin(angle * .7);
            const shift = Math.min(14, gap * .42);
            a.x += nx * shift; a.y += ny * shift; a.z += nz * shift;
            b.x -= nx * shift; b.y -= ny * shift; b.z -= nz * shift;
            changes++;
          }
        }
        if (!grid.has(key)) grid.set(key, []);
        grid.get(key).push(i);
      }
      if (!changes) break;
    }
    // The paired rings belong under the central column, not in the topic
    // cluster. Keep a world-space point so links, rotation and picking agree.
    const companions = nodes.filter(n => n.type === "companion");
    if (companions.length) {
      let low = -Infinity, left = Infinity, right = -Infinity, spine = -Infinity;
      for (const p of arr) {
        left = Math.min(left, p.x);
        right = Math.max(right, p.x);
        low = Math.max(low, p.y);
        if (Math.abs(p.x) < 70 * wide * spread) spine = Math.max(spine, p.y);
      }
      const mid = arr.length ? (left + right) / 2 : 0;
      const x = arr.length ? clamp(0, mid - (right - left) * .06, mid + (right - left) * .06) : 0;
      const y = arr.length ? Math.max(low + 12 * spread, spine + 60 * spread) : 0;
      companions.forEach((n, i) => {
        place(n, x + (i - (companions.length - 1) / 2) * 72 * spread, y, 0);
        const p = pts.get(n.id);
        p.anchorX = p.x; p.anchorY = p.y; p.anchorZ = p.z;
        arr.push(p);
      });
    }
    for (const p of arr) {
      p.vx = p.vy = p.vz = 0;
      p.baseX = p.x;
      p.baseY = p.y;
      p.baseZ = p.z;
    }

    return pts;
  }

  function layout(nodes, edges) {
    return buildRelationshipLayout(nodes, edges);
  }

  function curve(a, b, edge) {
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const dist = Math.hypot(dx, dy) || 1;
    const sign = edge?.type === "reply" || edge?.type === "inference" ? -1 : 1;
    const bend = sign * Math.min(0.14, 24 / Math.max(40, dist));
    const cx = (a.x + b.x) / 2 - dy * bend;
    const cy = (a.y + b.y) / 2 + dx * bend;
    return {
      cx,
      cy,
      sample(t) {
        const v = 1 - t;
        return {
          x: v * v * a.x + 2 * v * t * cx + t * t * b.x,
          y: v * v * a.y + 2 * v * t * cy + t * t * b.y,
        };
      },
    };
  }

  function traceRoundedPolygon(g, sides, cx, cy, r, rotation, cornerR) {
    const verts = [];
    for (let i = 0; i < sides; i++) {
      const a = rotation + (i * Math.PI * 2) / sides;
      verts.push([cx + Math.cos(a) * r, cy + Math.sin(a) * r]);
    }
    const cr = Math.min(cornerR, r * 0.36);
    g.beginPath();
    for (let i = 0; i < sides; i++) {
      const prev = verts[(i + sides - 1) % sides];
      const curr = verts[i];
      const next = verts[(i + 1) % sides];
      const v1x = prev[0] - curr[0];
      const v1y = prev[1] - curr[1];
      const l1 = Math.hypot(v1x, v1y) || 1;
      const v2x = next[0] - curr[0];
      const v2y = next[1] - curr[1];
      const l2 = Math.hypot(v2x, v2y) || 1;
      const p1x = curr[0] + (v1x / l1) * cr;
      const p1y = curr[1] + (v1y / l1) * cr;
      const p2x = curr[0] + (v2x / l2) * cr;
      const p2y = curr[1] + (v2y / l2) * cr;
      if (i === 0) g.moveTo(p1x, p1y);
      else g.lineTo(p1x, p1y);
      g.quadraticCurveTo(curr[0], curr[1], p2x, p2y);
    }
    g.closePath();
  }

  // For dense views, submit the same cubic fibers as one instanced mesh.
  // No WebGL dependency for small maps or software-only browsers.
  function createFiberLayer() {
    const layer = document.createElement("canvas");
    const gl = layer.getContext("webgl2", {
      alpha: true, antialias: false, depth: false, stencil: false,
      premultipliedAlpha: true, failIfMajorPerformanceCaveat: true,
    });
    if (!gl) return null;
    const program = gl.createProgram();
    const buffer = gl.createBuffer();
    function dispose() {
      gl.deleteProgram(program);
      gl.deleteBuffer(buffer);
      layer.width = layer.height = 0;
      gl.getExtension("WEBGL_lose_context")?.loseContext();
    }
    function shader(type, text) {
      const s = gl.createShader(type);
      gl.shaderSource(s, text);
      gl.compileShader(s);
      gl.attachShader(program, s);
      gl.deleteShader(s);
    }
    shader(gl.VERTEX_SHADER, `#version 300 es
      precision highp float;
      layout(location=0) in vec4 ab;
      layout(location=1) in vec4 cd;
      layout(location=2) in vec3 fromColor;
      layout(location=3) in vec3 midColor;
      layout(location=4) in vec3 toColor;
      layout(location=5) in vec4 stroke;
      layout(location=6) in vec2 dash;
      uniform vec2 size;
      uniform float dpr;
      out vec3 tint;
      out vec2 path;
      flat out vec4 style;
      flat out vec2 pattern;
      vec2 tangent(float t) {
        float u = 1.0 - t;
        return 3.0*(u*u*(ab.zw-ab.xy) + 2.0*t*u*(cd.xy-ab.zw) + t*t*(cd.zw-cd.xy));
      }
      void main() {
        float t = float(gl_VertexID / 2) / 12.0;
        float u = 1.0 - t;
        vec2 p = u*u*u*ab.xy + 3.0*u*u*t*ab.zw + 3.0*u*t*t*cd.xy + t*t*t*cd.zw;
        vec2 v = tangent(t);
        vec2 normal = vec2(-v.y,v.x) / max(.001,length(v));
        float side = (gl_VertexID % 2 == 0 ? -1.0 : 1.0);
        float offset = side * (.5*max(stroke.x,stroke.z) + 1.0/dpr);
        vec2 pos = (p + normal * offset) / size;
        gl_Position = vec4(pos.x*2.0-1.0, 1.0-pos.y*2.0, 0.0, 1.0);
        vec2 chord = cd.zw - ab.xy;
        float f = clamp(dot(p-ab.xy,chord)/max(.001,dot(chord,chord)),0.0,1.0);
        tint = f < .52 ? mix(fromColor,midColor,f/.52) : mix(midColor,toColor,(f-.52)/.48);
        // Integrate speed along the curve to keep dashes in screen pixels.
        float arc = 0.0;
        if (dash.x > 0.0) {
          arc = t*(5.0*length(tangent(.112702*t)) + 8.0*length(tangent(.5*t))
            + 5.0*length(tangent(.887298*t))) / 18.0;
        }
        path = vec2(offset,arc) * dpr;
        style = stroke * vec4(.5*dpr,1.0,.5*dpr,1.0);
        pattern = dash * dpr;
      }`);
    shader(gl.FRAGMENT_SHADER, `#version 300 es
      precision highp float;
      in vec3 tint;
      in vec2 path;
      flat in vec4 style;
      flat in vec2 pattern;
      out vec4 color;
      float coverage(float d, float r) {
        return min(r*2.0, clamp(r + .5 - d, 0.0, 1.0));
      }
      void main() {
        float d = abs(path.x);
        if (pattern.x > 0.0) {
          float t = mod(path.y,pattern.x+pattern.y);
          float gap = max(0.0,min(t-pattern.x,pattern.x+pattern.y-t));
          d = length(vec2(gap,d));
        }
        float alpha = coverage(d,style.x) * style.y;
        alpha += (1.0-alpha) * coverage(d,style.z) * style.w;
        color = vec4(tint * alpha, alpha);
      }`);
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      dispose();
      return null;
    }
    gl.useProgram(program);
    const size = gl.getUniformLocation(program, "size");
    const density = gl.getUniformLocation(program, "dpr");
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    const stride = 23;
    let offset = 0;
    [4,4,3,3,3,4,2].forEach((count, slot) => {
      gl.enableVertexAttribArray(slot);
      gl.vertexAttribPointer(slot, count, gl.FLOAT, false, stride * 4, offset * 4);
      gl.vertexAttribDivisor(slot, 1);
      offset += count;
    });
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    let vertices = new Float32Array(0);
    const colors = new Map();
    function color(hex) {
      let rgb = colors.get(hex);
      if (!rgb) {
        rgb = hexToRgbArr(hex).map(n => n / 255);
        colors.set(hex, rgb);
      }
      return rgb;
    }
    let cursor = 0;
    const maxSize = gl.getParameter(gl.MAX_RENDERBUFFER_SIZE);
    return {
      dispose,
      begin(w, h, ratio, count) {
        if (gl.isContextLost() || w > maxSize || h > maxSize) return false;
        if (layer.width !== w || layer.height !== h) {
          layer.width = w;
          layer.height = h;
          gl.viewport(0, 0, w, h);
        }
        gl.uniform2f(size, w / ratio, h / ratio);
        gl.uniform1f(density, ratio);
        if (vertices.length < count * stride) vertices = new Float32Array(count * stride);
        cursor = 0;
        return true;
      },
      push(line, dim, lineWidth, alpha, haloWidth, haloAlpha) {
        const v = vertices;
        const { start, a, b, end, dash } = line;
        let i = cursor;
        v[i++] = start.sx; v[i++] = start.sy;
        v[i++] = a.sx; v[i++] = a.sy;
        v[i++] = b.sx; v[i++] = b.sy;
        v[i++] = end.sx; v[i++] = end.sy;
        v.set(color(dim || line.ca), i);
        v.set(color(dim || line.accent), i + 3);
        v.set(color(dim || line.cb), i + 6);
        i += 9;
        v[i++] = lineWidth; v[i++] = alpha;
        v[i++] = haloWidth; v[i++] = haloAlpha;
        v[i++] = dash[0] || 0; v[i++] = dash[1] || 0;
        cursor = i;
      },
      paint(g, w, h) {
        gl.clear(gl.COLOR_BUFFER_BIT);
        gl.bufferData(gl.ARRAY_BUFFER, vertices, gl.STREAM_DRAW, 0, cursor);
        gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 26, cursor / stride);
        g.drawImage(layer, 0, 0, w, h);
      },
    };
  }

  let userPaused;

  function createEngine(stage, data, allMap, callbacks) {
    const canvas = stage.querySelector("canvas.neural-canvas");
    const g = canvas.getContext("2d");
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)");

    let nodes = data.nodes || [];
    let edges = data.edges || [];
    let companionId = nodes.find(n => n.type === "companion")?.id;
    let hasGroups = false;
    let axis = "strength";
    let compact = stage.clientWidth < 580;
    let density = clamp(Number(callbacks.density ?? 50), 0, 100);
    let depthBlur = Boolean(callbacks.depthBlur);
    let depthFocus = 0;
    let pts = buildRelationshipLayout(nodes, edges, compact, axis);

    let dark = isDark();
    let pal = palette(dark, stage);
    let camera;
    let pointer = { x: 0, y: 0, mix: 0, target: false };

    let is3D = true;
    let dimBlend = 1;
    let rotY = FRONT.y;
    let rotX = FRONT.x;
    let targetRotY = rotY;
    let targetRotX = rotX;
    let autoOrbit = true;
    let viewMode = "front";
    let followFit = true;
    let followNode = "";
    const framedIds = () => routeList.length ? routeList.map(r => r.id) : activeIds;
    const announceView = mode => {
      viewMode = mode;
      callbacks.onView?.(mode);
    };

    let panX = 0;
    let panY = 0;
    let targetPanX = 0;
    let targetPanY = 0;
    let zoom = 1;
    let targetZoom = 1;
    let drawerOffset = 0;
    let targetDrawerOffset = 0;

    let width = stage.clientWidth || 800;
    let height = stage.clientHeight || 520;
    let dpr = 1;

    let paused = Boolean(userPaused || reduced?.matches);
    let onscreen = true;
    let disposed = false;
    let rafId = 0;
    let lastTs = null;
    let time = 0;
    let epoch = 0;

    let activeIds = new Set(nodes.map((n) => n.id));
    let activeEdges = edges;
    let focusId = "";
    let routeList = [];
    let hoveredId = "";
    let previewId = "";
    let dragNodeId = "";

    let ripples = [];
    let signals = [];
    let reached = new Set();
    let projected = new Map();
    const tracts = new Map();
    const lines = [], marks = [], depthOrder = [];
    let sceneDirty = true;
    let routeIds = new Set();
    let captionEdges = [];
    let lastScale = -1;
    function showScale(value) {
      const percent = Math.round(value * 100);
      if (percent === lastScale) return;
      lastScale = percent;
      callbacks.onScale?.(value);
    }
    let currentHighlights = new Map();
    let activeDegree = new Map();

    const focalLength = () => (hasGroups ? 1120 : 1850) * clamp(Math.sqrt(nodes.length / 140), 1, 3);
    let PERSPECTIVE = focalLength();

    function resize() {
      width = stage.clientWidth || 720;
      if (compact !== (width < 580)) {
        compact = !compact;
        pts = buildRelationshipLayout(nodes, edges, compact, axis);
        sceneDirty = true;
      }
      height = stage.clientHeight || 480;
      const ratio = Math.min(window.devicePixelRatio || 1, 2);
      if (dpr !== ratio) clearTiles();
      dpr = ratio;
      const cw = Math.round(width * dpr);
      const ch = Math.round(height * dpr);
      if (canvas.width !== cw || canvas.height !== ch) {
        canvas.width = cw;
        canvas.height = ch;
      }
    }

    function viewAt(y, x, dim, cx = 0, cy = 0, scale = 1) {
      // Use spare landscape space for positions, not glyph size. Side views
      // have a smaller projected span, so give the active depth axis more room.
      const sinY = Math.sin(y * dim), pressure = hasGroups ? 1 : clamp((activeIds.size - 160) / 440, 0, 1);
      const aspect = (width - targetDrawerOffset) / Math.max(260, height - 130);
      const stretch = 1 + pressure * clamp((aspect - 1.28) * (hasGroups ? .82 : .58) + .46 * sinY * sinY, 0, 1.42);
      // A modest opening elevation exposes depth even with motion paused.
      // It vanishes in flat mode and in the exact, axis-aligned side view.
      if (hasGroups) x += .19 * Math.cos(y * dim) * Math.cos(x);
      return { cosY: Math.cos(y * dim), sinY, stretch,
        cosX: Math.cos(x * dim), sinX: Math.sin(x * dim), dim, cx, cy, scale };
    }

    // Fitting, centering, drawing and picking must agree at every angle.
    function projectPoint(wx, wy, wz, v = camera, out = {}) {
      const zEff = wz * v.dim;
      const x1 = wx * v.cosY - zEff * v.sinY;
      const z1 = wx * v.sinY + zEff * v.cosY;
      const y2 = wy * v.cosX - z1 * v.sinX;
      const z2 = wy * v.sinX + z1 * v.cosX;
      const persp = PERSPECTIVE / Math.max(260, PERSPECTIVE - z2);
      const scale = persp * v.scale;
      out.sx = v.cx + x1 * scale * v.stretch;
      out.sy = v.cy + y2 * scale;
      out.sz = z2;
      out.scale = scale;
      out.persp = persp;
      return out;
    }

    function nodeBaseRadius(n, p) {
      const degree = Math.min(2.6, Math.sqrt(p?.degree || 0) * .72);
      if (n.core) return 10.2 + degree * .45;
      if (n.type === "companion") return 12.5 + degree * .32;
      if (isRecord(n)) return 7.5 + degree * .34;
      if (n.type === "source") return 4.3 + degree * .18;
      return 6.7 + degree * .3;
    }

    // Project the branch's arc without changing its stored position. Fit,
    // focus and painting can run in any order, even with animation paused.
    function projectNode(p, view, out = {}, base = false) {
      out.x = (base ? p.baseX : p.x) + (p.sweep || 0) * view.dim;
      out.y = (base ? p.baseY : p.y) + (p.rise || 0) * view.dim;
      out.z = base ? p.baseZ : p.z;
      return projectPoint(out.x, out.y, out.z, view, out);
    }

    function computeFit(ids = activeIds, view = viewAt(targetRotY, targetRotX, is3D ? 1 : 0)) {
      const room = width - targetDrawerOffset;
      const top = upperInset();
      const availableW = Math.max(130, room - (room < 520 ? 30 : 90));
      let sealX;
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      const sample = {};
      for (const id of ids) {
        const p = pts.get(id);
        if (!p) continue;
        const {sx, sy} = projectNode(p, view, sample, true);
        if (id === companionId) sealX = sx;
        minX = Math.min(minX, sx); maxX = Math.max(maxX, sx);
        minY = Math.min(minY, sy); maxY = Math.max(maxY, sy);
      }
      if (!Number.isFinite(minX)) return { zoom: 1, x: 0, y: 0 };
      // Leave room below the orbit for the name, above the depth key and dock.
      const bottom = (is3D ? 91 : 60) + (sealX == null ? 0 : 43);
      const availableH = Math.max(150, height - top - bottom - 28);
      // Frame the whole overview around the seal, never override manual pan,
      // a selected path, or the user's own rotation with a screen overlay.
      const axisX = sealX != null && !routeList.length ? sealX : (minX + maxX) * .5;
      const spanX = 2 * Math.max(maxX - axisX, axisX - minX);
      const scale = clamp(Math.min(availableW / Math.max(168, spanX + 32),
        availableH / Math.max(154, maxY - minY + 28)), .04, 2.8);
      return { zoom: scale, x: -axisX * scale,
        y: (top - bottom) * .5 - (minY + maxY) * .5 * scale };
    }

    const hud = stage.querySelector(".graph-hud-top");
    const atlasBar = stage.querySelector(".graph-atlas");
    function upperInset() {
      const top = Math.max(62, (hud?.offsetHeight || 0) + 24);
      if (!atlasBar || atlasBar.hidden) return top;
      const y = top + "px";
      if (atlasBar.style.getPropertyValue("--atlas-y") !== y) atlasBar.style.setProperty("--atlas-y", y);
      return top + atlasBar.offsetHeight + 10;
    }
    function fit(ids = activeIds, immediate = false) {
      followFit = true;
      followNode = "";
      const frame = computeFit(ids);
      targetZoom = frame.zoom;
      targetPanX = frame.x;
      targetPanY = frame.y;
      if (immediate) {
        dimBlend = is3D ? 1 : 0;
        rotY = targetRotY;
        rotX = targetRotX;
        panX = targetPanX;
        panY = targetPanY;
        zoom = targetZoom;
      }
      showScale(targetZoom);
    }

    function centerOn(id) {
      const p = pts.get(id);
      if (!p) return;
      followFit = autoOrbit = false;
      followNode = id;
      const v = viewAt(targetRotY, targetRotX, is3D ? 1 : 0);
      const q = projectNode(p, v);
      targetPanX = -q.sx * targetZoom;
      targetPanY = -q.sy * targetZoom;
    }

    function emitRipple(wx, wy, wz, tintKey) {
      if (paused) return;
      ripples.push({ x: wx, y: wy, z: wz, tintKey, born: time, life: 0.9, maxR: 48 });
      if (ripples.length > 6) ripples.splice(0, ripples.length - 6);
    }

    function rebuildSignals(eList, focus, route) {
      const active = new Map();
      const arrival = new Map();

      if (route.length) {
        route.forEach(({ id, edge }, i) => {
          arrival.set(id, i);
          if (i && edge) active.set(edge, { hop: i - 1, reverse: edge.target === route[i - 1].id });
        });
      } else if (focus) {
        arrival.set(focus, 0);
        for (let depth = 0; depth < 2; depth++) {
          for (const e of eList) {
            const a = arrival.get(e.source);
            const b = arrival.get(e.target);
            if (a !== depth && b !== depth) continue;
            const reverse = b === depth;
            const end = reverse ? e.source : e.target;
            if (!arrival.has(end)) arrival.set(end, depth + 1);
            if (arrival.get(end) === depth + 1) active.set(e, { hop: depth, reverse });
          }
        }
      } else {
        // Gentle living connectome pulse along semantic tracts (sensory -> cortical -> core)
        const stride = Math.max(1, Math.ceil(eList.length / 13));
        eList.forEach((e, i) => {
          if (i % stride === 0) {
            const srcNode = allMap.get(e.source);
            const reverse = srcNode?.type === "memory" || srcNode?.type === "view";
            active.set(e, { hop: (i * 0.6180339) % 1, reverse });
          }
        });
      }

      reached = new Set(arrival.keys());
      signals = Array.from(active, ([edge, info]) => {
        const dest = allMap.get(info.reverse ? edge.source : edge.target);
        const tintKey =
          edge.type === "previous" ? "core" : edge.type === "inference" ? "guess" : toneOf(dest);
        return { ...info, edge, tintKey };
      });
      return active;
    }

    function stepSimulation(dt) {
      const lerp = 1 - Math.exp(-dt * 7.2);
      const targetDim = is3D ? 1 : 0;
      dimBlend += (targetDim - dimBlend) * lerp;
      if (Math.abs(dimBlend - targetDim) < 0.002) dimBlend = targetDim;

      pointer.mix += ((pointer.target && !paused && !dragNodeId ? 1 : 0) - pointer.mix) * lerp;
      if (is3D && autoOrbit && !paused && !focusId && !hoveredId && !dragNodeId) {
        targetRotY = FRONT.y + Math.sin(time * .32) * (hasGroups ? .32 : .19);
        targetRotX = FRONT.x + Math.sin(time * .25) * .09;
      }

      rotY += (targetRotY - rotY) * lerp;
      rotX += (targetRotX - rotX) * lerp;
      if (followFit && (Math.abs(rotY - targetRotY) > .0001 || Math.abs(rotX - targetRotX) > .0001 ||
          dimBlend !== targetDim || (autoOrbit && is3D && !paused))) {
        const f = computeFit(framedIds(), viewAt(rotY, rotX, dimBlend));
        // Interpolating a second time lags the angle and clips the far edge.
        zoom = targetZoom = f.zoom;
        panX = targetPanX = f.x;
        panY = targetPanY = f.y;
      } else {
        panX += (targetPanX - panX) * lerp;
        panY += (targetPanY - panY) * lerp;
        zoom += (targetZoom - zoom) * lerp;
      }
      drawerOffset += (targetDrawerOffset - drawerOffset) * lerp;

      if (!paused) {
        for (const n of nodes) {
          const p = pts.get(n.id);
          if (!p || p.id === dragNodeId) continue;
          const driftX = Math.sin(time * 0.5 + p.seed) * 1.4;
          const driftY = Math.cos(time * 0.42 + p.seed * 1.2) * 1.4;
          const driftZ = Math.sin(time * 0.36 + p.seed * 0.7) * 1.6 * dimBlend;
          p.vx += (p.baseX + driftX - p.x) * 0.05;
          p.vy += (p.baseY + driftY - p.y) * 0.05;
          p.vz += (p.baseZ + driftZ - p.z) * 0.05;
          p.vx *= 0.82;
          p.vy *= 0.82;
          p.vz *= 0.82;
          p.x += p.vx;
          p.y += p.vy;
          p.z += p.vz;
        }
      }
    }


    function glow(x, y, radius, rgb, strength, inner = 0) {
      const halo = g.createRadialGradient(x, y, inner, x, y, radius);
      halo.addColorStop(0, "rgba(" + rgb + "," + strength + ")");
      halo.addColorStop(.42, "rgba(" + rgb + "," + (strength * .31).toFixed(3) + ")");
      halo.addColorStop(1, "rgba(" + rgb + ",0)");
      g.fillStyle = halo;
      g.fillRect(x - radius, y - radius, radius * 2, radius * 2);
    }

    function drawBackground() {
      const cx = (width - drawerOffset) / 2;
      const cy = height / 2;
      const radius = Math.max(width, height) * .62;
      g.fillStyle = pal.bg;
      g.fillRect(0, 0, width, height);

      const wash = g.createRadialGradient(cx, cy, 0, cx, cy, radius);
      wash.addColorStop(0, pal.matte);
      wash.addColorStop(.62, pal.bg);
      wash.addColorStop(1, pal.bg);
      g.globalAlpha = .9;
      g.fillStyle = wash;
      g.fillRect(0, 0, width, height);
      g.globalAlpha = 1;
      // Instrument markings indicate scale only. The rings never join records.
      const unit = Math.min((width - drawerOffset) * .48, height * .5);
      g.save();
      g.translate(cx, cy);
      g.strokeStyle = `rgba(${pal.survey},${dark ? .078 : .095})`;
      g.lineWidth = 1;
      for (const fraction of [.45, .74, .97, 1.22]) {
        g.beginPath();
        for (let q = 0; q < 4; q++) {
          const a = q * TAU / 4;
          const r = unit * fraction;
          g.moveTo(Math.cos(a + .045) * r, Math.sin(a + .045) * r);
          g.arc(0, 0, r, a + .045, a + TAU / 4 - .045);
        }
        g.stroke();
      }
      g.strokeStyle = `rgba(${pal.survey},.20)`;
      g.beginPath();
      for (let i = 0; i < 120; i++) {
        const a = TAU * i / 120, r = unit * .97;
        const tick = i % 30 === 0 ? 11 : i % 5 === 0 ? 6 : 2.3;
        g.moveTo(Math.cos(a) * (r - tick), Math.sin(a) * (r - tick));
        g.lineTo(Math.cos(a) * r, Math.sin(a) * r);
      }
      g.stroke();
      g.restore();
      if (dark) {
        const fields = [
          { test: (n) => n.type === "memory" || n.type === "source", rgb: pal.cold, phase: 0 },
          { test: (n) => n.type === "view" || n.type === "topic" || n.type === "person" || n.type === "companion" || n.mode === "inferred", rgb: pal.warm, phase: 1.7 },
        ];
        for (const field of fields) {
          let sx = 0, sy = 0, count = 0;
          for (const id of activeIds) {
            const n = allMap.get(id), p = pts.get(id);
            if (!n || !p || !field.test(n)) continue;
            const point = projected.get(id);
            sx += point.sx; sy += point.sy; count++;
          }
          if (!count) continue;
          const fx = sx / count, fy = sy / count;
          const breath = .9 + .1 * Math.sin(time * .42 + field.phase);
          const halo = g.createRadialGradient(fx, fy, 0, fx, fy, radius * .42);
          halo.addColorStop(0, `rgba(${field.rgb},${(.105 * breath).toFixed(3)})`);
          halo.addColorStop(1, `rgba(${field.rgb},0)`);
          g.fillStyle = halo;
          g.fillRect(0, 0, width, height);
        }
      }
    }

    // A group keeps a small, stratified sample of its real members. Give
    // those marks local depth on the same axis as the centroid. These are
    // previews, not additional nodes, edges or independent picking targets.
    function memberCloud(n, p) {
      const sample = n.preview;
      if (!sample?.length) return null;
      const dates = ranks(sample, activity);
      const values = new Map(sample.map(m => {
        const t = dates.get(m.id);
        return [m.id, isRecord(m) ? features(m,t)[axis] : t];
      }));
      const zRank = ranks(sample, m => values.get(m.id));
      return sample.map((m,i) => {
        const a = p.seed + i * GOLDEN;
        const u = hash(m.id);
        const z = (zRank.get(m.id) - .5) * 2;
        const orbit = (.54 + u * .53) * Math.sqrt(1 - .57 * z * z);
        return {
          x:Math.cos(a)*orbit, y:Math.sin(a)*orbit, z,
          weight:.7 + .55 * values.get(m.id), point:{},
        };
      });
    }

    // Bind stable graph data once per filter/focus/theme/layout change.
    // Only the positions, perspective and depth colors change during orbit.
    function prepareScene() {
      sceneDirty = false;
      const previous = projected;
      projected = new Map();
      marks.length = depthOrder.length = lines.length = 0;
      tracts.clear();
      routeIds = new Set(routeList.map(r => r.id));
      const routeEdges = new Set(routeList.map(r => r.edge).filter(Boolean));
      captionEdges = routeList.length ? [...routeEdges] :
        focusId ? activeEdges.filter(e => e.source === focusId || e.target === focusId) : [];
      const crowded = clamp(Math.sqrt(170 / Math.max(1, activeIds.size)), .36, 1);
      const byId = new Map();
      for (const id of activeIds) {
        const n = allMap.get(id), p = pts.get(id);
        if (!p || !n) continue;
        const pr = previous.get(id) || {id, sx: 0, sy: 0, ox: 0, oy: 0};
        const quote = n.type === "source", companion = n.type === "companion";
        const clusterSize = n.members ? (compact ? 10 : 12) + Math.min(11, Math.log10(n.count) * (compact ? 1.7 : 2.9)) : 0;
        const mark = {
          id, n, p, pr, quote, companion, links: [],
          cloud:n.members ? memberCloud(n,p) : null,
          tileType: glyphType(n),
          text: quote ? n.episode_id != null ? "#" + n.episode_id : n.label :
            n.label.length > 11 ? n.label.slice(0, 10) + "…" : n.label,
          isHovered: false, depthAlpha: 1, priority: 0,
          hex: pal.colors[toneOf(n)] || pal.colors.memory,
          selected: id === focusId || routeIds.has(id),
          base: nodeBaseRadius(n, p) * (quote ? .46 + .54 * crowded : .74 + .26 * crowded),
          minimum: clusterSize || (companion ? 8 : quote ? 1.95 : n.core ? 6.1 : 3.7),
          maximum: clusterSize || (companion ? 18 : quote ? 2.9 + 8 * crowded ** 3 : (n.core ? 10 : 5.3) + 10 * crowded ** 3),
          clearance: n.members ? 9 : n.core ? 6 : n.mode === "inferred" ? 4 : quote ? .9 : 1.7,
          weight: quote ? 1 : isRecord(n) ? .23 : .55,
        };
        projected.set(id, pr);
        byId.set(id, mark);
        marks.push(mark);
        depthOrder.push(mark);
      }

      const dense = clamp((activeEdges.length - 95) / 440, 0, 1);
      const volumeFade = clamp(Math.sqrt(300 / Math.max(300, activeEdges.length)), .4, 1);
      for (const e of activeEdges) {
        const src = byId.get(e.source), dst = byId.get(e.target);
        if (!src || !dst) continue;
        src.links.push(dst);
        dst.links.push(src);
        const relation = RELATION[e.type] || RELATION.evidence;
        const fanout = Math.max(1, activeDegree.get(e.source) || 0, activeDegree.get(e.target) || 0);
        const fanoutFade = clamp(.9 / Math.pow(fanout, .35), .19, .9);
        const isRoute = routeEdges.has(e);
        const direct = Boolean(focusId && (e.source === focusId || e.target === focusId));
        const companion = e.type?.startsWith("companion");
        const baseAlpha = (companion ? .64 :
          e.type === "speaker" ? .46 - .33 * dense :
          e.type === "reply" ? .47 - .20 * dense : e.type === "topic" ? .32 - .15 * dense :
          e.type === "evidence" ? .45 - .14 * dense : .47) * fanoutFade * (1 - .20 * dense) * volumeFade;
        const tract = {
          e, start: src.pr, end: dst.pr, a: {}, b: {},
          ca: src.hex, cb: dst.hex, accent: pal.colors[relation.tone] || src.hex,
          baseAlpha: e.multiplicity ? clamp(baseAlpha * (1 + Math.log10(e.multiplicity) * .48), .06, .26)
            * clamp(64 / activeEdges.length, .19, 1) : baseAlpha,
          isRoute, direct, isLit: isRoute || Boolean(focusId && currentHighlights.has(e)),
          emphasis: isRoute ? 1 : clamp(.72 / Math.pow(fanout, .78), .035, .72),
          lineWidth: e.multiplicity ? .72 + Math.min(.8, Math.log10(e.multiplicity)*.24) :
            companion ? 1.12 : e.type === "evidence" || e.type === "reflection" ? 1.08 : .86,
          dash: e.multiplicity ? RELATION.evidence.dash : relation.dash, gradient: null,
          gx: 0, gy: 0, hx: 0, hy: 0, tolerance: 0,
          bend: (hash(e.source + "->" + e.target) - .5) * 24 +
            (e.type === "inference" ? 12 : e.type === "previous" ? -10 : 0),
          nz: (hash(e.type + e.source) - .5) * 12,
        };
        lines.push(tract);
        tracts.set(e, tract);
      }
    }

    function positionTract({e, bend, nz, start, end, a, b}) {
      const pa = start, pb = end;
      const dx = pb.x - pa.x, dy = pb.y - pa.y, dz = pb.z - pa.z;
      const dist = Math.sqrt(dx * dx + dy * dy + dz * dz) || 1;
      const amount = (e.type === "speaker" ? clamp(-dy * .72, -44, 44) : bend) / dist;
      const mx = (pa.x + pb.x) * .5 - dy * amount;
      const my = (pa.y + pb.y) * .5 + dx * amount;
      const mz = (pa.z + pb.z) * .5 + nz;
      projectPoint(pa.x + (mx - pa.x) * .68, pa.y + (my - pa.y) * .68, pa.z + (mz - pa.z) * .68, camera, a);
      projectPoint(pb.x + (mx - pb.x) * .68, pb.y + (my - pb.y) * .68, pb.z + (mz - pb.z) * .68, camera, b);
      a.sx += (start.sx - start.ox) * .65;
      a.sy += (start.sy - start.oy) * .65;
      b.sx += (end.sx - end.ox) * .65;
      b.sy += (end.sy - end.oy) * .65;
    }

    let fiberLayer;
    const arrows = [];
    function drawFiberTracts() {
      const hasFocus = Boolean(focusId || routeList.length);
      const spotlightId = hoveredId || previewId || focusId;
      let batch = null;
      if (lines.length >= 1200) {
        if (fiberLayer === undefined) {
          // An embedded browser can reject WebGL context creation entirely.
          try { fiberLayer = createFiberLayer(); }
          catch { fiberLayer = null; }
        }
        if (fiberLayer?.begin(canvas.width, canvas.height, dpr, lines.length)) batch = fiberLayer;
      }
      arrows.length = 0;
      g.save();
      g.lineCap = g.lineJoin = "round";
      let dash = null;
      for (const tract of lines) {
        const { e, start, end, a, b, isRoute, isLit, direct, emphasis, accent } = tract;
        positionTract(tract);
        const isHoverLit = spotlightId && (e.source === spotlightId || e.target === spotlightId);
        const isDim = (hasFocus && !isLit) || (spotlightId && !isHoverLit && !isLit);
        const fade = depthBlur ? 1 - clamp((depthFocus - Math.min(start.sz, end.sz) - 32) / 1000, 0, .36) : 1;
        const lit = !isDim && (isLit || isHoverLit);
        const stroke = isDim ? .72 : !lit ? tract.lineWidth : isRoute ? 1.8 : direct ? 1.3 : 1.08;
        const alpha = fade * (isDim ? .9 * pal.edgeDimAlpha : !lit ? tract.baseAlpha : (isRoute ? .98 : direct ? .9 : .66) * emphasis);
        const halo = !lit ? 0 : isRoute ? 6 : direct ? 2.7 : 2.1;
        const haloAlpha = lit ? (isRoute ? .2 : .14) * emphasis * fade : 0;
        if (lit) {
          tract.arrowAlpha = .9 * fade;
          arrows.push(tract);
        }
        if (batch) {
          batch.push(tract, isDim && pal.edgeDim, stroke, alpha, halo, haloAlpha);
          continue;
        }
        if (dash !== tract.dash) g.setLineDash(dash = tract.dash);
        g.beginPath();
        g.moveTo(start.sx, start.sy);
        g.bezierCurveTo(a.sx, a.sy, b.sx, b.sy, end.sx, end.sy);
        if (isDim) {
          g.strokeStyle = pal.edgeDim;
        } else if (tract.ca === accent && tract.cb === accent) {
          g.strokeStyle = accent;
        } else {
          // During drift the same ramp is still valid to a few percent of
          // its length. The path itself always uses this frame's endpoints.
          const tolerance = paused || isRoute ? 0 : tract.tolerance;
          if (!tract.gradient || Math.abs(tract.gx - start.sx) > tolerance ||
              Math.abs(tract.gy - start.sy) > tolerance || Math.abs(tract.hx - end.sx) > tolerance ||
              Math.abs(tract.hy - end.sy) > tolerance) {
            tract.gx = start.sx; tract.gy = start.sy;
            tract.hx = end.sx; tract.hy = end.sy;
            tract.tolerance = Math.max(Math.abs(start.sx - end.sx), Math.abs(start.sy - end.sy)) * .035;
            const grad = g.createLinearGradient(start.sx, start.sy, end.sx, end.sy);
            grad.addColorStop(0, tract.ca);
            grad.addColorStop(.52, accent);
            grad.addColorStop(1, tract.cb);
            tract.gradient = grad;
          }
          g.strokeStyle = tract.gradient;
        }
        if (lit) {
          g.globalAlpha = haloAlpha;
          g.lineWidth = halo;
          g.stroke();
        }
        g.globalAlpha = alpha;
        g.lineWidth = stroke;
        g.stroke();
      }
      if (batch) batch.paint(g, width, height);
      g.setLineDash([]);
      for (const {start, end, a, b, isRoute, accent, arrowAlpha} of arrows) {
        const mx = (start.sx + 3 * (a.sx + b.sx) + end.sx) * .125;
        const my = (start.sy + 3 * (a.sy + b.sy) + end.sy) * .125;
        const tx = end.sx - start.sx + b.sx - a.sx;
        const ty = end.sy - start.sy + b.sy - a.sy;
        const len = Math.sqrt(tx * tx + ty * ty) || 1;
        const dx = tx * 3.5 / len, dy = ty * 3.5 / len;
        const x = mx - dx * .852525, y = my - dy * .852525;
        g.globalAlpha = arrowAlpha;
        g.strokeStyle = isRoute ? pal.colors.core : accent;
        g.lineWidth = 1.15;
        g.beginPath();
        g.moveTo(x - dy * .522687, y + dx * .522687);
        g.lineTo(mx, my);
        g.lineTo(x + dy * .522687, y - dx * .522687);
        g.stroke();
      }
      g.restore();
    }

    function drawRelationshipCaptions(occupied) {
      if (!focusId && !routeList.length) return;
      const groups = new Map();
      for (const edge of captionEdges) {
        const points = tracts.get(edge);
        if (!points) continue;
        const key = edge.type || "evidence";
        const item = groups.get(key) || { count: 0, x: 0, y: 0 };
        item.count += edge.multiplicity || 1;
        const mid = sampleTract(points, .5);
        item.x += mid.sx * (edge.multiplicity || 1);
        item.y += mid.sy * (edge.multiplicity || 1);
        groups.set(key, item);
      }

      const priority = [
        "companion", "companion_turn", "companion_person", "companion_memory",
        "companion_view", "companion_topic", "evidence", "reflection",
        "inference", "previous", "topic", "speaker", "reply", "import_owner",
      ];
      let placed = 0;
      g.save();
      g.font = `500 10px ${FONT_STACK}`;
      g.textBaseline = "middle";
      g.textAlign = "center";
      for (const key of priority) {
        const item = groups.get(key);
        if (!item || placed >= 5) continue;
        const meta = RELATION[key] || RELATION.evidence;
        const label = meta.label + (item.count > 1 ? ` ×${item.count}` : "");
        const textWidth = g.measureText(label).width;
        const w = textWidth + 16;
        const h = 20;
        const cx = item.x / item.count, cy = item.y / item.count;
        const candidate = [[0,-15],[0,15],[0,-35],[0,35],[-w*.6,-26],[w*.6,-26],
          [-w*.6,26],[w*.6,26],[0,-56],[0,56],[-w,0],[w,0]].find(([dx,dy]) => {
          const x = cx + dx, y = cy + dy;
          return x > w*.5 + 6 && x < width - drawerOffset - w*.5 - 6 &&
            y > (hud?.offsetHeight || 40) + 30 && y < height - (is3D ? 105 : 70) &&
            occupied.free(x - w*.5 - 3, y - 12, x + w*.5 + 3, y + 12);
        });
        if (!candidate) continue;
        const x = cx + candidate[0], y = cy + candidate[1];
        occupied.add(x - w*.5, y - 10, x + w*.5, y + 10);
        placed++;

        g.fillStyle = pal.labelBg;
        g.strokeStyle = pal.calloutBorder;
        g.lineWidth = .8;
        g.beginPath();
        g.roundRect(x - w * .5, y - h * .5, w, h, 6);
        g.fill();
        g.stroke();
        g.fillStyle = pal.colors[meta.tone] || pal.label;
        g.fillText(label, x, y + .2);
      }
      g.restore();
    }

    function sampleTract({ start, a, b, end }, t) {
      const v = 1 - t, w0 = v ** 3, w1 = 3 * v * v * t, w2 = 3 * v * t * t, w3 = t ** 3;
      return {
        sx: start.sx * w0 + a.sx * w1 + b.sx * w2 + end.sx * w3,
        sy: start.sy * w0 + a.sy * w1 + b.sy * w2 + end.sy * w3,
      };
    }

    // Clean matte synaptic impulse arcs sliding along bundled axon tracts
    function drawSignals() {
      if (paused) return;
      g.save();
      const isFocused = Boolean(focusId || routeList.length);
      const speed = isFocused ? 0.62 : 0.26;
      const elapsed = time - epoch;
      const batchSize = Math.max(12, Math.min(20, Math.ceil(signals.length / 6)));
      const batchCount = Math.ceil(signals.length / batchSize);
      const pulsePhase = (elapsed / .72) % Math.max(1, batchCount);
      const activeBatch = Math.floor(pulsePhase);
      const batchProgress = pulsePhase - activeBatch;

      const batched = isFocused && signals.length > 18;
      const first = batched ? activeBatch * batchSize : 0;
      const last = batched ? Math.min(signals.length, first + batchSize) : signals.length;
      for (let index = first; index < last; index++) {
        const s = signals[index];
        const tract = tracts.get(s.edge);
        if (!tract) continue;
        const fieldSpeed = isFocused ? 1 : pts.get(s.edge.target)?.baseX > 0 ? 1.18 : .82;
        const rawCycle = batched
          ? batchProgress * 1.13 + ((index % batchSize) / batchSize) * .16
          : (elapsed * speed * fieldSpeed + (isFocused ? -s.hop * 0.4 : s.hop * 1.45)) % 1.44;
        const cycle = rawCycle < 0 ? rawCycle + 1.44 : rawCycle;
        if (cycle < 0 || cycle > 1) continue;

        const u = s.reverse ? 1 - cycle : cycle;
        const tailU = s.reverse ? Math.min(1, u + 0.12) : Math.max(0, u - 0.12);
        const head = sampleTract(tract, u);
        const tail = sampleTract(tract, tailU);

        const fade = Math.sin(cycle * Math.PI);
        const col = pal.colors[s.tintKey] || pal.colors.memory;
        const rgb = hexRgb(col);

        glow(head.sx, head.sy, isFocused ? 8 : 5.5, rgb, fade * (isFocused ? .14 : .15));
        const grad = g.createLinearGradient(tail.sx, tail.sy, head.sx, head.sy);
        grad.addColorStop(0, `rgba(${rgb}, 0)`);
        grad.addColorStop(1, `rgba(${rgb}, ${(fade * (isFocused ? 0.72 : 0.62)).toFixed(3)})`);
        g.strokeStyle = grad;
        g.lineWidth = isFocused ? 2.2 : 1.5;
        g.lineCap = "round";
        g.beginPath();
        g.moveTo(tail.sx, tail.sy);
        g.lineTo(head.sx, head.sy);
        g.stroke();

        g.globalAlpha = fade * (isFocused ? 0.82 : 0.72);
        g.fillStyle = col;
        g.beginPath();
        g.arc(head.sx, head.sy, isFocused ? 2.4 : 1.7, 0, Math.PI * 2);
        g.fill();
        g.globalAlpha = 1;
      }
      g.restore();
    }

    function drawRipples() {
      if (!ripples.length) return;
      g.save();
      ripples = ripples.filter((rp) => {
        const age = time - rp.born;
        if (age < 0) return true;
        if (age > rp.life) return false;
        const t = age / rp.life;
        const ease = 1 - (1 - t) ** 3;
        const pr = rp.screen || projectPoint(rp.x, rp.y, rp.z);
        const rad = (8 + rp.maxR * ease) * clamp(pr.scale, 0.6, 1.4);
        const rgb = hexRgb(pal.colors[rp.tintKey] || pal.colors.memory);
        g.strokeStyle = `rgba(${rgb}, ${((1 - t) * 0.55).toFixed(3)})`;
        g.lineWidth = 1.15;
        g.beginPath();
        g.arc(pr.sx, pr.sy, rad, 0, Math.PI * 2);
        g.stroke();
        return true;
      });
      g.restore();
    }

    // Studio-lit 3D matte ceramic / anodized aluminum fill helper (sculptural volume, zero neon!)
    function studioFill(g, sx, sy, r, hex) {
      const grad = g.createRadialGradient(
        sx - r * 0.32,
        sy - r * 0.34,
        r * 0.08,
        sx,
        sy,
        r * 1.15,
      );
      grad.addColorStop(0, shadeHex(hex, dark ? .19 : .14));
      grad.addColorStop(0.58, hex);
      grad.addColorStop(1, shadeHex(hex, dark ? -.22 : -.19));
      return grad;
    }

    // Precision 3D node marks distinguish each record category.
    function drawNodeHalo(n, sx, sy, r, hex, isSelected, isHovered) {
      if (!n.core && n.type !== "person" && n.type !== "companion" && !isSelected && !isHovered) return;
      const breath = .95 + .05 * Math.sin(time * 1.6 + pts.get(n.id).seed);
      const halo = Math.max(18, r * 3.3) * breath;
      glow(sx, sy, halo, hexRgb(hex), isSelected || isHovered ? .28 : dark ? .17 : .10, r * .3);
      if (n.type === "companion") {
        glow(sx, sy, halo * .76, hexRgb(pal.colors.memory), isSelected || isHovered ? .16 : dark ? .075 : .04, r * .16);
      }
    }

    function drawNodeGlyph(g, n, sx, sy, r, hex, isSelected, isHovered) {
      if (n.type === "source" && r < 4.6 && !isSelected && !isHovered) {
        const reply = n.role === "assistant";
        g.beginPath();
        g.roundRect(sx - r, sy - r, r * 2, r * 2, r * .49);
        g.fillStyle = reply ? pal.innerCut : hex;
        g.fill();
        if (reply) {
          g.lineWidth = 1;
          g.strokeStyle = hex;
          g.stroke();
        }
        return;
      }

      const rgb = hexRgb(hex);
      // Physical ground shadow
      g.save();
      g.fillStyle = pal.nodeShadow;
      g.beginPath();
      g.arc(sx, sy + (dark ? 2.1 : 1.8), r * 0.96, 0, Math.PI * 2);
      g.fill();
      g.restore();

      const fill = studioFill(g, sx, sy, r, hex);

      if (n.type === "companion") {
        // A paired, silver-and-rose double orbit is unique to the companion
        // integration; its warm center is the shared provenance anchor.
        const orbit = r + Math.max(3.5, r * .34);
        g.beginPath();
        g.arc(sx, sy, orbit, .16, Math.PI * 1.84);
        g.strokeStyle = `rgba(${hexRgb(pal.colors.companion)}, ${isSelected || isHovered ? .9 : .56})`;
        g.lineWidth = 1.3;
        g.stroke();
        g.beginPath();
        g.arc(sx, sy, orbit, Math.PI * 1.16, Math.PI * 1.84);
        g.strokeStyle = `rgba(${hexRgb(pal.colors.core)}, ${isSelected || isHovered ? .92 : .72})`;
        g.lineWidth = 1.2;
        g.stroke();

        g.beginPath();
        g.ellipse(sx - r * .23, sy, r * .64, r * .73, -.22, 0, TAU);
        g.strokeStyle = pal.colors.memory;
        g.lineWidth = Math.max(1.3, r * .14);
        g.stroke();
        g.beginPath();
        g.ellipse(sx + r * .23, sy, r * .64, r * .73, .22, 0, TAU);
        g.strokeStyle = pal.colors.companion;
        g.lineWidth = Math.max(1.3, r * .14);
        g.stroke();

        g.beginPath();
        g.arc(sx, sy, Math.max(1.35, r * .16), 0, TAU);
        g.fillStyle = pal.colors.core;
        g.fill();
        g.beginPath();
        g.arc(sx - r * .67, sy, Math.max(1.1, r * .095), 0, TAU);
        g.fillStyle = pal.colors.memory;
        g.fill();
        g.beginPath();
        g.arc(sx + r * .67, sy, Math.max(1.1, r * .095), 0, TAU);
        g.fillStyle = pal.colors.companion;
        g.fill();
      } else if (n.core) {
        // Core Hippocampal Nucleus: precision compass ring + sculpted gold rounded hexagon + star emblem
        const ringR = r + 4.8;
        g.beginPath();
        g.arc(sx, sy, ringR, 0, Math.PI * 2);
        g.fillStyle = `rgba(${rgb}, ${dark ? 0.13 : 0.11})`;
        g.fill();
        g.strokeStyle = `rgba(${rgb}, ${isSelected || isHovered ? 0.92 : 0.56})`;
        g.lineWidth = 1.05;
        g.stroke();

        g.beginPath();
        for (let k = 0; k < 4; k++) {
          const a = (k * Math.PI) / 2;
          g.moveTo(sx + Math.cos(a) * (ringR - 1.5), sy + Math.sin(a) * (ringR - 1.5));
          g.lineTo(sx + Math.cos(a) * (ringR + 2.1), sy + Math.sin(a) * (ringR + 2.1));
        }
        g.strokeStyle = hex;
        g.lineWidth = 1.15;
        g.stroke();

        traceRoundedPolygon(g, 6, sx, sy, r * 1.06, -Math.PI / 6, r * 0.28);
        g.fillStyle = fill;
        g.fill();

        const k = r * 0.42;
        g.beginPath();
        g.moveTo(sx, sy - k);
        g.lineTo(sx + k * 0.52, sy - k * 0.14);
        g.lineTo(sx + k, sy);
        g.lineTo(sx + k * 0.52, sy + k * 0.14);
        g.lineTo(sx, sy + k);
        g.lineTo(sx - k * 0.52, sy + k * 0.14);
        g.lineTo(sx - k, sy);
        g.lineTo(sx - k * 0.52, sy - k * 0.14);
        g.closePath();
        g.fillStyle = pal.innerCut;
        g.fill();
      } else if (n.type === "memory") {
        // Memory: sculpted emerald 3D rounded hexagon with precision inner ring
        traceRoundedPolygon(g, 6, sx, sy, r * 1.06, -Math.PI / 6, r * 0.28);
        g.fillStyle = fill;
        g.fill();

        g.beginPath();
        g.arc(sx, sy, r * 0.44, 0, Math.PI * 2);
        g.fillStyle = pal.innerCut;
        g.fill();

        g.beginPath();
        g.arc(sx, sy, Math.max(1.6, r * 0.21), 0, Math.PI * 2);
        g.fillStyle = hex;
        g.fill();
      } else if (n.type === "view") {
        // View / Perspective: sculpted indigo/rose 3D orb with Bauhaus eye-ring bezel
        if (n.mode === "inferred") {
          g.beginPath();
          g.arc(sx, sy, r + 3.2, 0, Math.PI * 2);
          g.setLineDash([2.8, 2.4]);
          g.strokeStyle = `rgba(${rgb}, 0.78)`;
          g.lineWidth = 1.25;
          g.stroke();
          g.setLineDash([]);
        }
        g.beginPath();
        g.arc(sx, sy, r, 0, Math.PI * 2);
        g.fillStyle = fill;
        g.fill();

        g.beginPath();
        g.arc(sx, sy, r * 0.54, 0, Math.PI * 2);
        g.strokeStyle = pal.innerCut;
        g.lineWidth = Math.max(1.4, r * 0.22);
        g.stroke();
      } else if (n.type === "topic") {
        // Topic: sculpted terracotta double-disc crown beacon
        g.beginPath();
        g.arc(sx, sy, r * 1.1, 0, Math.PI * 2);
        g.fillStyle = `rgba(${rgb}, ${dark ? 0.2 : 0.16})`;
        g.fill();
        g.strokeStyle = hex;
        g.lineWidth = 1.65;
        g.stroke();

        g.beginPath();
        g.arc(sx, sy, r * 0.54, 0, Math.PI * 2);
        g.fillStyle = fill;
        g.fill();
      } else if (n.type === "person") {
        // A rose diamond is exclusively a human speaker.
        traceRoundedPolygon(g, 4, sx, sy, r * 1.18, 0, r * 0.25);
        g.fillStyle = fill;
        g.fill();
        traceRoundedPolygon(g, 4, sx, sy, r * 0.44, 0, r * 0.12);
        g.fillStyle = pal.innerCut;
        g.fill();
      } else {
        // Preserve both halves of a turn, with a hollow tile for her reply.
        const s = r * 0.96;
        g.beginPath();
        g.roundRect(sx - s, sy - s, s * 2, s * 2, 2.6);
        if (n.role === "assistant") {
          g.strokeStyle = hex;
          g.lineWidth = clamp(s * .28, 1.2, 2);
          g.stroke();
        }
        g.fillStyle = n.role === "assistant" ? pal.innerCut : fill;
        g.fill();
        g.beginPath();
        g.arc(sx, sy, Math.max(1.2, s * 0.34), 0, Math.PI * 2);
        g.fillStyle = n.role === "assistant" ? hex : pal.innerCut;
        g.fill();
      }

      // Precision segmented focus reticle (rotates calmly on focus/hover — zero neon!)
      if (isSelected || isHovered) {
        const rr = r + (n.core ? 9.5 : n.type === "companion" ? Math.max(5, r * .58) : 7);
        const rot = time * (isSelected ? 0.55 : 0.3);
        g.save();
        g.strokeStyle = hex;
        g.globalAlpha = isSelected ? 0.92 : 0.65;
        g.lineWidth = isSelected ? 1.45 : 1.15;
        for (let k = 0; k < 4; k++) {
          const a0 = rot + (k * Math.PI) / 2 + 0.22;
          const a1 = rot + ((k + 1) * Math.PI) / 2 - 0.22;
          g.beginPath();
          g.arc(sx, sy, rr, a0, a1);
          g.stroke();
        }
        g.restore();
      }
    }

    // A live Canvas filter can allocate a full render layer for *each* fill
    // and stroke. Bake depth into small reusable tiles, never the main canvas.
    // The projected radius, depth alpha, halos and focus rings stay continuous.
    const glyphTiles = new Map(), labelTiles = new Map();
    const scratch = document.createElement("canvas");
    const scratchCtx = scratch.getContext("2d", { willReadFrequently: true });
    function clearTiles() {
      glyphTiles.clear();
      labelTiles.clear();
    }

    function makeTile(cache, key, w, h, blur, paint) {
      const tile = document.createElement("canvas");
      const factor = 2;
      tile.width = Math.ceil(w * factor);
      tile.height = Math.ceil(h * factor);
      const dest = tile.getContext("2d", { willReadFrequently: true });
      if (blur) {
        scratch.width = tile.width;
        scratch.height = tile.height;
      }
      const ctx = blur ? scratchCtx : dest;
      ctx.setTransform(factor, 0, 0, factor, tile.width / 2, tile.height / 2);
      paint(ctx);
      if (blur) {
        dest.filter = "blur(" + (blur * factor / dpr) + "px)";
        dest.drawImage(scratch, 0, 0);
      }
      if (cache.size >= (cache === glyphTiles ? 256 : 96)) cache.delete(cache.keys().next().value);
      cache.set(key, tile);
      return tile;
    }

    function glyphType(n) {
      if (n.core) return 1;
      if (n.type === "memory") return 2;
      if (n.type === "view") return n.mode === "inferred" ? 3 : 4;
      if (n.type === "person") return 5;
      if (n.type === "topic") return 6;
      if (n.type === "companion") return 7;
      return n.role === "assistant" ? 8 : 9;
    }

    function drawMemberClouds() {
      if (!hasGroups || dimBlend < .01 || focusId || routeList.length) return;
      g.save();
      const spotlight = hoveredId || previewId;
      const top = upperInset() - 14, bottom = height - 80, right = width - drawerOffset;
      for (const mark of depthOrder) {
        const {cloud, pr, hex, n} = mark;
        if (!cloud || !pr.inFrame || (spotlight && spotlight !== n.id)) continue;
        const extent = (n.branchOrder != null ? 35 : 49) * (compact ? .68 : 1);
        const hot = spotlight === n.id;
        const step = compact ? 2 : 1;
        const offsetX = pr.sx - pr.ox, offsetY = pr.sy - pr.oy;
        g.fillStyle = hex;
        for (let i=0; i<cloud.length; i+=step) {
          const m = cloud[i], q = m.point;
          projectPoint(pr.x + m.x * extent, pr.y + m.y * extent * 1.35,
            pr.z + m.z * extent * 2, camera, q);
          const x = q.sx + offsetX, y = q.sy + offsetY;
          const dx = x-pr.sx, dy = y-pr.sy;
          const fade = Math.min(1, (Math.sqrt(dx*dx+dy*dy) - pr.r - 2) / 10,
            (y-top)/28, (bottom-y)/28, x/24, (right-x)/24);
          if (fade <= 0) continue;
          const near = clamp(.52 + q.sz / 650, .12, 1);
          const size = m.weight * (.72 + .92 * near) * (compact ? .78 : 1);
          g.globalAlpha = dimBlend * fade * (hot ? .85 : compact ? .43 : .53) * (.32 + near * .68);
          g.beginPath();
          g.arc(x,y,size,0,TAU);
          g.fill();
        }
      }
      g.restore();
    }

    // A group is a larger version of its own mark, not a different kind
    // of node. Keep the centre detail free and tuck the count below it.
    function paintCluster(mark, r, hot, blur, alpha) {
      const {n, pr, hex} = mark;
      const x = pr.sx, y = pr.sy - Math.max(4, r * .25);
      const radius = r * (n.core || n.type === "source" ? .59 : .7);
      paintGlyph(mark, x, y, radius, hot, blur);

      // The count is a control, independent of the optical focus plane.
      g.globalAlpha = alpha;
      const text = String(n.count);
      const size = clamp(Math.round(r * .58), 9, 12);
      const w = Math.min(r * 2 + 3, Math.max(17, text.length * size * .6 + 9));
      const h = size + 4, cy = pr.sy + r + 3 - h / 2;
      pr.badgeY = cy;
      pr.badgeHalfW = w / 2;
      pr.badgeHalfH = h / 2;
      g.save();
      g.beginPath();
      g.roundRect(x - w / 2, cy - h / 2, w, h, h / 2);
      g.fillStyle = hot ? hex : pal.matte;
      g.fill();
      g.strokeStyle = "rgba(" + hexRgb(hex) + "," + (hot ? 1 : .63) + ")";
      g.lineWidth = 1;
      g.stroke();
      g.font = "600 " + size + "px " + FONT_STACK;
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.fillStyle = hot ? pal.innerCut : hex;
      g.fillText(text, x, cy + .5, w - 5);
      g.restore();
    }

    function paintGlyph(mark, x, y, r, hovered, blur) {
      const {n, hex, selected} = mark;
      drawNodeHalo(n, x, y, r, hex, selected, hovered);
      const soft = blur > .72 ? Math.round(blur * 5) / 5 : 0;
      if (selected || hovered || (!soft && (activeIds.size < 180 || n.core || n.type === "companion"))) {
        drawNodeGlyph(g, n, x, y, r, hex, selected, hovered);
        return;
      }
      const radius = Math.max(n.type === "source" && r >= 4.6 ? 5 : .5, Math.round(r * 2) / 2);
      const key = mark.tileType * 1024 + radius * 32 + Math.round(soft * 5);
      let tile = glyphTiles.get(key);
      if (!tile) {
        const padding = (n.core || n.type === "companion" ? 9 : 5) + Math.ceil(soft * 3);
        const side = 2 * (radius + padding);
        tile = makeTile(glyphTiles, key, side, side, soft, ctx =>
          drawNodeGlyph(ctx, n, 0, 0, radius, hex, false, false));
      }
      const half = tile.width * .25 * r / radius;
      g.drawImage(tile, x - half, y - half, half * 2, half * 2);
    }

    // Exact box tests in nearby 32px cells. The old all-pairs scan became
    // quadratic when every possible label position in the middle was busy.
    const labelGrid = {
      cells: [], cols: 0, rows: 0, pool: [], count: 0,
      reset() {
        this.cols = Math.ceil(width / 32);
        this.rows = Math.ceil(height / 32);
        this.count = 0;
        for (const cell of this.cells) if (cell) cell.length = 0;
      },
      add(l, t, r, b) {
        if (r < 0 || b < 0 || l >= width || t >= height) return;
        const rect = this.pool[this.count] ||= [0, 0, 0, 0];
        this.count++;
        rect[0] = l; rect[1] = t; rect[2] = r; rect[3] = b;
        const right = Math.min(this.cols - 1, Math.floor(r / 32));
        const bottom = Math.min(this.rows - 1, Math.floor(b / 32));
        for (let y = Math.max(0, Math.floor(t / 32)); y <= bottom; y++) {
          for (let x = Math.max(0, Math.floor(l / 32)); x <= right; x++) {
            (this.cells[y * this.cols + x] ||= []).push(rect);
          }
        }
      },
      free(l, t, r, b) {
        const right = Math.floor(r / 32), bottom = Math.floor(b / 32);
        for (let y = Math.floor(t / 32); y <= bottom; y++) {
          for (let x = Math.floor(l / 32); x <= right; x++) {
            const cell = this.cells[y * this.cols + x];
            if (!cell) continue;
            for (let i = 0; i < cell.length; i++) {
              const box = cell[i];
              if (r > box[0] && l < box[2] && b > box[1] && t < box[3]) return false;
            }
          }
        }
        return true;
      },
    };
    const labelWidths = [new Map(), new Map()];
    const labelFonts = ["400 11px " + FONT_STACK, "500 12px " + FONT_STACK];

    const labelCandidates = [];
    function drawNodesAndLabels() {
      const hasFocus = Boolean(focusId || routeList.length);
      const spotlightId = !hasFocus ? hoveredId || previewId : "";
      labelCandidates.length = 0;
      labelGrid.reset();
      g.save();
      const adjacent = spotlightId ? new Set(marks.find(m => m.id === spotlightId)?.links) : null;
      for (const mark of depthOrder) {
        const {id, n, p, pr, selected: isSelected} = mark;
        const isHovered = id === hoveredId || id === previewId;
        const isNearbyFocus = focusId && (id === focusId || reached.has(id));
        const isNearbyHover = spotlightId && (id === spotlightId || adjacent.has(mark));

        const isMuted = (hasFocus && !isNearbyFocus && !routeIds.has(id)) || (spotlightId && !isNearbyHover);
        const depthAlpha = isSelected || isHovered ? 1 : n.members
          ? clamp(1 - dimBlend * .10 + pr.sz / 780, .56, 1) : clamp(.89 + pr.sz / 1350, .60, 1);
        const blur = depthBlur && !isSelected && !isHovered ?
          (n.members ? Math.min(1.2, pr.blur * .8) : pr.blur) : 0;
        const r = n.type === "companion" ? (pr.glyphR || Math.max(pr.r, 13)) : pr.r;

        const quoteAlpha = n.type === "source" && !isHovered && !isSelected && !isNearbyFocus &&
          !isNearbyHover && activeIds.size > 100 ? .78 + .08 * Math.sin(time * 1.5 + p.seed) : 1;
        g.globalAlpha = (isMuted ? .14 * depthAlpha : depthAlpha * quoteAlpha) *
          (blur ? 1 - Math.min(.2, blur * .06) : 1);
        if (n.members) paintCluster(mark, r, isHovered, blur, isMuted ? .14 : 1);
        else paintGlyph(mark, pr.sx, pr.sy, r, isHovered, blur);

        const guard = n.type === "companion" ? pr.glyphR + 10 : pr.r + (n.members ? 6 : n.core ? 7 : 3);
        labelGrid.add(pr.sx - guard, pr.sy - guard, pr.sx + guard, pr.sy + guard);
        if (n.members && !n.caption) continue;
        if (!n.members && !isSelected && !isHovered && n.type === "source" && activeIds.size > 15 && zoom < 1.85) continue;
        if (!isMuted && blur < 2.25 && pr.sx > 24 && pr.sx < width - drawerOffset - 24 && pr.sy > 54 && pr.sy < height - 58) {
          const priority =
            (isSelected ? 2000 : isHovered ? 1500 : 0) +
            (n.type === "companion" ? 440 : n.core ? 320 : 0) +
            (n.type === "memory" || n.type === "view" ? 130 : n.type === "person" ? 115 : n.type === "topic" ? 105 : 22) +
            pr.sz * 0.2 +
            p.degree * 7;
          mark.priority = priority;
          mark.isHovered = isHovered;
          mark.depthAlpha = depthAlpha;
          labelCandidates.push(mark);
        }
      }

      g.restore();
      labelCandidates.sort((a, b) => b.priority - a.priority);
      const maxLabels = hasGroups ? (compact ? 14 : 32) : zoom < 0.78 ? 14 : zoom < 1.05 ? 24 : 36;
      const labelTop = upperInset() - 4;
      if (atlasBar && !atlasBar.hidden)
        labelGrid.add(0, 0, atlasBar.offsetWidth + 25, atlasBar.offsetTop + atlasBar.offsetHeight + 3);
      let drawn = 0;

      g.save();
      g.textAlign = "center";
      g.textBaseline = "middle";

      for (const item of labelCandidates) {
        const { n, pr, text, depthAlpha, selected: isSelected, isHovered, hex } = item;
        const r = pr.glyphR;
        if (!isSelected && !isHovered && drawn >= maxLabels) break;
        const fontSize = isSelected || isHovered || n.type === "person" || n.core ? 12 : 11;
        const font = labelFonts[fontSize - 11], widths = labelWidths[fontSize - 11];
        let tw = widths.get(text);
        if (tw == null) {
          g.font = font;
          tw = g.measureText(text).width;
          widths.set(text, tw);
        }
        const half = tw / 2 + 6;
        const dx = r + half + (n.core ? 10 : 5);
        const dy = r + (n.type === "companion" ? 22 : n.core ? 19 : 15);
        let lx = pr.sx, ly = pr.sy + dy, fits = false;
        for (let side = 0; side < 4; side++) {
          const x = pr.sx + (side < 2 ? 0 : side === 2 ? dx : -dx);
          const y = pr.sy + (side > 1 ? 0 : side === 0 ? dy : -dy);
          if (x - half <= 5 || y - 9 <= labelTop || x + half >= width - drawerOffset - 5 ||
              y + 9 >= height - (is3D ? 94 : 56) || !labelGrid.free(x - half, y - 9, x + half, y + 9)) continue;
          lx = x; ly = y; fits = true; break;
        }
        if (!fits && !isSelected && !isHovered && n.type !== "companion") continue;
        labelGrid.add(lx - half, ly - 9, lx + half, ly + 9);
        g.font = font;
        drawn++;

        const blur = depthBlur && !n.members && !isSelected && !isHovered ? pr.blur : 0;
        g.globalAlpha = (isSelected || isHovered ? 1 : clamp(depthAlpha, .90, 1)) * (blur ? 1 - Math.min(.28, blur * .09) : 1);

        const pw = tw + (isSelected || isHovered ? 12 : 8);
        const ph = fontSize + (isSelected || isHovered ? 6 : 4);
        const ink = n.type === "person" || n.core ? hex : isSelected || isHovered ? pal.label : pal.labelSub;
        if (blur > .88) {
          const soft = Math.round(blur * .78 * 5) / 5;
          const key = [fontSize, ink, soft, text].join(":");
          const tile = labelTiles.get(key) || makeTile(labelTiles, key, pw + 12, ph + 12, soft, ctx => {
            ctx.font = g.font;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillStyle = pal.labelBg;
            ctx.beginPath();
            ctx.roundRect(-pw * .5, -ph * .5, pw, ph, 4);
            ctx.fill();
            ctx.fillStyle = ink;
            ctx.fillText(text, 0, 0);
          });
          g.drawImage(tile, lx - tile.width / 4, ly - tile.height / 4, tile.width / 2, tile.height / 2);
          continue;
        }
        g.fillStyle = pal.labelBg;
        g.beginPath();
        g.roundRect(lx - pw * 0.5, ly - ph * 0.5, pw, ph, isSelected || isHovered ? 6 : 4);
        g.fill();
        if (isSelected || isHovered) {
          g.strokeStyle = `rgba(${hexRgb(hex)}, 0.48)`;
          g.lineWidth = 0.95;
          g.stroke();
        }

        g.fillStyle = ink;
        g.fillText(text, lx, ly);
      }
      g.restore();
      return labelGrid;
    }

    // A pair separated in depth can still share one pixel in profile. Relax
    // only the projected marks, never the underlying position or score. A
    // local grid and a short warm start avoid flicker during slow rotation.
    const onCanvas = [], largeMarks = [];
    // Linked buckets avoid a fresh Map + hundreds of arrays per solver pass.
    // Insert wide rings last so they never dictate the search radius of all
    // the little quotes. Far-away hash collisions are rejected by distance.
    let heads = new Int32Array(2 ** Math.ceil(Math.log2(Math.max(2048, nodes.length * 4))));
    let links = new Int32Array(nodes.length);
    function projectNodes() {
      const room = width - drawerOffset;
      const list = onCanvas;
      list.length = largeMarks.length = 0;
      for (const mark of marks) {
        const {id, pr: q, p, companion, selected} = mark;
        const oldX = q.sx - q.ox, oldY = q.sy - q.oy;
        projectNode(p, camera, q);
        const hover = id === hoveredId || id === previewId;
        const scale = selected ? 1.15 : hover ? 1.12 : 1;
        const base = mark.base * q.scale;
        q.r = (mark.n.members ? mark.minimum * clamp(q.persp, compact ? .84 : .75, compact ? 1.21 : 1.38) :
          clamp(base, mark.minimum, Math.min(17, Math.max(mark.maximum, base * .65)))) * scale;
        q.glyphR = companion ? Math.max(q.r, 17) : q.r;
        q.guard = companion ? q.glyphR + Math.max(10.5, q.glyphR * .68) :
          q.r + mark.clearance * (.25 + density * .019);
        q.footprint = companion ? q.guard : q.r + (mark.n.members ? 4 : .2);
        const anchored = companion || id === dragNodeId || id === followNode || hover || selected;
        q.weight = anchored ? 0 : mark.weight;
        q.ox = q.sx;
        q.oy = q.sy;
        if (anchored || !paused) {
          const stickiness = anchored ? 1 : .78;
          q.sx += oldX * stickiness;
          q.sy += oldY * stickiness;
        }
        q.blur = 0;
        q.inFrame = false;
        if (!followFit && (q.sx < -48 || q.sx > room + 48 || q.sy < -48 || q.sy > height + 48)) continue;
        q.inFrame = true;
        if (q.guard <= 8) list.push(q);
        else largeMarks.push(q);
      }
      for (const q of largeMarks) list.push(q);
      const passes = paused ? (compact ? 36 : 18) : list.length > 1200 ? 4 : list.length > 400 ? 10 : 7;
      // A full spacing margin may not fit on narrow screens or in profile.
      // Give stationary views extra passes only for actual glyph overlap.
      const settle = paused ? 10 : compact ? 2 : 0;
      for (let pass = 0; pass < passes + settle; pass++) {
        let moved = false, maxGuard = 0;
        heads.fill(-1);
        for (let i = 0; i < list.length; i++) {
          const q = list[i], radius = q.guard + maxGuard;
          const left = Math.floor((q.sx - radius) / 16), right = Math.floor((q.sx + radius) / 16);
          const top = Math.floor((q.sy - radius) / 16), bottom = Math.floor((q.sy + radius) / 16);
          for (let h = top; h <= bottom; h++) for (let k = left; k <= right; k++) {
            let j = heads[(h * 101 + k) & (heads.length - 1)];
            for (; j >= 0; j = links[j]) {
              const u = list[j], dx = q.sx - u.sx, dy = q.sy - u.sy;
              const dist2 = dx * dx + dy * dy;
              const gap = pass < passes ? q.guard + u.guard : q.footprint + u.footprint;
              if (dist2 >= gap * gap || !(q.weight + u.weight)) continue;
              const dist = Math.sqrt(dist2);
              const push = (gap - dist) * .96 / (q.weight + u.weight);
              const tx = dist ? dx * push / dist : push, ty = dist ? dy * push / dist : 0;
              q.sx += tx * q.weight;
              q.sy += ty * q.weight;
              u.sx -= tx * u.weight;
              u.sy -= ty * u.weight;
              moved ||= push > .1;
            }
          }
          const key = (Math.floor(q.sy / 16) * 101 + Math.floor(q.sx / 16)) & (heads.length - 1);
          links[i] = heads[key];
          heads[key] = i;
          maxGuard = Math.max(maxGuard, q.guard);
        }
        if (!moved) break;
      }
      if (followFit && list.length) {
        const fitTop = upperInset();
        const fitBottom = is3D ? 91 : 60;
        const left = 18, right = Math.max(left + 120, room - 18);
        const safeBottom = height - fitBottom;
        let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
        for (const {pr: q, companion} of marks) {
          const r = companion ? q.glyphR + Math.max(6, q.glyphR * .62) + 2 : q.r;
          minX = Math.min(minX, q.sx - r); maxX = Math.max(maxX, q.sx + r);
          minY = Math.min(minY, q.sy - r);
          maxY = Math.max(maxY, q.sy + (companion ? q.glyphR + 43 : r));
        }
        const spanX = Math.max(1, maxX - minX), spanY = Math.max(1, maxY - minY);
        const fitScale = clamp(Math.min(1, (right - left) / spanX, (safeBottom - fitTop) / spanY), .1, 1);
        if (fitScale < .999) {
          const centerX = (minX + maxX) * .5, centerY = (minY + maxY) * .5;
          const targetX = (left + right) * .5, targetY = (fitTop + safeBottom) * .5;
          for (const {pr: q, companion} of marks) {
            q.sx = targetX + (q.sx - centerX) * fitScale;
            q.sy = targetY + (q.sy - centerY) * fitScale;
            q.ox = targetX + (q.ox - centerX) * fitScale;
            q.oy = targetY + (q.oy - centerY) * fitScale;
            q.scale *= fitScale;
            q.r *= fitScale;
            q.glyphR *= fitScale;
            q.guard = companion ? q.glyphR + Math.max(10.5, q.glyphR * .68) : q.guard * fitScale;
          }
          camera.cx = targetX + (camera.cx - centerX) * fitScale;
          camera.cy = targetY + (camera.cy - centerY) * fitScale;
          camera.scale *= fitScale;
        }
      }
      showScale(targetZoom * (camera.scale / zoom));
      depthOrder.sort((a, b) => a.pr.sz - b.pr.sz);
      depthFocus = 0;
      if (depthBlur && list.length) {
        let rank = Math.floor(list.length * .68);
        for (const {pr} of depthOrder) {
          if (pr.inFrame && rank-- === 0) { depthFocus = pr.sz; break; }
        }
        for (const q of list) q.blur = clamp((depthFocus - q.sz - 32) / 200, 0, 1.8);
      }
    }

    function drawFrame() {
      if (disposed || !g) return;
      resize();

      camera = viewAt(rotY, rotX, dimBlend, (width - drawerOffset) / 2 + panX,
        height / 2 + panY, zoom);
      if (sceneDirty) prepareScene();
      projectNodes();

      g.save();
      g.setTransform(dpr, 0, 0, dpr, 0, 0);

      drawBackground();
      drawMemberClouds();
      drawFiberTracts();
      drawSignals();
      drawRipples();
      const occupied = drawNodesAndLabels();
      drawRelationshipCaptions(occupied);

      g.restore();
    }

    function loop(ts) {
      rafId = 0;
      if (disposed) return;
      const dt = lastTs == null ? 0.016 : Math.min(0.05, Math.max(0.001, (ts - lastTs) / 1000));
      lastTs = ts;
      if (!paused) time += dt;
      stepSimulation(dt);
      drawFrame();

      const stillMoving =
        Math.abs(targetRotY - rotY) > 0.0005 ||
        Math.abs(targetRotX - rotX) > 0.0005 ||
        Math.abs(targetPanX - panX) > 0.1 ||
        Math.abs(targetPanY - panY) > 0.1 ||
        Math.abs(targetZoom - zoom) > 0.001 ||
        Math.abs(targetDrawerOffset - drawerOffset) > 0.2 ||
        Math.abs((is3D ? 1 : 0) - dimBlend) > 0.003 ||
        (!paused && ripples.length > 0);

      if (onscreen && !document.hidden && (!paused || stillMoving)) {
        rafId = requestAnimationFrame(loop);
      } else {
        lastTs = null;
      }
    }

    function wake() {
      if (!rafId && !disposed && onscreen && !document.hidden) {
        lastTs = null;
        rafId = requestAnimationFrame(loop);
      }
    }

    function hitTest(sx, sy) {
      let best = null;
      let bestScore = Infinity;
      for (const { id, pr, companion, n } of marks) {
        // Count pills extend past the round picking area at their lower
        // corners. Pressing any part of a pill opens its own group.
        if (n.members && Math.abs(sx - pr.sx) <= pr.badgeHalfW &&
            Math.abs(sy - pr.badgeY) <= pr.badgeHalfH) return id;
        const hitR = companion
          ? Math.max(9, (pr.glyphR || pr.r || 5) + Math.max(6, (pr.glyphR || 0) * .58) + 2)
          : Math.max(9, (pr.r || 5) + 5);
        const dx = pr.sx - sx, dy = pr.sy - sy;
        const d = dx * dx + dy * dy;
        if (d <= hitR * hitR && d < bestScore) {
          bestScore = d;
          best = id;
        }
      }
      return best;
    }

    function moveNodeByScreenDelta(id, dx, dy) {
      const p = pts.get(id);
      const pr = projected.get(id);
      if (!p || !pr) return;
      followFit = autoOrbit = false;
      followNode = "";
      const invScale = 1 / Math.max(.01, pr.scale);
      const wx = dx * invScale / camera.stretch;
      const wy = dy * invScale;

      const { cosY, sinY, cosX, sinX } = camera;

      const dX = wx * cosY - wy * sinX * sinY;
      const dY = wy * cosX;
      const dZ = (-wx * sinY - wy * sinX * cosY) * dimBlend;

      p.x += dX;
      p.y += dY;
      p.z += dZ;
      p.baseX = p.x;
      p.baseY = p.y;
      p.baseZ = p.z;

      for (const e of activeEdges) {
        const otherId = e.source === id ? e.target : e.target === id ? e.source : null;
        if (!otherId) continue;
        const op = pts.get(otherId);
        if (!op) continue;
        op.vx += dX * 0.14;
        op.vy += dY * 0.14;
        op.vz += dZ * 0.14;
      }
      wake();
    }

    const onTheme = () => {
      const next = isDark();
      if (dark === next) return;
      dark = next;
      pal = palette(dark, stage);
      clearTiles();
      sceneDirty = true;
      drawFrame();
    };
    const themeMedia = window.matchMedia?.("(prefers-color-scheme: dark)");
    themeMedia?.addEventListener?.("change", onTheme);
    const attrObserver = new MutationObserver(onTheme);
    attrObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-panel-theme", "data-theme", "class"] });

    const visObserver =
      typeof IntersectionObserver === "function"
        ? new IntersectionObserver(([entry]) => {
            onscreen = Boolean(entry?.isIntersecting);
            if (onscreen) wake();
          })
        : null;
    visObserver?.observe(stage);

    const onVisChange = () => {
      if (!document.hidden) wake();
    };
    document.addEventListener("visibilitychange", onVisChange);

    const resizeObserver =
      typeof ResizeObserver === "function"
        ? new ResizeObserver(() => {
            if (!stage.isConnected) return;
            const changed = width !== stage.clientWidth || height !== stage.clientHeight;
            resize();
            if (changed) {
              targetDrawerOffset = drawerOffset =
                width > 760 && stage.closest(".drawer-open") ? 320 : 0;
              if (followNode) centerOn(followNode);
              else fit(framedIds(), true);
            }
            if (changed) drawFrame();
          })
        : null;
    resizeObserver?.observe(stage);

    resize();
    fit(activeIds, true);
    wake();

    return {
      setState({ ids, edges: eList, focus, route, drawerOpen, deferPaint = false, scene }) {
        if (scene) {
          nodes = scene.nodes;
          edges = scene.edges;
          allMap = scene.view;
          hasGroups = nodes.some(n => n.members);
          companionId = nodes.find(n => n.type === "companion")?.id;
          PERSPECTIVE = focalLength();
          pts = buildRelationshipLayout(nodes, edges, compact, axis);
          if (links.length < nodes.length) {
            links = new Int32Array(nodes.length);
            heads = new Int32Array(2 ** Math.ceil(Math.log2(Math.max(2048, nodes.length * 4))));
          }
          projected.clear();
          ripples.length = 0;
          hoveredId = previewId = dragNodeId = "";
        }
        activeIds = ids;
        activeEdges = eList;
        focusId = focus || "";
        routeList = route || [];
        sceneDirty = true;
        targetDrawerOffset = drawerOpen && width > 760 ? 320 : 0;
        epoch = time;
        activeDegree = new Map();
        for (const edge of activeEdges) {
          activeDegree.set(edge.source, (activeDegree.get(edge.source) || 0) + 1);
          activeDegree.set(edge.target, (activeDegree.get(edge.target) || 0) + 1);
        }
        const activeMap = rebuildSignals(activeEdges, focusId, routeList);
        currentHighlights = activeMap;
        if (focusId) {
          const p = pts.get(focusId);
          const n = allMap.get(focusId);
          if (p) {
            const at = projectNode(p, camera || viewAt(rotY, rotX, dimBlend));
            emitRipple(at.x, at.y, at.z, toneOf(n));
          }
          centerOn(focusId);
        } else if (followNode) {
          fit(framedIds());
        }
        wake();
        if (!deferPaint) drawFrame();
        return activeMap;
      },
      setDrawer(open, immediate = false) {
        const offset = open && width > 760 ? 320 : 0;
        if (offset !== targetDrawerOffset) {
          targetDrawerOffset = offset;
          if (followFit) fit(framedIds(), immediate);
        }
        if (immediate) drawerOffset = targetDrawerOffset;
        wake();
      },
      setDimension(use3D, immediate = false) {
        is3D = Boolean(use3D);
        targetRotY = FRONT.y;
        targetRotX = FRONT.x;
        autoOrbit = is3D && !focusId;
        announceView(is3D ? "front" : "flat");
        fit(framedIds(), immediate);
        wake();
        drawFrame();
      },
      setView(view, ids, immediate = false) {
        is3D = true;
        targetRotY = view === "side" ? -Math.PI / 2 : FRONT.y;
        targetRotX = FRONT.x;
        autoOrbit = false;
        announceView(view === "side" ? "side" : "front");
        fit(ids || framedIds(), immediate);
        wake();
        drawFrame();
      },
      setAxis(key, immediate = false) {
        if (!["strength", "importance", "confidence", "support", "access", "recency"].includes(key)) return;
        axis = key;
        pts = buildRelationshipLayout(nodes, edges, compact, axis);
        sceneDirty = true;
        this.setView("side", framedIds(), immediate);
      },
      getSalience: id => pts.get(id)?.salience,
      setDensity(value) {
        density = clamp(Number(value) || 0, 0, 100);
        wake();
        drawFrame();
        return density;
      },
      setDepthBlur(value) {
        depthBlur = Boolean(value);
        wake();
        drawFrame();
        return depthBlur;
      },
      is3D: () => is3D,
      switchMotion() {
        paused = !paused;
        userPaused = paused;
        if (!paused) wake();
        drawFrame();
        return !paused;
      },
      isPlaying: () => !paused,
      orbitBy(dx, dy) {
        autoOrbit = false;
        if (is3D) {
          targetRotY += dx * .0068;
          targetRotX = clamp(targetRotX + dy * .0068, -1.25, 1.25);
          if (viewMode !== "free") announceView("free");
          if (followFit) fit(framedIds());
          else if (followNode) centerOn(followNode);
        } else {
          this.panBy(dx, dy);
        }
        wake();
      },
      panBy(dx, dy) {
        followFit = autoOrbit = false;
        followNode = "";
        targetPanX += dx;
        targetPanY += dy;
        wake();
      },
      zoomBy(factor, at) {
        followFit = autoOrbit = false;
        const prev = targetZoom;
        targetZoom = clamp(prev * factor, .04, 5.5);
        const cx = at ? at.x - (width - targetDrawerOffset) / 2 : 0;
        const cy = at ? at.y - height / 2 : 0;
        targetPanX = cx + (targetPanX - cx) * targetZoom / prev;
        targetPanY = cy + (targetPanY - cy) * targetZoom / prev;
        showScale(targetZoom);
        wake();
      },
      fit(ids, immediate = false) {
        fit(ids || framedIds(), immediate);
        wake();
        drawFrame();
      },
      pulseAtScreen(sx, sy) {
        if (paused) return;
        emitRipple(0, 0, 0, "memory");
        ripples[ripples.length - 1].screen = { sx, sy, scale: 1 };
        wake();
      },
      setPointer(point) {
        if (point && Number.isFinite(point.x) && Number.isFinite(point.y)) {
          pointer.x = point.x;
          pointer.y = point.y;
          pointer.target = true;
        } else {
          pointer.target = false;
        }
      },
      setHovered(id) {
        if (hoveredId === id) return;
        hoveredId = id || "";
        if (paused) drawFrame();
      },
      setPreview(id) {
        if (previewId === (id || "")) return;
        previewId = id || "";
        if (paused) drawFrame();
      },
      setDragNode(id) {
        dragNodeId = id || "";
      },
      moveNodeByScreenDelta,
      hitTest,
      getProjected: (id) => projected.get(id),
      getZoom: () => targetZoom,
      getStateSummary: () => ({ is3D, playing: !paused, zoom: targetZoom, view: viewMode, axis, rotY, rotX, density, depthBlur }),
      dispose() {
        disposed = true;
        fiberLayer?.dispose();
        fiberLayer = null;
        clearTiles();
        scratch.width = scratch.height = 0;
        if (rafId) cancelAnimationFrame(rafId);
        visObserver?.disconnect();
        resizeObserver?.disconnect();
        attrObserver?.disconnect();
        themeMedia?.removeEventListener?.("change", onTheme);
        document.removeEventListener("visibilitychange", onVisChange);
        canvas.width = canvas.height = 0;
      },
    };
  }

  return { layout, curve, create: createEngine, toneOf };
})();
