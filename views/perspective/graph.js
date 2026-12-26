/* MemoryGraph v25 — A living, evidence-backed map of memory and impressions.
 * Full-Canvas 3D/2D interactive memory graph with:
 *   • 3D spherical orbit + 2D planar morph (CosmoGraph 3D / Supermemory)
 *   • Minimal floating glass HUD + slide-in inspector drawer
 *   • Complete compatibility with memory.js (MemoryGraph.{mount,destroy,categories,action})
 */
const MemoryGraph = (() => {
  const DENSITY_STORAGE_KEY = "astrbot-perspective-memory-graph-v22";
  const DEFAULT_DENSITY = 50;
  const DEFAULT_DEPTH_BLUR = true;
  const groups = [
    ["memory", "记忆"],
    ["view", "观点"],
    ["source", "原话"],
    ["topic", "话题"],
    ["person", "人物"],
    ["companion", "伴侣联动"],
  ];

  function readDensityPreferences() {
    try {
      const saved = JSON.parse(localStorage.getItem(DENSITY_STORAGE_KEY) || "null");
      return {
        density: Number.isFinite(saved?.density) ? Math.max(0, Math.min(100, saved.density)) : DEFAULT_DENSITY,
        depthBlur: typeof saved?.depthBlur === "boolean" ? saved.depthBlur : DEFAULT_DEPTH_BLUR,
      };
    } catch {
      return { density: DEFAULT_DENSITY, depthBlur: DEFAULT_DEPTH_BLUR };
    }
  }

  const edges = {
    evidence: "原话依据",
    reflection: "触发原话",
    inference: "推测依据",
    previous: "修订前来源",
    topic: "共同话题",
    reply: "同轮对话",
    speaker: "说话者",
    about_person: "共同经历",
    import_owner: "旧库记忆归属",
    companion: "伴侣回复",
    companion_turn: "同轮互动原话",
    companion_person: "实际互动对象",
    companion_memory: "原话依据记忆",
    companion_view: "原话依据印象",
    companion_topic: "关联话题",
  };

  const glyphs = {
    fact: "bookmark",
    preference: "heart-handshake",
    relationship: "users-round",
    project: "folder-kanban",
    event: "calendar-days",
    commitment: "calendar-check",
    summary: "notebook-text",
    routine: "clock-3",
    milestone: "sparkles",
    procedure: "check-check",
    self_view: "lightbulb",
    other_view: "circle-help",
    source: "quote",
    topic: "hash",
    person: "user-round",
    companion: "heart-handshake",
  };

  function iconSvg(name, size = 14) {
    const custom = {
      "twin-soul": '<path d="M12 12c-2.1-3.1-4.6-4.8-6.8-3.4a4 4 0 0 0 0 6.8C7.4 16.8 9.9 15.1 12 12Z"/><path d="M12 12c2.1-3.1 4.6-4.8 6.8-3.4a4 4 0 0 1 0 6.8C16.6 16.8 14.1 15.1 12 12Z"/><circle cx="12" cy="12" r="1.2" fill="currentColor" stroke="none"/>',
      pause: '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
      "panel-right": '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M15 3v18"/>',
      maximize: '<path d="M15 3h6v6"/><path d="M9 21H3v-6"/><path d="M21 3l-7 7"/><path d="M3 21l7-7"/>',
      minimize: '<path d="M4 14h6v6"/><path d="M20 10h-6V4"/><path d="M14 10l7-7"/><path d="M3 21l7-7"/>',
      focus: '<circle cx="12" cy="12" r="3"/><path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/>',
      orbit: '<circle cx="12" cy="12" r="2"/><ellipse cx="12" cy="12" rx="9" ry="4.5" transform="rotate(-35 12 12)"/><path d="M18.5 4.5h3v3"/>',
      pan: '<path d="M7 7 4 4 1 7"/><path d="M17 7l3-3 3 3"/><path d="M7 17l-3 3-3-3"/><path d="m17 17 3 3 3-3"/><path d="M4 4v16"/><path d="M20 4v16"/><path d="M4 4h16"/><path d="M4 20h16"/>',
    };
    if (custom[name]) {
      return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${custom[name]}</svg>`;
    }
    return icon(name, size);
  }

  const axes = {
    strength: ["综合强度", "弱", "强", "核心优先。其余按重要度 44%、把握度 20%、原话数 16%、最近活跃 12%、唤起次数 8% 综合排列。"],
    importance: ["重要度", "低", "高", "记忆按重要度排列，观点沿用把握度。"],
    confidence: ["把握度", "低", "高", "她对这条记录的确信程度，推测仍需核对原话。"],
    support: ["原话数", "少", "多", "按记录引用的原话条数排列。"],
    access: ["唤起次数", "少", "多", "按记忆被检索并使用的次数排列。"],
    recency: ["最近活跃", "早", "晚", "按最近一次经历、更新或被唤起的时间排列。"],
  };

  let controller = null;
  let preferred3D = true;

  function categories(impressions) {
    return impressions
      ? { all: "全部类型", memories: "事实记忆", views: "观点印象", core: "核心记忆", raw: "原始对话" }
      : { all: "全部类型", memories: "事实记忆", core: "核心记忆", raw: "原始对话" };
  }

  function tone(n) {
    return MemoryBrain.toneOf(n);
  }

  function glyph(n) {
    if (n.type === "view") {
      return n.mode === "inferred" ? "circle-help" : n.kind === "self_view" ? "lightbulb" : "message-square-text";
    }
    if (n.type === "companion") return "twin-soul";
    return glyphs[n.kind] || glyphs[n.type] || "sparkles";
  }

  function kind(n) {
    if (n.type === "memory") return state?.kinds?.[n.kind] || "记忆";
    if (n.type === "view") {
      return n.kind === "self_view"
        ? n.mode === "self_reflection"
          ? "她的思考"
          : "她的表态"
        : n.mode === "inferred"
          ? "她的推测"
          : "对方表态";
    }
    return n.type === "source"
      ? "原话"
      : n.type === "topic"
        ? "话题"
        : n.type === "companion"
          ? "我只在乎你联动"
          : "人物档案";
  }

  function shorten(text, max = 38) {
    return text.length > max ? text.slice(0, max - 1) + "…" : text;
  }

  function path(start, end, neighbors) {
    const queue = [start];
    const from = new Map([[start, null]]);
    for (let i = 0; i < queue.length; i++) {
      const id = queue[i];
      if (id === end) break;
      for (const [next, edge] of neighbors.get(id) || []) {
        if (!from.has(next)) {
          from.set(next, { id, edge });
          queue.push(next);
        }
      }
    }
    if (!from.has(end)) return [];
    const steps = [];
    for (let id = end; id; ) {
      const prev = from.get(id);
      steps.push({ id, edge: prev?.edge || null });
      id = prev?.id || "";
    }
    return steps.reverse();
  }

  // Only the canvas projection is grouped. Original IDs, evidence and the
  // adjacency map stay intact for search, paths, filtering and inspection.
  const bandOf = n => n.core ? "core-" + n.type : n.type;
  const bandName = n => (n.core ? "核心" : "") + (groups.find(([k]) => k === n.type)?.[1] || "节点");
  const atlasStamp = n => n.observed_at || n.created_at || n.updated_at || n.last_seen || 0;
  const lastActive = n => Math.max(n.observed_at || 0, n.updated_at || 0, n.created_at || 0,
    n.last_accessed_at || 0, n.last_seen || 0);
  function timeSpan(oldest, newest) {
    if (!oldest || !newest) return "";
    const start = dt(oldest), end = dt(newest);
    if (start === end) return start;
    return start + " – " + (start.slice(0,10) === end.slice(0,10) ? end.slice(11) : end);
  }
  function atlasCapacity(width, height) {
    const area = Math.max(0, width - 70) * Math.max(0, height - 160);
    const limit = Math.round(Math.max(12, Math.min(32, area / 16500)));
    return { small: width < 580, limit, leafLimit: limit * 4 };
  }
  function projectAtlas(all, active, links, branch, pins, { small, limit, leafLimit }) {
    const view = new Map(), owner = new Map();
    const current = branch?.members || active;
    const pinned = new Set(pins);
    if (!branch && active.size > leafLimit) {
      // Give the best-connected people and subjects a direct entry point.
      const degrees = new Map();
      for (const e of links) {
        for (const id of [e.source, e.target]) {
          const n = all.get(id);
          if (n.type === "person" || n.type === "topic") degrees.set(id, (degrees.get(id) || 0) + 1);
        }
      }
      for (const type of ["person", "topic"]) {
        const ranked = [...degrees].filter(([id]) => all.get(id).type === type)
          .sort((a,b) => b[1]-a[1]);
        const names = new Set();
        for (const [id] of ranked) {
          const name = all.get(id).label;
          if (names.has(name)) continue;
          names.add(name);
          pinned.add(id);
          if (names.size === (small ? 1 : 4)) break;
        }
      }
    }
    const nearby = new Set();
    if (branch) {
      for (const e of links) {
        if (current.has(e.source) && !current.has(e.target)) nearby.add(e.target);
        if (current.has(e.target) && !current.has(e.source)) nearby.add(e.source);
      }
    }
    const add = n => {
      view.set(n.id, branch ? {...n, context:!current.has(n.id)} : n);
      owner.set(n.id, n.id);
    };
    const level = (items, budget, leaves, context) => {
      const bands = new Map();
      for (const id of items) {
        const n = all.get(id);
        if (!n || !active.has(id)) continue;
        if (n.type === "companion" || pinned.has(id) || items.size <= leaves) {
          add(n);
          continue;
        }
        // An outline reply or a dashed inference must stay recognisable
        // even in a drill-down's groups of related records.
        let key = bandOf(n) + (!branch ? ":" + (n.kind || n.role || "") : "");
        if (branch && n.type === "source") key += ":" + n.role;
        if (n.type === "view" && n.mode === "inferred") key += ":inferred";
        if (!bands.has(key)) bands.set(key, []);
        bands.get(key).push(n);
      }
      const weight = rows => Math.sqrt(rows.length);
      const semantic = context || (!branch && bands.size >= 3);
      const total = [...bands.values()].reduce((sum, rows) => sum + weight(rows), 0);
      for (const [key, rows] of bands) {
        const pieces = semantic ? 1 : Math.min(rows.length, Math.max(1,
          Math.round((budget - bands.size) * weight(rows) / total) + 1));
        if (rows.length <= pieces * 1.3) {
          for (const n of rows) add(n);
          continue;
        }
        // Within a category use dates, or alphabetical ranges for undated
        // subjects. A random opaque session ID is not a useful ordering.
        const byName = rows[0].type === "topic" || rows[0].type === "person";
        if (pieces > 1) {
          if (byName) {
            const order = new Intl.Collator("zh-CN", {numeric:true});
            rows.sort((a,b) => order.compare(a.label,b.label));
          } else rows.sort((a,b) => atlasStamp(b) - atlasStamp(a));
        }
        const titles = new Set();
        for (let j = 0; j < pieces; j++) {
          const chunk = rows.slice(Math.floor(j * rows.length / pieces), Math.floor((j+1) * rows.length / pieces));
          if (chunk.length === 1) {add(chunk[0]); continue;}
          const first = chunk[0];
          const id = "@group:" + (context ? "links:" : "main:") + key + ":" + j;
          const members = new Set(), scopes = new Set(), kinds = new Set();
          let importance = 0, confidence = 0, support = 0, access = 0, stamp = 0, dated = 0;
          let oldest = Infinity, newest = 0, activity = 0;
          for (const n of chunk) {
            members.add(n.id);
            owner.set(n.id, id);
            if (n.scope) scopes.add(n.scope);
            kinds.add(kind(n));
            importance += n.importance ?? n.confidence ?? .55;
            confidence += n.confidence ?? .55;
            support += Math.max(n.source_count || 0, n.evidence_ids?.length || 0);
            access += n.access_count || 0;
            activity += lastActive(n);
            const t = atlasStamp(n);
            if (t) {stamp += t; dated++; oldest = Math.min(oldest,t); newest = Math.max(newest,t);}
          }
          const size = members.size;
          // Bounded samples reference real members. The renderer never scans
          // the full library during rotation, nor creates additional graph IDs.
          const sampleCount = Math.min(size, Math.ceil(7 * Math.log10(size + 1)), 28);
          const preview = Array.from({length:sampleCount}, (_, i) =>
            chunk[Math.floor((i + .5) * size / sampleCount)]);
          const category = kinds.size === 1 && (first.type === "memory" || first.type === "view")
            ? (first.core ? "核心 · " : "") + [...kinds][0]
            : first.type === "source" ? (first.role === "assistant" ? "她的回复" : "对方原话")
            : bandName(first);
          const span = dated && !byName ? timeSpan(oldest,newest) : "";
          let label = category;
          if (pieces > 1) {
            const from = dt(oldest), to = dt(newest);
            if (span && from.slice(0,4) !== to.slice(0,4)) label = from.slice(0,4) + "–" + to.slice(0,4);
            else if (span && from.slice(0,10) !== to.slice(0,10)) label = from.slice(5,10) + "–" + to.slice(5,10);
            else if (span) label = from.slice(5);
            else label = shorten(first.label,10);
            if (titles.has(label)) label = shorten(first.label,7) + " · " + (j+1);
            titles.add(label);
          }
          view.set(id, {
            id, type:first.type, core:!!first.core, label, members, context, caption:true, category, span,
            role:first.type === "source" ? first.role : "",
            mode:kinds.size === 1 ? first.mode : "",
            kind:kinds.size === 1 ? first.kind : "",
            count:size, scopes:scopes.size, samples:chunk.slice(0,3).map(n=>n.label), preview,
            importance:importance/size, confidence:confidence/size, source_count:support/size,
            access_count:access/size, observed_at:dated ? stamp/dated : 0, last_accessed_at:activity/size,
            scope:scopes.size === 1 ? first.scope : "", internal:0,
          });
        }
      }
    };
    level(current, Math.min(24,limit), leafLimit, false);
    if (nearby.size) level(nearby, small ? 4 : 8, small ? 6 : 12, true);
    if (branch) {
      let index = 0;
      for (const n of view.values()) {
        if (!n.context) n.branchOrder = index++;
      }
    }
    const bundles = new Map(), fibers = [];
    for (const e of links) {
      if (branch && !current.has(e.source) && !current.has(e.target)) continue;
      const source = owner.get(e.source), target = owner.get(e.target);
      if (!source || !target) continue;
      if (source === target) {
        if (view.get(source).members) view.get(source).internal++;
      } else if (source === e.source && target === e.target) {
        fibers.push(e);
      } else {
        const key = source + "|" + target + "|" + e.type;
        const item = bundles.get(key);
        if (item) item.multiplicity++;
        else bundles.set(key, {source, target, type:e.type, multiplicity:1});
      }
    }
    for (const edge of bundles.values()) fibers.push(edge);
    return {nodes:[...view.values()], edges:fibers, view, owner};
  }


  function destroy() {
    controller?.dispose();
    controller = null;
  }

  function mount(data) {
    destroy();
    let panMode = false;
    // A still-running older server may emit one bot-person per conversation.
    // Keep original utterances and reply edges; never deduplicate by display name.
    const obsolete = new Set(data.nodes
      .filter((n) => n.type === "person" && n.role === "assistant")
      .map((n) => n.id));
    if (obsolete.size) {
      data = {
        ...data,
        nodes: data.nodes.filter((n) => !obsolete.has(n.id)),
        edges: data.edges.filter((e) => !obsolete.has(e.source) && !obsolete.has(e.target)),
      };
    }
    const root = $("list");
    if (!data.nodes.length) {
      root.innerHTML = `<div class="graph-blank">${empty("这个范围内还没有可画出的关系", "share-2")}</div>`;
      return;
    }

    const all = new Map(data.nodes.map((n) => [n.id, n]));
    let scene = null;
    const trail = [];
    const currentGroup = () => trail[trail.length - 1];
    const counts = groups.filter(([k]) => data.nodes.some((n) => n.type === k));
    const head = data.focus
      ? `<b>关联浏览 · ${esc(data.focus_label || all.get(data.focus)?.label || "当前节点")}</b>${btn("clear", "arrow-left", "返回全图", "", true)}`
      : data.category === "raw"
        ? `<b>原始对话 · 全部 ${data.total} 条</b>`
        : `<b>${data.counts.memories} 条记忆${data.impressions ? ` · ${data.counts.views} 条观点` : ""} · ${data.counts.sources} 条原话 · ${data.counts.sessions} 个会话</b>`;

    const hasRecords = data.nodes.some(n => n.type === "memory" || n.type === "view");
    const hasAccess = data.nodes.some(n => n.type === "memory" && n.access_count != null);
    const availableAxes = Object.keys(axes).filter(k => (k !== "access" || hasAccess) &&
      (k !== "importance" || data.nodes.some(n => n.type === "memory")));
    const axisControl = hasRecords
      ? `<label class="graph-axis-label">纵深<select id="graph-axis" aria-label="选择纵深指标，切换后自动侧视">${availableAxes.map(k =>
        `<option value="${k}">${axes[k][0]}</option>`).join("")}</select></label>`
      : '<span>原话时间</span>';
    root.innerHTML = `<div class="graph-wrap">
      <div class="graph-summary">
        <div class="graph-summary-left">${head}</div>
        <div class="graph-summary-right">
          <span id="graph-count"></span>
          ${btn("graph-path", "waypoints", "找路径", "", true)}
        </div>
      </div>

      <div class="graph-layout${data.focus ? " drawer-open" : ""}${preferred3D ? " is-3d" : ""}">
        <div class="graph-board">
          <div class="graph-map">
            <canvas class="neural-canvas" tabindex="0" role="img" aria-label="记忆与印象的真实关联图，连线标明原话依据、推测、旧版和共同话题；支持平移画面、旋转、缩放和选中查看详情"></canvas>
            <div class="graph-atlas" hidden></div>

            <div class="graph-hud-top">
              <div class="graph-legend" role="group" aria-label="节点筛选">
                ${counts
                  .map(
                    ([k, label]) =>
                      `<button type="button" class="graph-toggle g-${k}" data-action="graph-toggle" data-value="${k}" aria-pressed="true"><em>${k === "companion" ? iconSvg("twin-soul", 17) : ""}</em>${label}<span>${data.nodes.filter((n) => n.type === k).length}</span></button>`,
                  )
                  .join("")}
              </div>
              <div class="graph-hud-top-right">
                <span id="graph-status" aria-live="polite"></span>
                <button type="button" class="graph-drawer-pill" data-action="graph-drawer" aria-expanded="${Boolean(data.focus)}" title="展开或收起记忆目录">${iconSvg("panel-right", 14)}<span>目录</span></button>
              </div>
            </div>

            <div class="graph-depth-key">
              ${axisControl}
              <span class="graph-axis-direction"></span>
            </div>

            <div class="graph-hint" aria-hidden="true">${preferred3D ? "拖拽旋转 · 按住 Shift 拖动画面 · 滚轮缩放 · 点击节点查看真实关联" : "拖拽平移 · 滚轮缩放 · 点击节点查看真实关联"}</div>

            <div class="graph-dock" role="toolbar" aria-label="图谱控制">
              <button type="button" class="graph-dock-btn" data-action="graph-motion" aria-label="暂停或继续动态效果" aria-pressed="true" title="暂停/继续动效">${iconSvg("pause", 14)}</button>
              <button type="button" class="graph-dock-mode" data-action="graph-layout" aria-pressed="${preferred3D}" aria-label="切换立体 / 平面关系图" title="切换立体 / 平面关系图">${iconSvg("network", 14)}<span>${preferred3D ? "立体图谱" : "平面图谱"}</span></button>
              <button type="button" class="graph-dock-mode graph-pan-mode" data-action="graph-pan-mode" aria-pressed="false" aria-label="开启画面平移模式" title="拖动画面以移动整张图">${iconSvg("pan", 14)}<span>移动画面</span></button>
              <button type="button" class="graph-dock-btn graph-view-btn" data-action="graph-view" aria-label="切换正面或侧面观察" aria-pressed="false" title="转到侧面，查看纵深参数">${iconSvg("orbit", 14)}<span>侧视</span></button>
              <i class="graph-dock-sep" aria-hidden="true"></i>
              <button type="button" class="graph-dock-btn" data-action="graph-out" aria-label="缩小" title="缩小">${iconSvg("minus", 14)}</button>
              <span id="graph-scale" aria-live="polite">100%</span>
              <button type="button" class="graph-dock-btn" data-action="graph-in" aria-label="放大" title="放大">${iconSvg("plus", 14)}</button>
              <button type="button" class="graph-dock-btn graph-density-btn" data-action="graph-density" aria-label="调整节点间距" aria-expanded="false" aria-controls="graph-density-panel" title="调整节点间距">${iconSvg("sliders-horizontal", 14)}</button>
              <button type="button" class="graph-dock-btn" data-action="graph-fit" aria-label="重置视角" title="重置视角">${iconSvg("focus", 14)}</button>
              <i class="graph-dock-sep" aria-hidden="true"></i>
              <button type="button" class="graph-dock-btn" data-action="graph-expand" aria-label="沉浸模式" aria-pressed="false" title="沉浸模式">${iconSvg("maximize", 14)}</button>
              <div class="graph-density-panel" id="graph-density-panel" role="group" aria-label="图谱疏朗度设置" hidden>
                <div class="graph-density-heading"><strong>节点间距</strong><output id="graph-density-value" for="graph-density-range">50%</output></div>
                <div class="graph-density-slider"><span>紧凑</span><input id="graph-density-range" type="range" min="0" max="100" step="1" aria-label="节点疏朗程度"><span>疏朗</span></div>
                <label class="graph-depth-blur"><input id="graph-depth-blur" type="checkbox"><span>远景柔焦</span><small>让近处更清晰</small></label>
                <button type="button" class="graph-density-reset" data-action="graph-density-reset">恢复默认</button>
              </div>
            </div>

            <div class="graph-tip" aria-hidden="true"></div>
          </div>
        </div>

        <aside class="graph-inspector" aria-label="记忆详情与目录"></aside>
      </div>
    </div>`;

    const layoutEl = root.querySelector(".graph-layout");
    const stage = root.querySelector(".graph-map");
    const atlasBar = stage.querySelector(".graph-atlas");
    let capacity = atlasCapacity(stage.clientWidth, stage.clientHeight);
    // Use the same budget that decides how many individual nodes can be
    // drawn. A graph can be crowded well before it has thousands of nodes.
    let atlas = all.size > capacity.leafLimit;
    const fullScene = { nodes: data.nodes, edges: data.edges, view: all };
    const canvas = stage.querySelector("canvas.neural-canvas");
    const panel = root.querySelector(".graph-inspector");
    const tip = stage.querySelector(".graph-tip");
    const hint = stage.querySelector(".graph-hint");
    const hintText = () => {
      const gesture = preferred3D
        ? panMode ? "拖动画面平移" : "拖拽旋转 · Shift 拖拽平移"
        : "拖拽平移";
      return gesture + (data.category === "raw"
        ? " · 空心方块是她的回复，实心方块是对方原话"
        : " · 滚轮缩放 · 点击节点查看真实关联");
    };
    hint.textContent = hintText();
    const drawerPill = root.querySelector('[data-action="graph-drawer"]');
    const motionBtn = root.querySelector('[data-action="graph-motion"]');
    const layoutBtn = root.querySelector('[data-action="graph-layout"]');
    const panBtn = root.querySelector('[data-action="graph-pan-mode"]');
    const viewBtn = root.querySelector('[data-action="graph-view"]');
    const pathBtn = root.querySelector('[data-action="graph-path"]');
    const expandBtn = root.querySelector('[data-action="graph-expand"]');
    const densityBtn = root.querySelector('[data-action="graph-density"]');
    const densityPanel = root.querySelector("#graph-density-panel");
    const densityRange = root.querySelector("#graph-density-range");
    const densityValue = root.querySelector("#graph-density-value");
    const depthBlurToggle = root.querySelector("#graph-depth-blur");
    let densityPreferences = readDensityPreferences();
    function syncPanMode() {
      panBtn.setAttribute("aria-pressed", String(panMode));
      panBtn.setAttribute("aria-label", panMode ? "关闭画面平移模式" : "开启画面平移模式");
      panBtn.title = panMode ? "画面平移已开启；拖动任意位置可移动整张图" : "拖动画面以移动整张图";
      layoutEl.classList.toggle("pan-mode", panMode);
      hint.textContent = hintText();
    }

    let focus = data.focus && all.has(data.focus) ? data.focus : "";
    let drawerOpen = Boolean(focus);
    let choosing = false;
    let start = "";
    let route = [];
    let depth = 0;
    let evidenceOnly = false;
    let miniQuery = "";
    let listed = 80;
    let hidden = new Set();
    let neighbors = new Map(), enabled = new Set(), enabledEdges = [];
    let mask = null;
    let activeNodes = new Set(data.nodes.map((n) => n.id));
    let activeEdges = data.edges;
    let hoveredId = "";
    let drag = null;
    let moved = false;

    const axisSelect = stage.querySelector("#graph-axis");
    const depthKey = stage.querySelector(".graph-depth-key");
    const direction = stage.querySelector(".graph-axis-direction");
    const axisKey = () => axisSelect?.value || "recency";
    densityRange.value = String(densityPreferences.density);
    densityValue.textContent = densityPreferences.density + "%";
    depthBlurToggle.checked = densityPreferences.depthBlur;
    function saveDensityPreferences() {
      try {
        localStorage.setItem(DENSITY_STORAGE_KEY, JSON.stringify(densityPreferences));
      } catch {
        // The controls remain usable when this browser blocks local storage.
      }
    }
    function syncDensityPreferences() {
      densityPreferences = {
        density: Math.max(0, Math.min(100, Number(densityRange.value))),
        depthBlur: depthBlurToggle.checked,
      };
      densityValue.textContent = densityPreferences.density + "%";
      engine.setDensity(densityPreferences.density);
      engine.setDepthBlur(densityPreferences.depthBlur);
      saveDensityPreferences();
    }
    function setDensityPanel(open) {
      const shown = Boolean(open);
      densityPanel.hidden = !shown;
      densityBtn.setAttribute("aria-expanded", String(shown));
      layoutEl.classList.toggle("density-open", shown);
    }
    function closeDensityOnOutside(event) {
      if (!densityPanel.hidden && !densityPanel.contains(event.target) && !densityBtn.contains(event.target)) {
        setDensityPanel(false);
      }
    }
    function syncView(mode) {
      preferred3D = mode !== "flat";
      const side = mode === "side";
      const [, lo, hi, description] = axes[axisKey()];
      layoutEl.classList.toggle("is-3d", preferred3D);
      layoutEl.classList.toggle("is-side", side);
      layoutBtn.setAttribute("aria-pressed", String(preferred3D));
      layoutBtn.querySelector("span").textContent = preferred3D ? "立体图谱" : "平面图谱";
      panBtn.hidden = !preferred3D;
      if (!preferred3D && panMode) {
        panMode = false;
        syncPanMode();
      }
      viewBtn.setAttribute("aria-pressed", String(side));
      viewBtn.title = side ? "返回正面" : "转到侧面，比较纵深";
      viewBtn.querySelector("span").textContent = side ? "正视" : "侧视";
      hint.textContent = hintText();
      const ends = side ? ["左", "右"] : ["远", "近"];
      direction.innerHTML = mode === "free" ? "切到侧视比较" :
        `<span>${ends[0]}${lo}</span><i class="graph-depth-mark" aria-hidden="true"></i><span>${ends[1]}${hi}</span>`;
      depthKey.title = hasRecords ? description + " 原话、人物和话题随关联记录分布。" : "按原话时间由早到晚排列。";
    }

    const engine = MemoryBrain.create(stage, atlas ? {nodes:[],edges:[]} : data, all, {
      density: densityPreferences.density,
      depthBlur: densityPreferences.depthBlur,
      onView: syncView,
      onScale(z) {
        const el = $("graph-scale");
        if (el) el.textContent = pct(z);
      },
    });
    densityRange.addEventListener("input", () => {
      densityPreferences.density = Math.max(0, Math.min(100, Number(densityRange.value)));
      densityValue.textContent = densityPreferences.density + "%";
      engine.setDensity(densityPreferences.density);
    });
    densityRange.addEventListener("change", saveDensityPreferences);
    depthBlurToggle.addEventListener("change", () => {
      densityPreferences.depthBlur = depthBlurToggle.checked;
      engine.setDepthBlur(depthBlurToggle.checked);
      saveDensityPreferences();
    });
    document.addEventListener("pointerdown", closeDensityOnOutside, true);
    if (preferred3D) syncView("front");
    else engine.setDimension(false, true);
    engine.setDrawer(drawerOpen, true);
    axisSelect?.addEventListener("change", () => {
      engine.setAxis(axisKey());
      if (drawerOpen) inspect();
    });

    function axisValue(n) {
      if (n.type !== "memory" && n.type !== "view") return "";
      const key = axisKey();
      const value = {
        strength: pct(engine.getSalience(n.id) ?? 0),
        importance: pct(n.importance ?? n.confidence),
        confidence: pct(n.confidence),
        support: (n.source_count ?? n.evidence_ids?.length ?? 0) + " 条",
        access: n.type === "memory" ? (n.access_count ?? 0) + " 次" : "未统计",
        recency: dt(Math.max(n.observed_at || 0, n.updated_at || 0, n.created_at || 0, n.last_accessed_at || 0)),
      }[key];
      return axes[key][0] + " · " + value;
    }

    function syncMotionBtn() {
      const playing = engine.isPlaying();
      motionBtn.innerHTML = iconSvg(playing ? "pause" : "play", 14);
      motionBtn.setAttribute("aria-pressed", String(playing));
      motionBtn.title = playing ? "暂停动态脉冲" : "恢复动态脉冲";
    }
    syncMotionBtn();

    function syncDrawer(open) {
      drawerOpen = Boolean(open);
      layoutEl.classList.toggle("drawer-open", drawerOpen);
      drawerPill?.setAttribute("aria-expanded", String(drawerOpen));
      engine.setDrawer(drawerOpen);
    }

    function isolate(on) {
      const keep = new Set();
      for (let el = layoutEl; el && el !== document.body; el = el.parentElement) keep.add(el);
      for (const el of document.querySelectorAll("body *")) {
        if (el.contains(layoutEl) || layoutEl.contains(el) || el.id === "drawer" || el.id === "confirm" || el.id === "notice") continue;
        if (keep.has(el.parentElement)) el.inert = on;
      }
    }

    function showTooltip(id, ev) {
      if (!id || drag) {
        tip.classList.remove("visible");
        return;
      }
      const n = scene?.view.get(id) || all.get(id);
      if (!n) return;
      if (n.members) {
        tip.className = "graph-tip g-" + tone(n) + " visible";
        const caption = [n.context ? "关联分组" : "点击展开", n.scopes ? fmt(n.scopes) + " 个会话" : "",
          n.internal ? fmt(n.internal) + " 条组内关联" : ""].filter(Boolean).join(" · ");
        tip.innerHTML = `<div class="graph-tip-head"><i></i><span>${esc(caption)}</span></div><strong>${esc(n.category)} · ${fmt(n.count)} 个节点</strong>
          ${n.span ? `<p>${esc(n.span)}</p>` : ""}
          <p>${esc(shorten(n.samples.join(" · "),64))}</p>`;
        positionTooltip(ev);
        return;
      }
      const badge = [kind(n), n.core ? "核心" : "", preferred3D ? axisValue(n) : ""].filter(Boolean).join(" · ");
      const body = n.type === "source" ? n.text : n.text || n.reason || "";
      tip.className = `graph-tip g-${tone(n)}${n.core ? " is-core" : ""} visible`;
      tip.innerHTML = `<div class="graph-tip-head"><i></i><span>${esc(badge)}</span></div><strong>${esc(n.label)}</strong>${body ? `<p>${esc(shorten(body, 74))}</p>` : ""}`;
      positionTooltip(ev);
    }

    function positionTooltip(ev) {
      if (!tip.classList.contains("visible")) return;
      const rect = stage.getBoundingClientRect();
      const tw = tip.offsetWidth || 228;
      const th = tip.offsetHeight || 68;
      const rightEdge = drawerOpen && rect.width > 760 ? rect.width - 332 : rect.width - 12;
      let tx = ev.clientX - rect.left + 16;
      let ty = ev.clientY - rect.top + 16;
      if (tx + tw > rightEdge) tx = ev.clientX - rect.left - tw - 16;
      if (ty + th > rect.height - 68) ty = ev.clientY - rect.top - th - 16;
      tx = Math.max(10, tx);
      ty = Math.max(56, ty);
      tip.style.transform = `translate(${Math.round(tx)}px, ${Math.round(ty)}px)`;
    }

    function hideTooltip() {
      tip.classList.remove("visible");
    }

    function nearest(id) {
      const seen = new Set([id]);
      let current = [id];
      for (let i = 0; i < (depth || 1); i++) {
        const more = [];
        for (const k of current) {
          for (const [v] of neighbors.get(k) || []) {
            if (!seen.has(v)) {
              more.push(v);
              seen.add(v);
            }
          }
        }
        current = more;
      }
      return seen;
    }

    function related(id, description = "") {
      const n = all.get(id);
      if (!n) return "";
      return `<button class="graph-related g-${tone(n)}${n.core ? " is-core" : ""}" data-action="graph-locate" data-value="${esc(id)}">
        <i>${n.type === "companion" ? iconSvg("twin-soul", 22) : icon(glyph(n), 15)}</i>
        <span>
          <small>${esc(description || kind(n))}</small>
          <b>${esc(shorten(n.type === "source" ? n.speaker + "：" + n.text : n.label, 34))}</b>
        </span>
        ${icon("chevron-right", 14)}
      </button>`;
    }

    function metricBar(title, value) {
      const clamped = Math.max(0, Math.min(1, Number(value) || 0));
      return `<div class="graph-metric">
        <div class="graph-metric-top"><span>${esc(title)}</span><b>${pct(clamped)}</b></div>
        <div class="graph-metric-bar"><span style="width:${Math.round(clamped * 100)}%"></span></div>
      </div>`;
    }

    function inspect() {
      if (!drawerOpen) return;
      const n = all.get(focus);
      const visible = choosing || (!route.length && !n)
        ? Array.from(currentGroup()?.members || activeNodes, (id) => all.get(id)).filter(Boolean) : [];
      const search = visible.length > 6
        ? `<label class="graph-mini-filter">${icon("search", 14)}<input type="search" id="graph-mini-q" placeholder="筛选当前图谱…" value="${esc(miniQuery)}"></label>` : "";
      const q = miniQuery.trim().toLowerCase();
      const matches = v => !q || [v.label, v.text, v.tail, kind(v), v.persona, v.channel].join(" ").toLowerCase().includes(q);
      const more = (total) => listed < total ? btn("graph-more", "chevron-down", "展开更多目录项", "", true) : "";
      const heading = (title, clearAction = "graph-clear", clearLabel = "结束聚焦") =>
        `<div class="graph-subhead"><strong>${esc(title)}</strong>${btn(clearAction, "x", clearLabel)}</div>`;
      const routeNote = "仅查当前图谱可见节点。共同话题和说话者只表示关联。";
      let html = "";

      if (choosing) {
        const choices = visible.filter(v => v.id !== start && matches(v));
        html =
          heading(start ? "选择终点" : "选择起点") +
          `<p class="graph-intro">点选图中或下方任意两个节点，查看它们之间的关联路径。</p><small>${routeNote}</small>` +
          search + `<div class="graph-list">` +
          (start ? related(start, "已选起点") : "") +
          choices.slice(0,listed).map(v => related(v.id)).join("") + more(choices.length) +
          `</div>`;
      } else if (route.length) {
        html =
          heading(`关联路径 · ${route.length - 1} 步`) +
          `<small>${routeNote}</small><div class="graph-path-steps">` +
          route
            .map(
              ({ id, edge }) =>
                (edge
                  ? `<div class="graph-step">${icon("chevron-down", 13)}<span>${edges[edge.type]}</span></div>`
                  : "") + related(id),
            )
            .join("") +
          "</div>";
      } else if (!n) {
        const base = visible;
        const top = base
          .filter(matches)
          .sort(
            (a, b) =>
              Number(!!b.core) - Number(!!a.core) ||
              (neighbors.get(b.id)?.size || 0) - (neighbors.get(a.id)?.size || 0),
          );
        html =
          `<div class="graph-subhead"><strong>节点目录 · ${top.length}/${base.length}</strong>${btn("graph-drawer", "x", "收起目录")}</div>` +
          search +
          `<p class="graph-intro">点击任意节点即可定位视角，查看它的详细内容与直接关联。</p>` +
          `<div class="graph-list">` +
          (top.slice(0, listed)
            .map((v) =>
              related(
                v.id,
                (v.core ? "★ 核心 · " : "") +
                  kind(v) +
                  (v.mode === "inferred" ? " · " + pct(v.confidence) : ""),
              ),
            )
            .join("") || `<small class="graph-intro">当前图谱中没有匹配节点</small>`) +
          (listed < top.length ? btn("graph-more", "chevron-down", "展开更多目录项", "", true) : "") +
          `</div>`;
      } else {
        const record = ["memory", "view"].includes(n.type);
        const nearby = Array.from(neighbors.get(focus) || []).filter(([id]) => activeNodes.has(id));
        const extra =
          n.type === "source"
            ? [dt(n.created_at), n.role === "assistant" ? "机器人" : "对话方"]
            : n.type === "person"
              ? [n.tail ? "账号尾号 " + n.tail : "对话方", `${n.conversation_count || 0} 个会话`, `${n.related_count || 0} 条关联记忆`, `最近发言 ${dt(n.last_seen)}`]
              : n.type === "companion"
                ? [
                    (n.linked_interactions || 0) + " 轮互动",
                    (n.linked_people || 0) + " 位对话方",
                    (n.linked_records || 0) + " 条记忆/印象",
                    (n.linked_topics || 0) + " 个话题",
                  ]
              : record
                ? [n.date || dt(n.updated_at), n.origin === "manual" ? "手动" : n.type === "view" ? "夜间整理" : "自动整理"]
                : [];
        const personContent =
          n.type === "person"
            ? `<div class="graph-person-profile">
                 ${(n.highlights || []).length
                  ? `<section><h4>${iconSvg("heart", 13)}她记住的相关内容 <small>${n.related_count || n.highlights.length}</small></h4>${n.highlights
                       .slice(0, 14)
                       .map((item) => `<article><strong>${esc(item.subject)}</strong><p>${esc(item.claim)}</p><small>${esc(item.type === "view" ? item.mode === "inferred" ? "她的推测" : item.kind === "self_view" ? "她的看法" : "对方的看法" : item.kind)} · ${esc(item.persona || n.persona || "")} · ${esc(item.channel || "")} · 把握度 ${pct(item.confidence)} · ${dt(item.updated_at)}</small></article>`)
                      .join("")}</section>`
                  : `<section><h4>${iconSvg("heart", 13)}她记住的相关内容</h4><p class="graph-intro">这些原话还没有被整理成可追溯的记忆或印象。</p></section>`}
                 ${(n.quotes || []).length
                   ? `<section><h4>${iconSvg("messages-square", 13)}最近的互动原话 <small>显示 ${Math.min(12, n.quotes.length)} / ${n.source_count || n.quotes.length} 条</small></h4>${n.quotes
                       .slice(0, 12)
                       .map((quote) => `<article class="graph-person-quote"><p>“${esc(quote.text)}”</p><small>${esc(quote.persona || n.persona || "")} · ${esc(quote.channel || "")} · ${dt(quote.created_at)} · #${quote.id}${quote.origin === "autonomous_companion" ? " · 我只在乎你联动记录" : ""}</small></article>`)
                      .join("")}</section>`
                  : ""}
              </div>`
            : "";
        const companionContent =
          n.type === "companion"
            ? '<div class="graph-companion-profile">' +
              '<div><span>互动轮数</span><strong>' + (n.linked_interactions || 0) + '</strong></div>' +
              '<div><span>对话方</span><strong>' + (n.linked_people || 0) + '</strong></div>' +
              '<div><span>记忆与印象</span><strong>' + (n.linked_records || 0) + '</strong></div>' +
              '<div><span>共同话题</span><strong>' + (n.linked_topics || 0) + '</strong></div>' +
              '<p>连线沿着同轮原话、实际说话人和引用这些原话的记忆展开。点击下方关系可沿图谱继续查看。</p></div>'
            : "";
        const toneCls = `g-${tone(n)}${n.core ? " is-core" : ""}`;
        html =
          heading(kind(n)) +
          `<div class="graph-inspector-card ${toneCls}">
            <div class="graph-titles">
              <i>${n.type === "companion" ? iconSvg("twin-soul", 26) : icon(glyph(n), 18)}</i>
              <div>
                <h2>${esc(n.label)}</h2>
                <div class="graph-meta-line">${esc([n.persona, n.channel, ...extra].filter(Boolean).join(" · "))}</div>
              </div>
            </div>
            ${n.text ? `<p class="graph-text">${esc(n.text)}</p>` : ""}
            <div class="tags">
              ${n.core ? token(n.policy === "pinned" ? "手动固定" : "核心记忆", "gold") : ""}
              ${n.revision > 1 ? token("v" + n.revision, "kind") : ""}
              ${n.imported ? token("旧库导入 · 非原话") : ""}
              ${n.mode === "inferred" ? token("推测，未经确认", "warn") : ""}
              ${(n.topics || []).slice(0, 10).map((topic) => token(topic, "kind")).join("")}
            </div>
            ${
              record
                ? `<div class="graph-metrics">
                    ${metricBar("把握度", n.confidence)}
                    ${n.importance != null && n.type === "memory" ? metricBar("重要度", n.importance) : ""}
                  </div>
                  <div class="graph-axis-detail">
                    <strong>${esc(axisValue(n))}</strong>
                    <span>${esc(axes[axisKey()][3])}</span>
                  </div>`
                : ""
            }
            ${n.prior_claim ? `<div class="graph-revision"><small>${icon("history", 13)} 上一版 · v${n.revision - 1}</small><p>${esc(n.prior_claim)}</p></div>` : ""}
            ${n.reason ? `<p class="graph-reason">${esc(n.reason)}</p>` : ""}
            ${personContent}
            ${companionContent}
            <div class="graph-buttons">
              ${record ? btn("open", "book-open-text", "完整记录", n.id.split(":")[1], true, "primary") : ""}
              ${n.type === "source" ? btn("episode", "messages-square", "查看原话", n.episode_id, true, "primary") : ""}
              ${n.type === "person" ? btn("person", "users-round", "查看此人在全部会话中的记忆与印象", n.person_ref || n.ref, true, "primary") : ""}
              ${record && !n.imported ? btn("graph-evidence", "quote", evidenceOnly ? "全部关联" : "只看来源", "", true, evidenceOnly ? "selected" : "") : ""}
            </div>
            <div class="graph-depth" role="group" aria-label="聚焦范围">
              ${["全图", "一跳", "两跳"].map((v, i) => `<button type="button" data-action="graph-depth" data-value="${i}" aria-pressed="${!evidenceOnly && depth === i}">${v}</button>`).join("")}
            </div>
          </div>
          <div class="graph-subhead"><strong>直接关联</strong><small>${nearby.length} 个</small></div>
          ${n.source_count > n.evidence_ids?.length ? `<small>图中选取 ${n.evidence_ids.length} / ${n.source_count} 条来源，完整记录可查看全部。</small>` : ""}
          <div class="graph-list">${nearby.slice(0, atlas ? listed : nearby.length).map(([id, e]) => related(id, edges[e.type])).join("") || '<small class="graph-intro">当前范围内无关联节点</small>'}${atlas ? more(nearby.length) : ""}</div>`;
      }

      const activeInput = document.activeElement?.id === "graph-mini-q";
      const cursorPos = activeInput ? document.activeElement.selectionStart : null;
      panel.innerHTML = html;
      if (activeInput) {
        const nextInput = $("graph-mini-q");
        if (nextInput) {
          nextInput.focus();
          if (cursorPos !== null) nextInput.setSelectionRange(cursorPos, cursorPos);
        }
      } else {
        panel.scrollTop = 0;
      }
    }

    function render(refit = false, immediateFit = false) {
      const nextMask = [...hidden].sort().join(":");
      if (mask !== nextMask) {
        mask = nextMask;
        enabled = new Set(data.nodes.filter(n => !hidden.has(n.type)).map(n => n.id));
        enabledEdges = hidden.size ? data.edges.filter(e => enabled.has(e.source) && enabled.has(e.target)) : data.edges;
        neighbors = new Map([...enabled].map(id => [id, new Map()]));
        for (const e of enabledEdges) {
          neighbors.get(e.source)?.set(e.target, e);
          neighbors.get(e.target)?.set(e.source, e);
        }
      }

      if (focus && !enabled.has(focus)) focus = "";
      if (start && !enabled.has(start)) start = "";
      if (route.some((step) => !enabled.has(step.id))) route = [];

      const range = trail[0]?.range;
      const scoped =
        focus && evidenceOnly
          ? new Set([focus, ...(all.get(focus)?.evidence_ids || []).map((id) => "source:" + id)])
          : focus && depth
            ? nearest(focus)
            : enabled;
      activeNodes = range ? range.nodes : scoped === enabled ? enabled : new Set([...scoped].filter(id => enabled.has(id)));
      activeEdges = range ? range.edges : scoped === enabled ? enabledEdges : enabledEdges.filter(
        (e) =>
          activeNodes.has(e.source) &&
          activeNodes.has(e.target) &&
          (!evidenceOnly || e.source === focus || e.target === focus),
      );

      const hadScene = Boolean(scene);
      const branch = currentGroup();
      atlas = Boolean(branch) || all.size > capacity.leafLimit;
      if (atlas) {
        const pins = route.length ? route.map(step => step.id) : [focus, start].filter(Boolean);
        if (focus && !route.length && neighbors.get(focus)?.size <= 12) pins.push(...neighbors.get(focus).keys());
        scene = projectAtlas(all, activeNodes, activeEdges, branch, pins, capacity);
        const groupCount = scene.nodes.filter(n => n.members).length;
        atlasBar.hidden = !!route.length || (!branch && !groupCount);
        atlasBar.innerHTML = branch
          ? btn("graph-up", "arrow-left", "上一级", "", true) +
            `<strong>${esc(branch.label)} · ${fmt(branch.count)}</strong>` +
            (trail.length > 1 || range ? btn("graph-root", "share-2", "全图", "", true) : "")
          : `<span>${icon("layers", 14)} 分组总览</span><small>点击带数字的节点展开</small>`;
        layoutEl.classList.toggle("has-groups", !!groupCount);
        hoveredId = "";
        hideTooltip();
      } else if (hadScene) {
        scene = null;
        atlasBar.hidden = true;
        layoutEl.classList.remove("has-groups");
        hoveredId = "";
        hideTooltip();
      }
      engine.setState({
        scene: scene || (hadScene ? fullScene : null),
        ids: scene ? new Set(scene.view.keys()) : activeNodes,
        edges: scene ? scene.edges : activeEdges,
        focus: choosing ? start : focus,
        route,
        drawerOpen,
        deferPaint: refit || atlas,
      });

      $("graph-count").textContent = `${activeNodes.size} 节点 · ${activeEdges.length} 关联`;
      $("graph-status").textContent = choosing
        ? start
          ? "请选择终点节点"
          : "请选择起点节点"
        : route.length
          ? `关联路径 · ${route.length - 1} 步`
          : evidenceOnly || range?.evidenceOnly
            ? "仅看直接来源"
            : depth || range?.depth
              ? `${depth || range.depth} 跳关联范围`
              : "";
      pathBtn.classList.toggle("selected", choosing);
      pathBtn.setAttribute("aria-pressed", String(choosing));
      root
        .querySelectorAll(".graph-toggle")
        .forEach((el) => el.setAttribute("aria-pressed", String(!hidden.has(el.dataset.value))));

      if (refit || atlas) engine.fit(route.length ? route.map((s) => s.id) : scene ? scene.view.keys() : activeNodes, immediateFit || atlas);
      inspect();
    }

    function drill(group) {
      if (!group?.members || drag) return;
      if (!trail.length && focus && (depth || evidenceOnly)) {
        group.range = {nodes:activeNodes, edges:activeEdges, focus, depth, evidenceOnly};
        depth = 0;
        evidenceOnly = false;
      }
      // Clicking a linked group is another drill-down, not a new root.
      // Bound history even if the user follows the same cycle repeatedly.
      if (trail.length === 24) trail.splice(1,1);
      trail.push(group);
      if (!choosing) {
        focus = "";
        route = [];
        syncDrawer(false);
      }
      miniQuery = "";
      listed = 80;
      render(true, true);
    }
    function stepOut(root = false) {
      const restore = !root && trail.length === 1 && trail[0].range;
      if (root) trail.length = 0;
      else trail.pop();
      if (!choosing) {
        focus = restore?.focus || "";
        depth = restore?.depth || 0;
        evidenceOnly = !!restore?.evidenceOnly;
        route = [];
        syncDrawer(!!focus);
      }
      miniQuery = "";
      listed = 80;
      render(true, true);
    }

    function reset() {
      trail.length = 0;
      listed = 80;
      miniQuery = "";
      choosing = false;
      start = "";
      focus = "";
      route = [];
      depth = 0;
      evidenceOnly = false;
    }

    function select(v, locate = false) {
      const group = scene?.view.get(v);
      if (group?.members) return drill(group);
      if (!activeNodes.has(v)) return;
      if (choosing || (currentGroup() && !currentGroup().members.has(v))) trail.length = 0;
      listed = 80;
      miniQuery = "";
      hideTooltip();
      if (choosing) {
        if (!start || v === start) {
          start = start ? "" : v;
          focus = start;
          syncDrawer(true);
          render();
          return;
        }
        route = path(start, v, neighbors);
        choosing = false;
        start = "";
        focus = v;
        syncDrawer(true);
        if (!route.length) notice("当前图谱中没有连接这两点的路径", true);
        render(Boolean(route.length));
        return;
      }

      const refit = !!depth || evidenceOnly || route.length > 0;
      route = [];
      evidenceOnly = false;
      focus = focus === v && !locate ? "" : v;
      if (!focus) {
        depth = 0;
        syncDrawer(false);
      } else {
        syncDrawer(true);
      }
      render(refit);
    }

    function switchDimension(immediate = false) {
      engine.setDimension(!engine.is3D(), immediate);
    }

    function handle(key, v) {
      engine.setPreview("");
      if (key === "graph-node" || key === "graph-locate") return select(v, key === "graph-locate");
      if (key === "graph-more") {
        const y = panel.scrollTop;
        listed += 80;
        inspect();
        panel.scrollTop = y;
        return;
      }
      if (key === "graph-drawer") {
        syncDrawer(!drawerOpen);
        if (drawerOpen) inspect();
        return;
      }
      if (key === "graph-path") {
        const use = !choosing;
        reset();
        choosing = use;
        syncDrawer(use);
        render(true);
        return;
      }
      if (key === "graph-toggle") {
        if (hidden.has(v)) hidden.delete(v);
        else {
          if (counts.length - hidden.size === 1) {
            notice("至少保留一类节点");
            return;
          }
          hidden.add(v);
        }
        reset();
        render(true);
        return;
      }
      if (key === "graph-clear") {
        reset();
        syncDrawer(false);
        render(true);
        return;
      }
      if (key === "graph-up" || key === "graph-root") return stepOut(key === "graph-root");
      if (key === "graph-depth") {
        trail.length = 0;
        depth = Number(v);
        evidenceOnly = false;
        render(true);
        return;
      }
      if (key === "graph-evidence") {
        trail.length = 0;
        evidenceOnly = !evidenceOnly;
        depth = 0;
        hidden.delete("source");
        render(true);
        return;
      }
      if (key === "graph-density") {
        setDensityPanel(densityPanel.hidden);
        return;
      }
      if (key === "graph-density-reset") {
        densityRange.value = String(DEFAULT_DENSITY);
        depthBlurToggle.checked = DEFAULT_DEPTH_BLUR;
        syncDensityPreferences();
        return;
      }
      if (key === "graph-motion") {
        engine.switchMotion();
        syncMotionBtn();
        return;
      }
      if (key === "graph-layout") {
        switchDimension(v === "instant");
        return;
      }
      if (key === "graph-pan-mode") {
        panMode = !panMode;
        syncPanMode();
        return;
      }
      if (key === "graph-view") {
        const side = engine.getStateSummary().view !== "side";
        engine.setView(side ? "side" : "front", undefined, v === "instant");
        return;
      }
      if (key === "graph-expand") {
        const expanded = layoutEl.classList.toggle("immersive");
        const lbl = expanded ? "退出沉浸模式" : "沉浸模式";
        isolate(expanded);
        expandBtn.innerHTML = iconSvg(expanded ? "minimize" : "maximize", 14);
        expandBtn.title = lbl;
        expandBtn.setAttribute("aria-label", lbl);
        expandBtn.setAttribute("aria-pressed", String(expanded));
        engine.fit();
        return;
      }
      if (key === "graph-in") engine.zoomBy(1.24);
      if (key === "graph-out") engine.zoomBy(1 / 1.24);
      if (key === "graph-fit") {
        if (engine.is3D()) engine.setView("front");
        else engine.fit();
      }
    }

    // Drawer mini search & hover preview
    panel.addEventListener("input", (e) => {
      if (e.target.id === "graph-mini-q") {
        miniQuery = e.target.value;
        listed = 80;
        inspect();
      }
    });

    panel.addEventListener("pointerover", (e) => {
      const item = e.target.closest(".graph-related");
      const id = item?.dataset.value || "";
      engine.setPreview(scene?.owner.get(id) || id);
    });
    panel.addEventListener("pointerleave", () => engine.setPreview(""));

    // Canvas drag rotates, pans the view in pan mode, or moves a single node.
    function canvasPoint(ev) {
      const rect = canvas.getBoundingClientRect();
      return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    }

    canvas.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 || !ev.isPrimary) return;
      const pt = canvasPoint(ev);
      const hitId = engine.hitTest(pt.x, pt.y);
      drag = {
        id: hitId,
        lastX: ev.clientX,
        lastY: ev.clientY,
        startX: ev.clientX,
        startY: ev.clientY,
        pid: ev.pointerId,
        panOverride: panMode || ev.shiftKey,
      };
      moved = false;
      if (hitId && !drag.panOverride) engine.setDragNode(hitId);
      canvas.style.cursor = "grabbing";
      canvas.setPointerCapture?.(ev.pointerId);
    });

    canvas.addEventListener("pointermove", (ev) => {
      const pt = canvasPoint(ev);
      engine.setPointer(pt);

      if (drag && ev.pointerId === drag.pid) {
        const dx = ev.clientX - drag.lastX;
        const dy = ev.clientY - drag.lastY;
        drag.lastX = ev.clientX;
        drag.lastY = ev.clientY;
        if (!moved && Math.hypot(ev.clientX - drag.startX, ev.clientY - drag.startY) > 4) {
          moved = true;
          hideTooltip();
        }
        if (moved) {
          if (drag.panOverride) engine.panBy(dx, dy);
          else if (drag.id) engine.moveNodeByScreenDelta(drag.id, dx, dy);
          else engine.orbitBy(dx, dy);
        }
        return;
      }

      const hitId = engine.hitTest(pt.x, pt.y);
      canvas.style.cursor = panMode || ev.shiftKey ? "grab" : hitId ? "pointer" : "grab";
      if (hitId !== hoveredId) {
        hoveredId = hitId || "";
        engine.setHovered(hoveredId);
        if (hoveredId) showTooltip(hoveredId, ev);
        else hideTooltip();
      } else if (hoveredId) {
        positionTooltip(ev);
      }
    });

    function endDrag(ev) {
      if (!drag || ev.pointerId !== drag.pid) return;
      const wasMoved = moved;
      const targetId = drag.id;
      drag = null;
      moved = false;
      engine.setDragNode("");
      canvas.style.cursor = panMode ? "grab" : targetId ? "pointer" : "grab";

      if (!wasMoved) {
        const pt = canvasPoint(ev);
        if (targetId) {
          select(targetId, false);
        } else {
          engine.pulseAtScreen(pt.x, pt.y);
          if (focus || choosing) handle("graph-clear");
        }
      }
    }

    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", () => {
      drag = null;
      moved = false;
      engine.setDragNode("");
      canvas.style.cursor = "grab";
    });
    canvas.addEventListener("pointerleave", () => {
      if (!drag) {
        hoveredId = "";
        engine.setHovered("");
        engine.setPointer(null);
        hideTooltip();
      }
    });

    let wheelGoal = "", wheelSteps = 0, lastWheel = 0;
    canvas.addEventListener(
      "wheel",
      (ev) => {
        ev.preventDefault();
        hideTooltip();
        const at = canvasPoint(ev);
        const hit = scene && scene.view.get(engine.hitTest(at.x, at.y));
        const goal = ev.deltaY < 0 && hit?.members ? hit.id : "";
        const now = performance.now();
        if (goal && (goal !== wheelGoal || now - lastWheel > 700)) wheelSteps = 0;
        if (goal && ++wheelSteps >= 3) {
          wheelGoal = "";
          drill(hit);
          return;
        }
        lastWheel = now;
        wheelGoal = goal;
        const factor = ev.deltaY < 0 ? 1.12 : 1 / 1.12;
        engine.zoomBy(factor, at);
      },
      { passive: false },
    );

    canvas.addEventListener("keydown", (e) => {
      if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        handle("graph-in");
      } else if (e.key === "-") {
        e.preventDefault();
        handle("graph-out");
      } else if (e.key === "0") {
        e.preventDefault();
        handle("graph-fit");
      } else if (e.key === "Escape") {
        e.preventDefault();
        handle(trail.length && !focus && !choosing ? "graph-up" : "graph-clear");
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        engine.orbitBy(-42, 0);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        engine.orbitBy(42, 0);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        engine.orbitBy(0, -32);
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        engine.orbitBy(0, 32);
      }
    });

    function exitImmersive(event) {
      if (event.key === "Escape" && !densityPanel.hidden) {
        event.preventDefault();
        event.stopPropagation();
        setDensityPanel(false);
        densityBtn.focus();
        return;
      }
      if (
        event.key === "Escape" &&
        !document.querySelector("dialog[open]") &&
        root.querySelector(".immersive")
      ) {
        event.preventDefault();
        event.stopPropagation();
        handle("graph-expand");
        expandBtn.focus();
      }
    }
    document.addEventListener("keydown", exitImmersive, true);

    render(true, true);

    const atlasObserver = typeof ResizeObserver === "function" ? new ResizeObserver(() => {
      if (!stage.isConnected || !stage.clientWidth || !stage.clientHeight) return;
      const next = atlasCapacity(stage.clientWidth, stage.clientHeight);
      if (next.limit === capacity.limit && next.small === capacity.small) return;
      capacity = next;
      if (atlas || all.size > capacity.leafLimit) render(true, true);
    }) : null;
    atlasObserver?.observe(stage);

    controller = {
      handle,
      dispose: () => {
        atlasObserver?.disconnect();
        document.removeEventListener("keydown", exitImmersive, true);
        document.removeEventListener("pointerdown", closeDensityOnOutside, true);
        if (layoutEl.classList.contains("immersive")) isolate(false);
        engine.dispose();
      },
    };
  }

  return { mount, destroy, categories, action: (k, v) => controller?.handle(k, v) };
})();
