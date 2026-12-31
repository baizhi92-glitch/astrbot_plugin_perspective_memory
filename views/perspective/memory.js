"use strict";
const $ = (id) => document.getElementById(id);
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (s) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[s],
  );
const icon = (name, n = 17) =>
  `<svg aria-hidden="true" width="${n}" height="${n}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">${glyphs[name] || deskIcons[name] || glyphs["file-text"]}</svg>`;
const displayTime = new Intl.DateTimeFormat("zh-CN", {
  hour12: false, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
});
const dt = (ts) => {
  const date = ts && new Date(ts * 1000);
  return date && Number.isFinite(date.getTime()) ? displayTime.format(date) : "暂无";
};
const pct = (v) => Math.round(v * 100) + "%";
const btn = (action, ico, title, val = "", text = false, cls = "") =>
  `<button type="button" class="${cls} ${text ? "" : "icon"}" data-action="${action}" data-value="${esc(val)}" aria-label="${esc(title)}" title="${esc(title)}">${icon(ico)}${text ? esc(title) : ""}</button>`;
const option = (v, t, on) => `<option value="${esc(v)}" ${on ? "selected" : ""}>${esc(t)}</option>`;
const options = (obj, current) =>
  Object.entries(obj)
    .map(([k, v]) => option(k, v, k === String(current)))
    .join("");
const pages = {
  library: ["library", "全部记忆"],
  core: ["star", "核心记忆"],
  graph: ["share-2", "记忆图谱"],
  people: ["users-round", "人物档案"],
  timeline: ["calendar-days", "时间线"],
  tasks: ["calendar-check", "约定与项目"],
  views: ["brain", "观点与印象"],
  raw: ["messages-square", "原始对话"],
  archives: ["archive", "归档与撤回"],
  review: ["scan-search", "记忆复核"],
  diagnose: ["compass", "检索诊断"],
  injections: ["scan-eye", "实际注入"],
  migration: ["migrate", "记忆导入"],
  settings: ["settings-2", "整理与设置"],
};
const types = {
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
  other_view: "brain",
};
const progress = { open: "进行中", done: "已完成", cancelled: "已取消" };
const policy = { auto: "自动筛选", pinned: "手动固定", excluded: "排除核心" };
const views = { self_view: "她的看法", other_view: "对话方的看法" };
const modes = { direct: "明确表达", inferred: "推测", self_reflection: "自我反思" };
const blank = () => ({
  q: "",
  kind: "",
  ref: "",
  person_ref: "",
  offset: 0,
  order: "recent",
  start: "",
  end: "",
  filter: "",
  profile: "",
  weight: "",
  tag: "",
  origin: "",
  review: "all",
  focus: "",
});
let bridge,
  state,
  page = "graph",
  persona = "",
  filter = blank(),
  seq = 0,
  debounce,
  current,
  items = [],
  toastTimer,
  run = false,
  dirty = false;
function notice(message, error = false) {
  clearTimeout(toastTimer);
  const n = $("notice");
  if (n.parentElement !== ($("drawer").open ? $("drawer") : document.body))
    ($("drawer").open ? $("drawer") : document.body).append(n);
  n.textContent = message;
  n.className = error ? "visible bad" : "visible";
  toastTimer = setTimeout(() => (n.className = ""), 3800);
}
async function api(path, data = null, params = {}) {
  const value = await (data === null
    ? bridge.apiGet("page/" + path, params)
    : bridge.apiPost("page/" + path, data));
  if (!value || value.ok !== true)
    throw Object.assign(Error(
      value?.message ||
        value?.results
          ?.filter((x) => !x.ok)
          .map((x) => x.persona_id + "：" + x.message)
          .join("；") ||
        "操作失败，请重试",
    ), {pluginResponse: value?.ok === false});
  return value;
}
function confirmAction(question, detail, yes = "确认") {
  return new Promise((resolve) => {
    const d = $("confirm");
    d.innerHTML = `<h2 id="question">${esc(question)}</h2><p>${esc(detail)}</p><form method="dialog"><button value="no">取消</button><button class="confirm-yes" value="yes">${icon("check")}${esc(yes)}</button></form>`;
    d.onclose = () => resolve(d.returnValue === "yes");
    d.returnValue = "no";
    d.showModal();
  });
}
const empty = (title = "没有符合条件的记录", ico = "book-open-text") =>
  `<div class="empty">${icon(ico, 32)}<strong>${esc(title)}</strong></div>`;
const scoped = (items) => items.filter((v) => !persona || v.persona_id === persona);
const personTitle = (p) =>
  p.name +
  " · " +
  p.tail +
  " / " +
  (p.scope === "group" ? "群聊" : "私聊") +
  " / " +
  p.platform +
  " · #" +
  p.ref;
const peopleOptions = () =>
  scoped(state.people)
    .map((p) => option(p.ref, personTitle(p), String(p.ref) === filter.ref))
    .join("");

const deskIcons = {
  migrate: '<path d="M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
  list: '<path d="M7 5h14M7 12h14M7 19h14M3 5h.1M3 12h.1M3 19h.1"/>',
  matrix: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M3 15h18M10 4v16"/>',
  tiles:
    '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  twin: '<path d="M12 12C9 8 7 6 5 6c-5 0-5 12 0 12 4 0 10-12 14-12 5 0 5 12 0 12-2 0-4-2-5-3.5"/>',
  layers: '<path d="m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5"/>',
  resonance: '<path d="M2 12h4l3-8 5 16 4-12 2 4h2"/>',
  gem: '<path d="m12 2 9 10-9 10-9-10zM12 8v8m-3-4h6"/>',
  restore: '<path d="M5 7a9 9 0 1 1-1 9M4 2v6h6M12 7v5l3 2"/>',
};
const domains = {
  library: ["左魂", "沉淀", "layers", "silver"],
  core: ["双魂", "交错", "twin", "twin"],
  views: ["右魂", "共鸣", "resonance", "rose"],
};
const displayModes = { list: "列表视图", matrix: "紧凑矩阵", tiles: "分区卡片" };
const reviewLabels = {
  all: "全部待复核",
  same: "同主题",
  weak: "低把握度",
  fade: "即将淡忘",
  expired: "已过期",
};
const groups = [
  ["脑域总览", ["graph"]],
  ["记忆与印象", ["library", "core", "views"]],
  ["查阅", ["people", "timeline", "tasks", "raw", "injections"]],
  ["管理", ["review", "archives", "migration", "diagnose", "settings"]],
];
const canScope = (k) =>
  !!domains[k] || ["tasks", "timeline", "archives", "diagnose", "review", "graph", "injections"].includes(k);
const isLedger = (k) => !!domains[k] || ["tasks", "timeline", "archives", "review"].includes(k);
const fmt = (n) => Number(n).toLocaleString("zh-CN");
const personaLabel = () => state.personas.find((p) => p.id === persona)?.name || persona || "全部人格";
const activeSoul = () => domains[page]?.[3] || "silver";
const selected = new Set();
let display = "list",
  showFilters = false,
  session = null,
  unfiltered = [],
  detailData = null,
  dirtyRecord = false,
  busy = false,
  requestNo = 0,
  detailNo = 0,
  loading = false,
  disconnected = false,
  scopeRef = "",
  cachedTotals = null;
const crest = `<svg class="crest" aria-hidden="true" width="36" height="32" viewBox="0 0 42 36" fill="none" stroke-width="1.45">
  <path stroke="var(--silver)" d="M20 18C11 1 3 4 3 11c0 9 18 2 26 17M20 18C9 12 4 23 8 26c6 4 11-10 13-10"/>
  <path stroke="var(--rose)" d="M22 18C31 1 39 4 39 11c0 9-18 2-26 17M22 18c11-6 16 5 12 8-6 4-11-10-13-10"/>
  <path fill="var(--ink)" d="M21 9q0 7 6 8-6 1-6 8-1-7-6-8 5-1 6-8"/>
</svg>`;
function syncStatus() {
  const importing = migrationRunning();
  const [label, glyph] = importing && !busy
    ? ["正在导入", "loader-circle"]
    : busy
    ? ["保存中", "loader-circle"]
    : dirty || dirtyRecord
      ? ["有未保存修改", "circle-alert"]
      : disconnected
        ? ["未同步", "circle-alert"]
        : loading
          ? ["同步中", "refresh-cw"]
          : ["已同步", "check-check"];
  $("sync").innerHTML = icon(glyph, 15) + `<span>${label}</span>`;
  $("sync").title = label;
  $("sync").classList.toggle("mc-active", importing && !busy);
  $("nav").querySelector('[data-value="migration"]')?.classList.toggle("mc-active", importing);
  $("sync").classList.toggle("changed", dirty || dirtyRecord || disconnected);
}
function shell() {
  const settings = state.settings,
    nightly = settings.night && settings.impressions;
  const active = scoped(Object.values(state.activity));
  const pending = (key) => active.reduce((v, r) => v + r[key], 0);
  const running = run || state.running;
  document.body.dataset.page = page;
  document.body.dataset.soul = activeSoul();
  $("persona").innerHTML =
    option("", "全部人格", !persona) +
    state.personas.map((p) => option(p.id, p.name, p.id === persona)).join("");
  $("persona").title = personaLabel();
  $("where").hidden = !canScope(page);
  if (canScope(page)) {
    $("ref").innerHTML =
      option("", page === "diagnose" ? "选择会话" : "全部会话", !filter.ref) + peopleOptions();
    $("ref").title = $("ref").selectedOptions[0]?.textContent || "";
  }
  $("nav").innerHTML = groups
    .map(
      ([label, keys]) =>
        `<div class="nav-block"><small>${label}</small>${keys
          .map((k) => {
            const [ico, t] = pages[k],
              count = k === "tasks" && !persona && !scopeRef ? state.stats.tasks : null;
            return `<button data-action="page" data-value="${k}" ${page === k ? 'aria-current="page"' : ""}>${icon(domains[k]?.[2] || ico, 17)}${t}${k in domains ? `<span class="nav-count" data-soul-count="${k}" hidden></span>` : count != null ? `<span class="nav-count">${fmt(count)}</span>` : ""}</button>`;
          })
          .join("")}</div>`,
    )
    .join("");
  $("night").innerHTML =
    `<button data-action="page" data-value="settings"><span>${icon("moon", 16)}${running ? "整理中" : "夜间印象"}<b>${nightly ? String(settings.hour).padStart(2, "0") + ":00" : "已关闭"}</b></span><small>待整理原话</small><span class="pending">记忆 <b>${fmt(pending("memory_pending"))}</b><em></em> 印象 <b>${fmt(pending("pending"))}</b></span></button>`;
  const seeViews = page === "views";
  $("commands").innerHTML =
    btn("refresh", "refresh-cw", "刷新") +
    btn(
      seeViews ? "impressions-run" : "run",
      "sparkles",
      running ? "整理中" : seeViews ? "整理印象" : "整理记忆",
      "",
      true,
      "organize",
    );
  $("commands").lastElementChild.disabled = running || (seeViews && !settings.impressions);
  syncStatus();
  updateNavCounts();
  heading();
}
function allTotals() {
  return (
    !filter.ref &&
    !filter.person_ref &&
    (!persona || (state.people.length > 0 && state.people.every((p) => p.persona_id === persona)))
  );
}
function updateNavCounts() {
  const s = state.stats;
  const ref = filter.ref || String(session?.ref || "");
  const complete = allTotals();
  const counts = complete
    ? { library: s.memories, core: s.core, views: s.opinions }
    : ref && cachedTotals?.ref === ref
      ? cachedTotals
      : null;
  const scope = complete ? (persona ? `${personaLabel()} · 全部会话` : "所有人格与会话") : ref ? "当前会话" : "";
  for (const node of document.querySelectorAll("[data-soul-count]")) {
    const key = node.dataset.soulCount,
      value = counts?.[key];
    node.hidden = value == null;
    node.textContent = value == null ? "" : fmt(value);
    node.title = `${scope} · ${pages[key][1]}${key === "core" ? "（含核心印象）" : key === "library" ? "（含核心，不含过期）" : ""}`;
  }
}
function heading() {
  const records = isLedger(page);
  $("heading").innerHTML =
    `<h1>${{ library: "记忆条目", views: "观点与印象", core: "核心记忆" }[page] || pages[page][1]}</h1><div id="session" aria-live="polite"></div>${
      records && page !== "views"
        ? `<div class="seg" role="group" aria-label="显示方式">${Object.entries(displayModes)
            .map(([m, t]) => btn("display", m, t, m))
            .join("")}</div>`
        : ""
    }`;
  for (const b of $("heading").querySelectorAll("button"))
    b.setAttribute("aria-pressed", b.dataset.value === display);
}

function toolbar() {
  const mem = isLedger(page);
  if (["settings", "diagnose", "injections", "migration"].includes(page)) {
    $("tools").replaceChildren();
    return;
  }
  const kinds =
    page === "graph"
      ? {
          all: "全部类型",
          memories: "全部记忆",
          ordinary: "非核心记忆",
          core: "核心记忆",
          ...(state.settings.impressions
            ? { views: "观点与印象", self: "她的看法", direct: "明确表态", inferred: "她的推测" }
            : {}),
          raw: "原始对话",
        }
      : page === "views" || filter.profile
        ? views
        : page === "tasks"
          ? { commitment: "约定", project: "项目" }
          : ["core", "archives"].includes(page)
            ? { ...state.kinds, ...views }
            : state.kinds;
  const choice = (id, label, vals, val = filter[id]) =>
    `<select id="${id}" aria-label="${label}">${options(vals, val)}</select>`;
  const dateRange = `<label>从<input id="start" aria-label="起始日期" type="date" value="${esc(filter.start)}"></label><label>至<input id="end" aria-label="结束日期" type="date" value="${esc(filter.end)}"></label>`;
  const more = [filter.weight, filter.origin, filter.tag, filter.profile, filter.start, filter.end].filter(
    Boolean,
  ).length;
  const advanced = mem && page !== "views";
  const ordinary = !["views", "core", "archives"].includes(page);
  const orderMenu = {
    ...(page === "tasks" ? { due: "到期日优先" } : {}),
    recent: "最新在前",
    oldest: "最早在前",
    ...(ordinary ? { importance: "重要度优先", hit: "最近命中", fade: "淡忘度优先" } : {}),
    confidence: "把握度优先",
  };
  $("tools").innerHTML =
    `<label class="search">${icon("search", 16)}<input id="query" type="search" maxlength="100" aria-label="搜索" placeholder="${mem ? "搜索主题、内容" + (page === "views" ? "或人物" : "或标签") : "搜索" + pages[page][1]}" value="${esc(filter.q)}"><kbd>/</kbd></label>
 ${mem || page === "graph" ? choice("kind", "筛选类别", page === "graph" ? kinds : { "": "全部类型", ...kinds }, filter.kind || (page === "graph" ? "all" : "")) : ""}
 ${page === "tasks" ? choice("filter", "进度", { open: "待跟进", "": "全部进度" }) : ""}
 ${page === "review" ? choice("review", "复核条件", reviewLabels) : ""}
 ${page === "views" ? choice("profile", "判断依据", { "": "全部依据", ...modes }) : ""}
 ${page === "timeline" ? dateRange : mem ? choice("order", "排序", orderMenu) : ""}
 ${advanced ? btn("filters", "sliders-horizontal", "筛选" + (more ? " · " + more : ""), "", true, showFilters || more ? "selected" : "") : ""}
 ${btn("clear", "rotate-ccw", "重置筛选")}
 ${mem ? btn("export", "download", "导出当前结果为 JSON") : ""}
 ${
   advanced && showFilters
     ? `<div id="filters">
 ${page !== "timeline" && ordinary ? dateRange : ""}
 ${choice("weight", "重要度", { "": "全部重要度", high: "高 · ≥ 80%", medium: "中 · 50–79%", low: "低 · < 50%" })}
 ${choice("origin", "来源", { "": "全部来源", manual: "手动修订或创建", model: "模型整理", memory_companion: "我会牢牢记住你", livingmemory: "LivingMemory" })}
 <select id="tag" aria-label="筛选标签"></select>
 <small>筛选当前所选范围内的记录</small></div>`
     : ""
 }`;
  if ($("tag")) tagOptions();
}
function tagOptions() {
  const tags = Array.from(new Set(unfiltered.flatMap((m) => m.tags || [])));
  if (filter.tag && !tags.includes(filter.tag)) tags.unshift(filter.tag);
  $("tag").innerHTML =
    option("", "全部标签", !filter.tag) + tags.map((t) => option(t, t, t === filter.tag)).join("");
}
function pageButtons(total, i, unit) {
  return `<div class="turns">${i > 0 ? btn("prev", "chevron-left", "上一个" + unit) : ""}<span>${i + 1} / ${total}</span>${i + 1 < total ? btn("next", "chevron-right", "下一个" + unit) : ""}</div>`;
}
function pagination(total, s = null, complete = false) {
  const turns = s?.total > 1 ? pageButtons(s.total, s.page, "会话") : "";
  const person = filter.person_ref
    ? state.people.find((p) => String(p.ref) === String(filter.person_ref))
    : null;
  const personScope = person
    ? `<span class="session-name" title="${esc(personTitle(person))}">${icon("users-round", 14)}<span>${esc(person.name)} · ${esc(person.tail)} · ${filter.ref ? "当前会话" : "全部会话"}</span></span>${btn("clear-person", "x", "清除人物筛选")}`
    : "";
  const sessionTitle = s?.person
    ? `<span class="session-name" title="${esc(personTitle(s.person))}">${icon("messages-square", 14)}<span>${esc(s.person.name)} · ${esc(s.person.tail)} · ${s.person.scope === "group" ? "群聊" : "私聊"} #${s.person.ref}</span></span>`
    : "";
  $("session").innerHTML = (personScope || (s ? sessionTitle + turns : "")) + `<span class="records">${fmt(total)} 条</span>`;
  $("pager").innerHTML = complete
    ? ""
    : s
    ? turns
      ? `<span>当前会话 · ${esc(s.label)} · ${fmt(total)} 条</span>` + turns
      : ""
    : total > 30
      ? `<span>共 ${fmt(total)} 条</span>${pageButtons(Math.ceil(total / 30), Math.floor(filter.offset / 30), "分页")}`
      : "";
}
function reviewReasons(rows) {
  const norm = (s) => String(s).normalize("NFKC").toLowerCase().replace(/\s+/g, "");
  const byPerspective = new Map();
  const keyOf = (m) => [
    m.topic_ref || norm(m.subject),
    m.ref || "",
    m.kind || "",
    m.kind === "other_view" ? (m.speaker_ref || m.partner || "") : "",
  ].join("\u001f");
  for (const m of rows) {
    const key = keyOf(m);
    byPerspective.set(key, (byPerspective.get(key) || 0) + 1);
  }
  return new Map(
    rows.map((m) => [
      m.id,
      [
        byPerspective.get(keyOf(m)) > 1 ? "same" : "",
        m.confidence < 0.7 ? "weak" : "",
        m.expired ? "expired" : !m.is_core && m.fade >= 75 ? "fade" : "",
      ].filter(Boolean),
    ]),
  );
}
const sideOf = (m) => (m.is_core ? "twin" : m.evidence_mode ? "rose" : "silver");
const sideName = { silver: "沉淀 · 普通记忆", twin: "交错 · 核心记忆", rose: "共鸣 · 观点与印象" };
function weightControl(m) {
  const view = m.evidence_mode;
  const n = view ? m.confidence : m.importance;
  const label = view ? "把握度" : "重要度";
  return `<button class="weight" data-action="weigh" data-value="${esc(m.id)}" aria-label="调整${label} ${pct(n)}" title="${label} ${pct(n)} · 点击调整">
 <span>${view ? "把握度" : "重要度"}</span>${pct(n)}<i><b style="width:${pct(n)}"></b></i></button>`;
}
function row(m, reasons = []) {
  const id = esc(m.id),
    view = !!m.evidence_mode;
  const facts = m.tags || [];
  const action = m.status !== "active" ? "恢复生效" : view ? "撤回印象" : "归档记忆";
  const hit = view ? m.updated_at : m.last_accessed_at;
  const date = dt(m.observed_at || m.updated_at);
  return `<article class="item" data-id="${id}" data-tone="${sideOf(m)}">
 <input type="checkbox" class="pick" value="${id}" aria-label="选择 ${esc(m.subject)}" ${selected.has(m.id) ? "checked" : ""}>
 <button type="button" class="entry" data-action="open" data-value="${id}">
 <span class="copy"><span class="rowtop"><strong>${esc(m.subject)}</strong>${badges(m)}${reasons
   .filter((k) => !["expired", "fade"].includes(k))
   .map((k) => token(reviewLabels[k], "flag"))
   .join("")}</span>
 <span class="claim">${esc(m.narrative || m.claim)}</span>
 ${view && m.evidence_preview ? `<span class="evidence-preview"><small>原话片段 · ${esc(m.evidence_speaker_name || "对话方")}</small><span>“${esc(m.evidence_preview)}”</span><small>点击查看 ${m.evidence_ids.length} 条完整依据</small></span>` : ""}
 <small><span title="记录时间 ${esc(date)}">${esc(m.event_date || date.split(" ")[0].replaceAll("/", "-"))}</span><span>${m.evidence_ids.length} 条依据</span>${facts
   .slice(0, 3)
   .map((t) => `<span class="meta-tag">#${esc(t)}</span>`)
   .join("")}${facts.length > 3 ? `<span>+${facts.length - 3}</span>` : ""}</small></span></button>
 ${weightControl(m)}
 <time title="${view ? "最近更新" : "最后命中"} · ${dt(hit)}${view ? "" : ` · 共命中 ${m.access_count || 0} 次`}"><span>${view ? "更新" : "命中"}</span>${hit ? dt(hit).slice(5) : "未命中"}</time>
 <div class="quick">
 ${btn("pin", "star", m.is_core ? "移出核心" : "固定到核心", m.id, false, m.is_core ? "starred" : "")}
 ${btn("edit-row", "square-pen", "编辑", m.id)}
 ${btn("item-status", m.status === "active" ? "archive" : "archive-restore", action, m.id)}
 </div></article>`;
}

function token(text, type = "") {
  return `<span class="tag ${type}">${esc(text)}</span>`;
}
function source(e, create = false) {
  if (e.role === "import") return `<article class="source"><div>${icon("migrate")}<b>${e.source === "livingmemory" ? "LivingMemory · " : ""}旧库资料 · 非原话</b><small>${dt(e.created_at)}</small></div><p>${esc(e.content)}</p></article>`;
  return `<article class="source"><div>${icon(e.role === "assistant" ? "sparkles" : "user-round")}<b>${e.role === "assistant" ? "她" : esc(e.speaker_name || "对方")}</b><small>${dt(e.created_at)} · #${e.id}</small>${create ? btn("extract", "plus", "从原话创建记忆", e.id, true) : ""}</div><p>${esc(e.content)}</p></article>`;
}
function badges(m) {
  return (
    token(state.kinds[m.kind] || views[m.kind], "kind") +
    (m.import_mode ? token((m.import_source || m.origin) === "livingmemory" ? "LivingMemory" : "旧库导入") : "") +
    (m.is_core ? token(m.core_policy === "pinned" ? "已固定" : "核心", "gold") : "") +
    (m.evidence_mode
      ? token(
          m.evidence_mode === "direct"
            ? m.kind === "self_view"
              ? "她明确说过"
              : "对方明确说过"
            : modes[m.evidence_mode],
          m.evidence_mode === "inferred" ? "warn" : "",
        )
      : "") +
    (m.fade >= 15 && !m.expired ? token(`淡忘 ${m.fade}%`, m.fade >= 75 ? "warn" : "") : "") +
    (m.expired ? token("已过期", "warn") : "") +
    (m.status !== "active" ? token(m.status === "archived" ? "已归档" : "已撤回", "warn") : "") +
    (["project", "commitment"].includes(m.kind)
      ? token(progress[m.state], m.state === "done" ? "good" : "")
      : "")
  );
}

function impressionGroups(rows) {
  const groups = new Map();
  for (const item of rows) {
    const key = item.topic_ref || String(item.subject).normalize("NFKC").trim().toLowerCase();
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  return [...groups.values()]
    .map((group) => {
      const title = group[0].subject;
      const mine = group.filter((item) => item.kind === "self_view");
      const people = new Map();
      for (const item of group.filter((entry) => entry.kind === "other_view")) {
        const key = item.speaker_ref || item.viewpoint_label || item.partner || "other";
        if (!people.has(key)) people.set(key, []);
        people.get(key).push(item);
      }
      const mineHtml = mine.length
        ? mine.map((item) => row(item)).join("")
        : `<p class="view-empty">${filter.profile ? "当前判断筛选下没有她的这一侧记录。" : "她还没有足够经历形成自己的看法。"}</p>`;
      const peopleHtml = people.size
        ? [...people.values()]
            .map((items) => `<section class="view-speaker"><h5>${esc(items[0].viewpoint_label || items[0].partner || "对话方")}<small>${items.length} 条 · ${[...new Set(items.map((item) => item.source_channel).filter(Boolean))].join(" / ")}</small></h5><div class="ledger list">${items.map((item) => row(item)).join("")}</div></section>`)
            .join("")
        : `<p class="view-empty">${filter.profile ? "当前判断筛选下没有对话者的这一侧记录。" : "目前没有对话者对这件事的依据。"}</p>`;
      return `<section class="view-topic"><header><div><span>同一事物的不同理解</span><h3>${esc(title)}</h3></div><small>${mine.length + [...people.values()].reduce((n, items) => n + items.length, 0)} 条记录</small></header><div class="view-lenses"><section><h4>${icon("sparkles", 14)}${esc(mine[0]?.viewpoint_label || personaLabel())} 的看法</h4><div class="ledger list">${mineHtml}</div></section><section><h4>${icon("users-round", 14)}其他人的看法</h4>${peopleHtml}</section></div></section>`;
    })
    .join("");
}

// Keep a single continuous ledger, but mount only sections around the viewport.
// Data, filtering, selection and export always refer to all matching rows.
let rowObserver = null;
function stopLedger() {
  rowObserver?.disconnect();
  rowObserver = null;
}
function ledgerWindow(parts, reasons) {
  const virtual = items.length > 500 && "IntersectionObserver" in window;
  const blocks = [];
  const html = [];
  const tiles = display === "tiles";
  const columns = tiles ? Math.max(1, Math.floor(($("list").clientWidth + 14) / 339)) : 1;
  const perBlock = tiles ? 16 * columns : 32;
  const approx = tiles ? 180 : display === "matrix" ? 54 : window.innerWidth < 750 ? 145 : 104;
  const rowsHTML = rows => rows.map(m => row(m, reasons?.get(m.id))).join("");
  for (const [label, rows] of parts) {
    if (label) html.push(`<h3 class="date">${icon(page === "timeline" ? "calendar-days" : "layers",15)}${esc(label)}<small>${rows.length}</small></h3>`);
    if (!virtual) {
      html.push(`<div class="ledger ${display}">${rowsHTML(rows)}</div>`);
      continue;
    }
    for (let i = 0; i < rows.length; i += perBlock) {
      const span = rows.slice(i, i + perBlock);
      const h = Math.ceil(span.length / columns) * approx;
      const index = blocks.push(span) - 1;
      html.push(`<div class="ledger ${display} ledger-block" data-block="${index}" style="height:${h}px"></div>`);
    }
  }
  function mount() {
    if (!blocks.length) return;
    const observer = new IntersectionObserver(entries => {
      if (observer !== rowObserver) return;
      for (const {target, isIntersecting, boundingClientRect} of entries) {
        if (isIntersecting && !target.childElementCount) {
          target.style.height = "";
          target.innerHTML = rowsHTML(blocks[target.dataset.block]);
        } else if (!isIntersecting && target.childElementCount && !target.contains(document.activeElement)) {
          target.style.height = boundingClientRect.height + "px";
          target.replaceChildren();
        }
      }
    }, {rootMargin: "900px 0px"});
    rowObserver = observer;
    for (const el of $("list").querySelectorAll(".ledger-block")) observer.observe(el);
  }
  return {html:html.join(""), mount};
}

function paintRows() {
  stopLedger();
  const reasons = page === "review" ? reviewReasons(unfiltered) : null;
  const weight = (m) =>
    filter.weight === "high"
      ? m.importance >= 0.8
      : filter.weight === "medium"
        ? m.importance >= 0.5 && m.importance < 0.8
        : m.importance < 0.5;
  items = unfiltered.filter(
    (m) =>
      (!reasons ||
        (filter.review === "all" ? reasons.get(m.id).length : reasons.get(m.id).includes(filter.review))) &&
      (!filter.tag || m.tags?.includes(filter.tag)) &&
      (!filter.origin || m.origin === filter.origin || m.import_source === filter.origin) &&
      (!filter.weight || weight(m)) &&
      (page !== "tasks" || m.kind === "project" || m.kind === "commitment"),
  );
  if (page !== "timeline") {
    const date = (m) => m.observed_at || m.updated_at;
    if (["confidence", "importance", "fade", "hit"].includes(filter.order)) {
      const key = filter.order === "hit" ? "last_accessed_at" : filter.order;
      items.sort((a, b) => (b[key] || 0) - (a[key] || 0));
    } else if (filter.order === "oldest") items.sort((a, b) => date(a) - date(b));
    else if (page !== "tasks" || filter.order !== "due") items.sort((a, b) => date(b) - date(a));
  }
  pagination(items.length, session, isLedger(page));
  if (page === "views") {
    const emptyMsg = !scoped(state.opinions).length
      ? "暂无印象。她会在整理时结合自己的经历、人格视角和原话逐步形成看法。"
      : "没有符合条件的记录";
    const note = state.settings.impressions
      ? "按共同讨论的事物并列展示她和每位对话者的看法，跨会话归在同一主题下。每种视角保留自己的原话依据；明确表达与推测分开记录。"
      : "印象整理与调用已暂停。已记录的看法仍可查阅。";
    const profile =
      (filter.ref || filter.person_ref) && domains.views
        ? `<div class="profile">${[
            ["direct", "quote", "对方明确表态"],
            ["inferred", "brain", "她的推测"],
            ["self_reflection", "lightbulb", "她的反思"],
          ]
            .map(([value, glyph, label]) =>
              btn("profile", glyph, label, value, true, (filter.profile || "views") === value ? "selected" : ""),
            )
            .join("")}</div>`
        : "";
    const selection = `<div class="view-selection"><label><input type="checkbox" id="pickAll" aria-label="全选当前结果">全选 ${fmt(items.length)} 条印象</label><span>同一主题下并列展示她与每位对话者的看法</span></div>`;
    $("list").innerHTML =
      profile + `<p class="feedback">${esc(note)}</p>` + selection +
      (items.length
        ? `<div class="view-topics">${impressionGroups(items)}</div>`
        : `<div class="nothing">${empty(emptyMsg, pages[page][0])}${btn("clear", "rotate-ccw", "重置筛选", "", true)}</div>`);
    if ($("tag")) tagOptions();
    const exp = $("tools").querySelector('[data-action="export"]');
    if (exp) exp.disabled = !items.length;
    selectionBar();
    return;
  }
  const parts = new Map();
  for (const m of items) {
    const group =
      page === "timeline"
        ? m.event_date ||
          dt(m.observed_at || m.updated_at)
            .split(" ")[0]
            .replaceAll("/", "-")
        : display === "tiles"
          ? sideName[sideOf(m)]
          : "";
    if (!parts.has(group)) parts.set(group, []);
    parts.get(group).push(m);
  }
  const ledger = ledgerWindow(parts, reasons);
  const note =
    page === "views" && !state.settings.impressions
      ? "印象整理与调用已暂停。已记录的看法仍可查阅。"
      : page === "review"
        ? "本会话内，同主题、把握度低于 70%、淡忘达到 75% 或已过期的记忆会列在这里。同主题由你核对，不会自动合并。"
        : "";
  const emptyMsg =
    page === "review"
      ? "本会话没有符合条件的待复核记忆"
      : page === "views" && !scoped(state.opinions).length
        ? "暂无印象。她会在整理时结合普通记忆与原话形成看法。"
        : page === "library" && !state.stats.memories
          ? "暂无记忆。可以先从原始对话中选择一句，创建记忆。"
          : "没有符合条件的记录";
  const profile =
    filter.ref && ["library", "core", "views"].includes(page)
      ? `<div class="profile">${[
          ["direct", "quote", "对方明确表态"],
          ["inferred", "brain", "她的推测"],
          ["self_view", "lightbulb", "她的看法"],
        ]
          .map(([v, i, t]) =>
            btn(
              "profile",
              i,
              t,
              v,
              true,
              (filter.kind === "self_view" ? "self_view" : filter.profile || page) === v ? "selected" : "",
            ),
          )
          .join("")}</div>`
      : "";
  $("list").innerHTML =
    profile +
    (note ? `<p class="feedback">${esc(note)}</p>` : "") +
    (items.length
      ? `<div class="columns ${display}"><input type="checkbox" id="pickAll" aria-label="全选当前结果"><label for="pickAll">全选<span>记忆摘要</span></label><span>${page === "views" ? "把握度" : ["core", "archives"].includes(page) ? "重要度 / 把握度" : "重要度"}</span><span>${page === "views" ? "最近更新" : ["core", "archives"].includes(page) ? "命中 / 更新" : "最后命中"}</span><span>操作</span></div>` +
        ledger.html
      : `<div class="nothing">${empty(emptyMsg, pages[page][0])}${page === "library" && !state.stats.memories ? btn("page", "messages-square", "查看原始对话", "raw", true) : btn("clear", "rotate-ccw", "重置筛选", "", true)}</div>`);
  ledger.mount();
  if ($("tag")) tagOptions();
  const exp = $("tools").querySelector('[data-action="export"]');
  if (exp) exp.disabled = !items.length;
  selectionBar();
}
function selectionBar() {
  const rows = items.filter((m) => selected.has(m.id)),
    n = rows.length;
  if ($("pickAll")) {
    $("pickAll").indeterminate = n > 0 && n < items.length;
    $("pickAll").checked = n === items.length;
  }
  const available = rows.filter((m) => !m.evidence_mode && m.importance > 0).length;
  const op = (action, i, t) => btn("bulk", i, t, action, true);
  $("selection").innerHTML = n
    ? `<strong>已选 ${n} 条</strong>
 ${n === 2 ? btn("compare", "book-open-text", "对照", "", true) : ""}
 ${available ? op("reduce", "minus", "降权 10 点") : ""}
 ${rows.some((m) => !m.is_core) ? op("pin", "star", "固定到核心") : ""}
 ${rows.some((m) => m.is_core) ? op("exclude", "undo-2", "移出核心") : ""}
 ${page === "archives" ? op("restore", "archive-restore", "恢复") : op("archive", "archive", rows.every((m) => m.evidence_mode) ? "撤回" : rows.some((m) => m.evidence_mode) ? "归档 / 撤回" : "归档")}
 ${btn("deselect", "x", "取消选择")}`
    : "";
}
function clearSelection() {
  selected.clear();
  $("selection").replaceChildren();
}
function updateTotals(ref, records, opinions) {
  cachedTotals = {
    library: records.filter((m) => !m.expired).length,
    core:
      records.filter((m) => m.is_core && !m.expired).length +
      (state.settings.impressions ? opinions.filter((m) => m.is_core).length : 0),
    views: opinions.length,
    ref,
  };
  updateNavCounts();
}
async function sessionTotals(ticket, records) {
  if (!domains[page] || allTotals()) return;
  const ref = filter.ref || session?.ref;
  if (!ref) {
    cachedTotals = null;
    updateNavCounts();
    return;
  }
  if (cachedTotals?.ref === ref) return;
  const opinions = scoped(state.opinions).filter((m) => m.status === "active" && String(m.ref) === ref);
  if (page === "library" && !filter.kind && !filter.q && !filter.start && !filter.end)
    updateTotals(ref, records, opinions);
  else {
    const r = await api("memories", null, { persona, ref, all: "1" });
    if (ticket === seq) updateTotals(ref, r.items, opinions);
  }
}

async function fetchRows(ticket) {
  const query = filter.q.trim().toLowerCase();
  let total,
    html = "",
    results = [],
    sessionPaging = null;
  $("pager").innerHTML = "";
  if (page === "migration") {
    mountMigration();
    return;
  }
  if (page === "settings") {
    settingsForm();
    return;
  }
  if (page === "diagnose") {
    diagnosis();
    return;
  }
  if (page === "injections") {
    const r = await api("injections", null, { persona, ref: filter.ref });
    if (ticket !== seq) return;
    injectionDashboard(r.items);
    return;
  }
  if (page === "graph") {
    $("list").innerHTML = empty("正在读取关联", "loader-circle");
    const r = await api("graph", null, {
      persona,
      ref: filter.ref,
      q: filter.q,
      category: filter.kind || "all",
      focus: filter.focus,
      offset: String(filter.offset),
    });
    if (ticket !== seq) return;
    filter.offset = r.offset;
    items = [];
    MemoryGraph.mount(r);
    return;
  }
  if (page === "people") {
    const all = scoped(state.people).filter((p) => p.tail && personTitle(p).toLowerCase().includes(query));
    total = all.length;
    html = all
      .slice(filter.offset, filter.offset + 30)
      .map(
        (p) =>
          `<button class="person" data-action="person" data-value="${p.ref}"><i>${esc(p.name.slice(0, 1))}</i><span><strong>${esc(p.name)} · ${esc(p.tail)}</strong><small>${esc(p.persona_id)} · ${esc(p.platform)} · ${p.scope === "group" ? "群聊" : "私聊"} · ${dt(p.last_seen)}</small></span><small>${p.episodes} 条原话</small>${icon("chevron-right")}</button>`,
      )
      .join("");
  } else if (page === "raw") {
    const r = await api("episodes", null, { persona_id: persona, q: query, offset: String(filter.offset) });
    results = r.episodes;
    total = r.total;
    html = results.map((e) => source(e, true)).join("");
  } else {
    const other = !["views", "core", "archives"].includes(page)
      ? []
      : scoped(state.opinions).filter(
          (m) =>
            (!filter.ref || String(m.ref) === filter.ref) &&
            (page === "archives" ? m.status !== "active" : m.status === "active") &&
            (!filter.kind || m.kind === filter.kind) &&
            [m.subject, m.claim, m.narrative, m.partner].join(" ").toLowerCase().includes(query),
        );
    if (page === "views") {
      let opinions = other;
      if (filter.person_ref) {
        const r = await api("memories", null, {
          persona,
          person_ref: filter.person_ref,
          kind: filter.kind,
          q: filter.q,
          start: filter.start,
          end: filter.end,
          order: filter.order,
          all: "1",
        });
        if (ticket !== seq) return;
        opinions = r.items.filter((m) => Boolean(m.evidence_mode));
      }
      const shown = filter.profile ? opinions.filter((m) => m.evidence_mode === filter.profile) : opinions;
      results = shown.sort(
        (a, b) =>
          String(a.ref || "").localeCompare(String(b.ref || "")) ||
          a.subject.localeCompare(b.subject, "zh-CN") ||
          (a.kind === "self_view" ? -1 : 1) - (b.kind === "self_view" ? -1 : 1),
      );
      total = results.length;
    } else {
      const r = await api("memories", null, {
        persona,
        ref: filter.ref,
        person_ref: filter.person_ref,
        q: filter.q,
        kind: filter.kind,
        order: page === "timeline" ? "timeline" : filter.order,
        filters: page === "core" ? "core" : page === "archives" ? "inactive" : filter.filter,
        start: filter.start,
        end: filter.end,
        offset: String(filter.offset),
        all: "1",
      });
      if (ticket !== seq) return;
      results = r.items;
      total = r.total;
    }

    session = sessionPaging;
    unfiltered = results;
    await sessionTotals(ticket, results);
    if (ticket !== seq) return;
    paintRows();
    return;
  }
  if (ticket !== seq) return;
  items = results;
  $("list").innerHTML = html || empty("没有符合条件的记录", pages[page][0]);
  pagination(total);
}
async function list() {
  stopLedger();
  clearTimeout(debounce);
  const ticket = ++seq;
  MemoryGraph.destroy();
  clearSelection();
  session = null;
  unfiltered = [];
  items = [];
  $("session").replaceChildren();
  $("list").inert = true;
  $("list").setAttribute("aria-busy", "true");
  try {
    await fetchRows(ticket);
  } catch (error) {
    if (ticket !== seq) return;
    $("list").innerHTML =
      empty(error.message, "circle-alert") + btn("refresh", "refresh-cw", "重试", "", true);
    disconnected = true;
    syncStatus();
  } finally {
    if (ticket === seq) {
      $("list").inert = false;
      $("list").removeAttribute("aria-busy");
    }
  }
}
async function syncAfterImport() {
  const req = requestNo;
  try {
    const snapshot = await migrationLimit(api("snapshot"), 20000);
    if (req !== requestNo || dirty || dirtyRecord || busy) return;
    state = snapshot;
    cachedTotals = null;
    disconnected = false;
    // Keep the live form intact: the user may already be previewing the next file.
    if (page === "migration") {
      shell();
      $("mcReport")?.updateScopes?.();
    } else {
      updateNavCounts();
      syncStatus();
    }
  } catch {
    if (req === requestNo) {
      disconnected = true;
      syncStatus();
      notice("已写入记忆，统计同步较慢，稍后刷新即可。");
    }
  }
}
async function refresh() {
  const req = ++requestNo;
  const initial = !state;
  loading = true;
  syncStatus();
  try {
    const snapshot = await api("snapshot");
    if (req !== requestNo) return;
    state = snapshot;
    disconnected = false;
    resumeMigration(snapshot);
    if (!state.personas.some((p) => p.id === persona)) persona = "";
    if (scopeRef && !scoped(state.people).some((p) => String(p.ref) === scopeRef)) {
      scopeRef = filter.ref = "";
      notice("原会话已不存在，已切换至全部会话");
    }
    cachedTotals = null;
    shell();
    toolbar();
    await list();
  } catch (err) {
    if (req !== requestNo) return;
    disconnected = true;
    if (initial) throw err;
    notice("同步失败，请刷新：" + err.message, true);
  } finally {
    if (req === requestNo) {
      loading = false;
      syncStatus();
    }
  }
}
async function mayLeave() {
  if (!dirty) return true;
  if (!(await confirmAction("放弃未保存的设置？", "本次修改尚未生效。", "放弃修改"))) return false;
  dirty = false;
  return true;
}
function menu(on) {
  document.body.classList.toggle("menu-open", on);
  $("menuButton").setAttribute("aria-expanded", String(on));
  document.querySelector("main").inert = on;
  $("top").inert = on;
  if (on) $("side").focus();
  else $("menuButton").focus({ preventScroll: true });
}
async function navigate(p, ref, focus = "", personRef = "", origin = "") {
  if (!pages[p] || !(await mayLeave())) return;
  if (document.body.classList.contains("menu-open")) menu(false);
  if (ref !== undefined) scopeRef = ref;
  if (page === "graph" || p === "graph") scopeRef = ref || "";
  page = p;
  filter = {
    ...blank(),
    ref: canScope(p) ? scopeRef : "",
    person_ref: canScope(p) ? String(personRef || "") : "",
    origin,
    focus,
    filter: p === "tasks" ? "open" : "",
    order: p === "tasks" ? "due" : "recent",
  };
  showFilters = Boolean(origin);
  shell();
  toolbar();
  window.scrollTo(0, 0);
  await list();
}

function drawer(title, html) {
  const d = $("drawer");
  if (d.contains($("notice"))) document.body.append($("notice"));
  d.innerHTML = `<header><h2 id="drawerTitle">${esc(title)}</h2>${btn("close", "x", "关闭")}</header><section>${html}</section>`;
  if (!d.open) d.showModal();
  else d.querySelector("[data-action=close]").focus({ preventScroll: true });
  d.scrollTop = 0;
}
function clearDetail() {
  if ($("drawer").open) return;
  if ($("drawer").contains($("notice"))) document.body.append($("notice"));
  $("drawer").replaceChildren();
  current = null;
  detailData = null;
  dirtyRecord = false;
  syncStatus();
}
$("drawer").addEventListener("close", clearDetail);
function close() {
  detailNo++;
  $("drawer").close();
  clearDetail();
}
async function detail(id, mode = "open") {
  const req = ++detailNo,
    ticket = seq;
  const d = await api("detail", null, { id });
  if (req !== detailNo || ticket !== seq) return;
  detailData = d;
  current = d.item;
  dirtyRecord = false;
  syncStatus();
  if (mode === "edit-row" || mode === "weigh") return editor(current, mode === "weigh");
  const m = current,
    links = [...d.links.memories, ...d.links.opinions];
  drawer(
    m.evidence_mode ? "印象详情" : "记忆详情",
    `<div class="tags">${badges(m)}</div><h2>${esc(m.subject)}</h2>
 <p class="statement">${esc(m.narrative || m.claim)}</p>
 ${m.narrative && m.narrative !== m.claim ? `<details class="fact-anchor"><summary>${m.evidence_mode ? "立场摘要" : "事实索引"}</summary><p>${esc(m.claim)}</p></details>` : ""}
 <div class="tags">${(m.tags || []).map((t) => token(t)).join("")}</div>
 <div class="actions">${btn("edit", "square-pen", "编辑", "", true, "plain-cta")}
 ${btn("pin", "star", m.is_core ? "移出核心" : "固定核心", m.id, true)}
 ${m.status === "active" && !m.expired && (!m.evidence_mode || state.settings.impressions) ? btn("locate-record", "share-2", "图谱定位", (m.evidence_mode ? "view:" : "memory:") + m.id, true) : ""}
 ${btn("status", m.status === "active" ? "archive" : "archive-restore", m.status === "active" ? (m.evidence_mode ? "撤回" : "归档") : "恢复生效", m.status === "active" ? (m.evidence_mode ? "retracted" : "archived") : "active", true)}</div>
 <dl><dt>把握度</dt><dd>${pct(m.confidence)}</dd>${m.importance !== undefined ? `<dt>重要度</dt><dd>${pct(m.importance)}</dd>` : ""}
 ${!m.evidence_mode ? `<dt>最后命中</dt><dd>${m.last_accessed_at ? dt(m.last_accessed_at) : "未命中"} · 共 ${fmt(m.access_count || 0)} 次</dd>` : ""}
 <dt>核心策略</dt><dd>${policy[m.core_policy]}</dd>
 <dt>当前判定</dt><dd>${esc(m.core_reason || "待复核")}</dd>
 ${m.core_policy === "auto" && m.core_note && m.core_note !== m.core_reason ? `<dt>复盘理由</dt><dd>${esc(m.core_note)}</dd>` : ""}
 ${m.core_turns ? `<dt>独立依据</dt><dd>${fmt(m.core_turns)} 轮对话</dd>` : ""}
 ${m.is_core && m.core_policy === "auto" && m.core_days ? `<dt>保留窗口</dt><dd>${fmt(m.core_days)} 天 · ${m.core_touched_at ? "上次相关命中 " + dt(m.core_touched_at) : "尚未因相关话题命中"}<br>随对话自动带入不续期</dd>` : ""}
 <dt>最近修改</dt><dd>${dt(m.updated_at)} · ${m.origin === "manual" ? "手动" : m.import_mode ? "旧库导入" : m.evidence_mode ? "夜间整理" : "自动整理"}</dd>
 ${m.event_date ? `<dt>事件日期</dt><dd>${esc(m.event_date)}</dd>` : ""}
 ${m.expires_at ? `<dt>有效至</dt><dd>${esc(m.expires_at)}</dd>` : ""}
 <dt>变更原因</dt><dd>${esc(m.reason)}</dd></dl>
 ${fadePreview(m)}
 ${d.core_changes?.length ? `<details class="core-log"><summary>核心变动 · ${fmt(d.core_changes.length)}</summary>${d.core_changes.map(change =>
   `<section><small>${change.selected ? "进入或保留核心" : "退出或留在普通层"} · ${dt(change.created_at)}</small><p>${esc(change.reason)}</p>${
      d.evidence.filter(e => change.evidence_ids.includes(e.id)).map(e => source(e)).join("")
    }</section>`).join("")}</details>` : ""}
 <h3>${m.import_mode ? "导入来源" : "原话依据"} · ${m.evidence_ids.length}</h3>${d.evidence
   .filter((e) => m.evidence_ids.includes(e.id))
   .map((e) => (m.superseded?.includes(e.id) ? token("修订前来源 · 不支持当前说法", "warn") : "") + source(e))
   .join("")}
 ${links.length ? `<h3>关联记忆与印象</h3>${links.map((l) => `<button class="related" data-action="open" data-value="${esc(l.id)}">${icon("link-2")}${esc(l.subject)} · ${esc(l.narrative || l.claim)}${icon("chevron-right")}</button>`).join("")}` : ""}
 <h3>历史版本 · ${d.versions.length}</h3>
 ${d.versions
   .map(
     (v) => `<details><summary>版本 ${v.version_no} · ${dt(v.created_at)}</summary>
 <p>${esc(v.snapshot.subject)} · ${esc(v.snapshot.narrative || v.snapshot.claim)}</p>
 <small>${esc(v.change_reason)}</small>
 ${d.evidence
   .filter((e) => v.snapshot.evidence_ids.includes(e.id))
   .map((e) => source(e))
   .join("")}
 ${btn("restore", "rotate-ccw", "恢复此版本", v.id, true)}</details>`,
   )
   .join("")}`,
  );
}
async function exitEditor(returnToItem = false) {
  if (busy) return;
  if (dirtyRecord && !(await confirmAction("放弃本次编辑？", "尚未保存的文字和调整将丢失。", "放弃修改")))
    return;
  dirtyRecord = false;
  syncStatus();
  if (returnToItem && current?.id) return detail(current.id);
  close();
}
$("drawer").addEventListener("cancel", (e) => {
  e.preventDefault();
  exitEditor().catch((err) => notice(err.message, true));
});
function fadePreview(m, preview = false) {
  if (m.evidence_mode) return "";
  const days = Math.max(30, state.settings.forget_days) * (0.5 + Number(m.importance));
  const edited = preview && current && ["claim", "subject", "importance", "confidence"].some(k => m[k] !== current[k]);
  const vote = edited ? 0 : m.core_vote || 0;
  const rounds = preview && current && current.claim !== m.claim ? 0 : m.core_turns ?? 0;
  const protectedItem =
    m.core_policy === "pinned" ||
    (m.core_policy === "auto" &&
      (preview
        ? m.kind !== "summary" &&
          m.state === "open" &&
          m.confidence >= 0.8 &&
          vote >= 0 && (m.importance >= 0.87 || (m.importance >= 0.74 && (rounds >= 3 || vote > 0)))
        : m.is_core));
  const title = preview ? "保存后淡忘预览" : "淡忘进度";
  const past = (m.expires_at && m.expires_at < localDay()) || (m.import_until && m.import_until <= Date.now() / 1000);
  const note =
    m.status && m.status !== "active"
      ? "当前已停用，未参与自动淡忘。"
      : past
        ? "已过期 · 不作为当前记忆注入"
        : protectedItem
          ? m.core_policy === "pinned" ? "手动固定 · 不自动降级" : "自动核心 · 降级前不会淡忘"
          : "";
  if (note) return `<div class="fade"><small>${title}</small><span>${note}</span></div>`;
  const last = Math.max(m.last_accessed_at || 0, m.observed_at || 0, m.updated_at || 0);
  const value = preview
    ? 0
    : Math.min(100, Math.max(0, Math.round(((Date.now() / 1000 - last) / 86400 / days) * 100)));
  const point = Math.round(2 + value * 2.66);
  return `<div class="fade"><span>${title}<b>${value}%</b></span>
 <svg viewBox="0 0 270 38" role="img" aria-label="基准周期 ${Math.round(days)} 天，已淡忘 ${value}%"><path d="M2 4V34H268M2 19H268" fill="none" stroke="currentColor" stroke-opacity=".16" stroke-dasharray="3 3"/>
 <path d="M2 4 268 34H2Z" fill="currentColor" opacity=".05"/>
 <path d="M2 4 268 34" fill="none" stroke="currentColor" stroke-width="1"/>
 <circle cx="${point}" cy="${4 + 0.3 * value}" r="2.6" fill="currentColor"/></svg>
 <small>约 ${Math.round(days)} 天 · 命中或修订后重新计时${m.expires_at ? "，到期日优先" : ""}</small></div>`;
}
function localDay() {
  const now = new Date();
  return [
    now.getFullYear(),
    String(now.getMonth() + 1).padStart(2, "0"),
    String(now.getDate()).padStart(2, "0"),
  ].join("-");
}
function editor(m, weightOnly = false) {
  current = m;
  const view = !!m.evidence_mode;
  const input = (name, type = "text", props = "") =>
    `<input name="${name}" type="${type}" value="${esc(m[name])}" ${props}>`;
  const slider = (name, label, max = 1) =>
    `<label class="wide">${label}<span class="slider">${input(name, "range", `min="0" max="${max}" step="0.01" style="--level:${pct(m[name] / max)}"`)}<output>${pct(m[name])}</output></span></label>`;
  const data = detailData?.item?.id === m.id ? detailData : null;
  const sources = data
    ? data.evidence.filter((e) => m.evidence_ids.includes(e.id))
    : items.filter((e) => e.id === m.source_id);
  const links = data ? [...data.links.memories, ...data.links.opinions] : [];
  const provenance = `<details class="wide"><summary>${m.import_mode ? "导入来源" : "原话依据"} · ${sources.length}</summary>${sources.map((e) => (m.superseded?.includes(e.id) ? token("修订前来源", "warn") : "") + source(e)).join("")}</details>
 ${links.length ? `<details class="wide"><summary>关联记忆与印象 · ${links.length}</summary>${links.map((l) => `<p>${esc(l.subject)} · ${esc(l.narrative || l.claim)}</p>`).join("")}</details>` : ""}`;
  const fields = `${!m.id ? `<label class="wide">类型<select name="kind">${options(state.kinds, m.kind)}</select></label>` : ""}
 <label class="wide">主题${input("subject", "text", "required maxlength=100")}</label>
 <label class="wide">第一人称正文<textarea name="narrative" rows="4" maxlength="600" placeholder="可选 · 留空时显示下方摘要">${esc(m.narrative)}</textarea></label>
 <label class="wide">${view ? "立场摘要" : "事实索引"}<textarea name="claim" required rows="3" maxlength="${m.import_mode ? 4000 : 600}">${esc(m.claim)}</textarea></label>
 ${!view ? `<label class="wide">标签 · 逗号分隔<input name="tags" value="${esc(m.tags.join("，"))}"></label>` : ""}
 <fieldset class="wide"><legend>核心策略</legend>${Object.entries(policy)
   .map(
     ([k, t]) =>
       `<label><input type="radio" name="core_policy" value="${k}" ${k === m.core_policy ? "checked" : ""}><span>${t}</span></label>`,
   )
   .join("")}</fieldset>`;
  drawer(
    weightOnly
      ? view
        ? "调整把握度"
        : "调整重要度"
      : m.id
        ? view
          ? "编辑印象"
          : "编辑记忆"
        : "从原话创建记忆",
    `<form id="editForm" class="fields">
 ${weightOnly ? `<h3 class="wide">${esc(m.subject)}</h3><p class="wide">${esc(m.narrative || m.claim)}</p>` : fields}
 ${view ? "" : slider("importance", "重要度")}
 ${view || !weightOnly ? slider("confidence", m.evidence_mode === "inferred" ? "推测把握度 · 上限 65%" : "把握度", m.evidence_mode === "inferred" ? 0.65 : 1) : ""}
 ${
   view || weightOnly
     ? ""
     : `<label>事件日期${input("event_date", "date")}</label><label>有效至${input("expires_at", "date")}</label>
 ${["project", "commitment"].includes(m.kind) || !m.id ? `<label class="wide">进度<select name="state">${options(progress, m.state)}</select></label>` : ""}`
 }
 ${view ? "" : `<div class="wide" id="fade">${fadePreview(m, true)}</div>`}
 <label class="wide">变更原因<input name="reason" required maxlength="500" value="${weightOnly ? "手动调整" + (view ? "把握度" : "重要度") : m.id ? "手动修订" : "从原话手动创建"}"></label>
 ${provenance}
 <div class="wide actions"><button class="primary">${icon("save")}保存</button>${btn("cancel-edit", "undo-2", "取消", "", true)}<small id="editState"></small></div></form>`,
  );
  if (weightOnly) $("editForm").querySelector("input[type=range]").focus();
}
function payload(form) {
  const fields = Object.fromEntries(new FormData(form));
  for (const key of ["importance", "confidence"]) if (key in fields) fields[key] = Number(fields[key]);
  if ("tags" in fields)
    fields.tags = fields.tags
      .split(/[,，]/)
      .map((t) => t.trim())
      .filter(Boolean);
  return fields;
}
function writeItem(m, fields) {
  const input = m.id
    ? { id: m.id, updated_at: m.updated_at, ...fields }
    : { source_id: m.source_id, ...fields };
  return api(m.evidence_mode ? "edit" : "save", input);
}
async function saveItem(m, fields) {
  const result = await writeItem(m, fields);
  dirtyRecord = false;
  await refresh();
  if ($("drawer").open) await detail(m.id || result.id);
  notice("已保存");
}

async function comparePicked() {
  const pair = items.filter((m) => selected.has(m.id));
  if (pair.length !== 2) return;
  const ticket = seq,
    rid = ++detailNo;
  const detailPair = await Promise.all(pair.map((m) => api("detail", null, { id: m.id })));
  if (seq !== ticket || rid !== detailNo) return;
  const [a, b] = detailPair.map((d) => d.item);
  const shared = a.evidence_ids.filter((i) => b.evidence_ids.includes(i));
  drawer(
    "对照两条记录",
    `<p class="feedback">${a.claim === b.claim && a.narrative === b.narrative ? "两条内容相同" : "两条内容有差异"} · ${shared.length ? `共有 ${shared.length} 条依据` : "依据不同"}</p>` +
      detailPair
        .map(
          ({
            item: m,
            evidence,
          }) => `<div class="side-by-side" data-tone="${sideOf(m)}"><div class="tags">${badges(m)}</div>
  <h3>${esc(m.subject)}</h3><p>${esc(m.narrative || m.claim)}</p>
  <small>把握度 ${pct(m.confidence)} · ${dt(m.observed_at || m.updated_at)}</small>
  <details><summary>${m.import_mode ? "导入来源" : "原话依据"} · ${m.evidence_ids.length}</summary>
  ${evidence
    .filter((e) => m.evidence_ids.includes(e.id))
    .map((e) => (m.superseded?.includes(e.id) ? token("修订前来源", "warn") : "") + source(e))
    .join("")}</details>
  ${btn("open", "arrow-up-right", "查看详情", m.id, true)}</div>`,
        )
        .join(""),
  );
}
const settingsSections = {
  timing: "整理与淡忘",
  recall: "检索与注入",
  live: "实时上下文",
  sharing: "共享范围",
  history: "运行记录",
};
let settingsSection = "timing";
function settingsTab(key) {
  if (!Object.hasOwn(settingsSections, key) || !$("settingsForm")) return;
  settingsSection = key;
  for (const button of document.querySelectorAll("#settingsTabs button"))
    button.setAttribute("aria-pressed", button.dataset.value === key);
  for (const area of document.querySelectorAll("#settingsForm [data-settings]"))
    area.hidden = area.dataset.settings !== key;
}
function injectionCards(entry) {
  return (entry.results || [])
    .map((item) => {
      const fields = Array.isArray(item.fields) ? item.fields : [];
      const raw = item.kind === "raw";
      const live = item.kind === "recent";
      const view = item.kind === "self_view" || item.kind === "other_view";
      const title = fields.slice(0, 3).join(" · ") || item.kind || "记忆内容";
      const body = fields[3] || "";
      const confidence = raw || live ? null : Number(fields[4] || 0) / 100;
      const details = fields.slice(view ? 5 : raw ? 4 : 5).filter(Boolean).join(" · ");
      return `<article class="inject-source"><div><b>${esc(title)}</b>${confidence == null ? "" : `<span>${esc(pct(confidence))}</span>`}</div>` +
        (body ? `<p>${esc(body)}</p>` : "") +
        `<small>${esc((item.reasons || []).join(" · ") || "实际召回结果")} · ${esc(item.kind || "记录")}${details ? ` · ${esc(details)}` : ""}</small></article>`;
    })
    .join("");
}
function injectionTrace(entry) {
  const items = entry.results || [];
  const sources = [["private", "私聊"], ["group", "群聊"]].map(([layer, name]) => {
    const rows = items.filter(item => item.layer === layer);
    const live = rows.filter(item => item.kind === "recent").length;
    const raw = rows.filter(item => item.kind === "raw").length;
    return '<span><b>' + name + '</b>即时 ' + live + ' · 原话 ' + raw +
      ' · 记忆 ' + (rows.length - live - raw) + '</span>';
  });
  const mixed = items.filter(item => !["private", "group"].includes(item.layer)).length;
  return '<div class="inject-trace">' + sources.join("") +
    (mixed ? '<span>混合或未分层 ' + mixed + '</span>' : "") +
    '<strong>' + esc(entry.disclosure || "未记录公开范围") + '</strong></div>' +
    (entry.reminder_text ? '<details class="inject-hint"><summary>查看本轮临时提醒</summary><p>' +
      esc(entry.reminder_text) + '</p></details>' : "");
}
function injectionDashboard(rows) {
  const current = rows[0];
  const fromCompanion = (entry) => entry?.origin === "autonomous_companion";
  const companion = fromCompanion(current);
  const sourceLabel = (entry) => fromCompanion(entry) ? "我只在乎你 · 主动读取" : "普通聊天";
  const textLabel = (entry) => fromCompanion(entry) ? "返回给「我只在乎你」的完整内容" : "实际追加给模型的完整内容";
  const pctUsed = current ? Math.max(0, Math.min(100, Math.round((current.chars / Math.max(1, current.budget)) * 100))) : 0;
  const pathText = (entry) => Object.values(entry.paths || {}).filter(Boolean).join(" · ") || (entry.injected ? "本地混合检索" : "没有命中可注入内容");
  const exactText = (entry) => entry.injected_text || entry.context || (fromCompanion(entry) ? "本次没有返回记忆内容。" : "本轮没有追加记忆内容。");
  const history = rows.length > 1
    ? rows.slice(1).map((entry) => '<details class="inject-entry"><summary><b>' +
      esc(sourceLabel(entry)) + ' · ' + esc(entry.persona_name || entry.persona_id) + '</b><span>' + dt(entry.created_at) + '</span><em>' +
      (entry.injected ? fmt(entry.appended_chars) + ' 字符 · ' + (entry.results || []).length + (fromCompanion(entry) ? ' 条返回' : ' 条实际注入') : '未命中') +
      '</em></summary><div class="inject-query"><small>' + esc(entry.channel) + ' · ' +
      esc(entry.session_label) + '</small><p>' + esc(entry.query) + '</p></div>' + injectionTrace(entry) +
      '<div class="inject-columns"><section><h4>本轮结果</h4><div class="inject-sources">' +
      (injectionCards(entry) || '<p class="feedback">没有命中内容。</p>') + '</div></section><section class="inject-exact"><h4>' + textLabel(entry) + '</h4><pre>' + esc(exactText(entry)) +
      '</pre></section></div></details>').join("")
    : '<p class="feedback">暂无记录。</p>';
  const currentPanel = current
    ? '<article class="inject-current' + (current.injected ? " is-injected" : " is-empty") + '"><div class="inject-current-head"><div><span class="inject-state">' + icon(current.injected ? "radio" : "circle-minus", 13) +
      (companion ? sourceLabel(current) : current.injected ? '最近一次实际注入' : '最近一次检索 · 未注入') + '</span><h3>' + esc(current.persona_name || current.persona_id) + '<small> · ' +
      esc(current.channel || (current.scope === "group" ? "群聊" : "私聊")) + '</small></h3><p>' + dt(current.created_at) + ' · ' + esc(current.session_label || "当前会话") + ' · ' + esc(pathText(current)) +
      '</p></div><div class="inject-budget"><b>' + fmt(current.chars) + ' <small>/ ' + fmt(current.budget) +
      ' 字符</small></b><i><em style="width:' + pctUsed + '%"></em></i><span>' + pctUsed + '% 预算使用</span></div></div>' +
      (companion ? '' : '<div class="inject-query"><small>触发这次注入的提问</small><p>' + esc(current.query) + '</p></div>') +
      injectionTrace(current) +
      '<div class="inject-columns"><section><h4>' + (current.injected ? (companion ? '返回条目' : '实际注入的条目') + ' <span>' + (current.results || []).length + '</span>' : '本轮没有命中记忆') + '</h4><div class="inject-sources">' +
      (injectionCards(current) || '<p class="feedback">没有命中内容。可查看「检索诊断」了解原因。</p>') + '</div></section><section class="inject-exact"><h4>' + textLabel(current) + '</h4><pre>' +
      esc(exactText(current)) + '</pre><small>' + (companion
        ? '共返回 ' + fmt(current.appended_chars) + ' 字符。即时片段计入总预算，不含陪伴插件自己的提示词。'
        : '记忆正文占预算 ' + fmt(current.chars) + ' 字符；包含系统提示包装后共追加 ' + fmt(current.appended_chars || 0) + ' 字符。') + '</small></section></div></article>'
    : '<div class="inject-empty">' + empty("本次插件运行期间还没有真实记忆命中", "scan-eye") +
      '<p>普通聊天和「我只在乎你」主动读取后，这里会显示内容、来源与预算。预览和检索诊断不会留下记录。</p></div>';
  $("list").innerHTML = '<section class="injection-board"><header class="inject-heading"><div><small>LIVE CONTEXT · ' + rows.length +
    ' 次检索</small><h2>记忆注入面板</h2><p>普通聊天显示追加给模型的内容，主动读取显示返回给「我只在乎你」的内容。两者都不代表消息已发出。</p></div>' +
    btn("refresh", "refresh-cw", "刷新记录", "", true) + '</header>' + currentPanel +
    '<details class="inject-history"><summary>' + icon("history", 16) + '最近检索记录 <span>' + rows.length + ' / 100</span></summary>' + history +
    '</details><p class="inject-retention">为避免额外长期保存私人对话，这些记录只保存在当前插件运行内，最多 100 次；插件重载后清空。</p></section>';
}

function diagnosis() {
  const external = state.settings.embedding_provider || state.settings.rerank_provider;
  $("list").innerHTML = `<form id="diagnoseForm" class="fields">
 <p class="scope-hint wide">预览一次检索会注入的内容，不增加记忆的命中次数。</p><label class="wide">会话<select name="ref" required>${peopleOptions()}</select></label>
 <label class="wide">问题<textarea name="q" rows="3" maxlength="1000" required></textarea></label>
 <div class="actions wide"><button class="plain-cta" ${scoped(state.people).length ? "" : "disabled"}>${icon("search")}试检索</button>${btn("rules", "sliders-horizontal", "检索与注入", "", true)}${token(external ? "已启用外部服务" : "本地检索")}</div></form><div id="matches"></div>`;
}
function modelUsagePanel() {
  const usage = state.model_usage || {};
  const periods = [
    ["最近 24 小时", usage.last_24h || {}],
    ["最近 7 天", usage.last_7d || {}],
  ];
  const metric = (label, row) => `<article class="usage-metric"><small>${label}</small><strong>${fmt(row.total || 0)} <em>tokens</em></strong><span>调用 ${fmt(row.calls || 0)} · 已回报 ${fmt(row.reported_calls || 0)}${row.unknown_calls ? ` · 未回报 ${fmt(row.unknown_calls)}` : ""}</span><div>输入 ${fmt((row.input_other || 0) + (row.input_cached || 0))} <i>·</i> 缓存 ${fmt(row.input_cached || 0)} <i>·</i> 输出 ${fmt(row.output || 0)}</div></article>`;
  const labels = { memory: "普通记忆整理", impressions: "夜间印象整理", legacy_memory: "旧记忆补整理" };
  const recent = (usage.recent || []).map((row) => {
    const reported = row.input_other != null && row.output != null;
    const detail = reported
      ? `总计 ${fmt(row.input_other + (row.input_cached || 0) + row.output)} · 输入 ${fmt(row.input_other + (row.input_cached || 0))} · 输出 ${fmt(row.output)}`
      : row.status === "success" ? "模型未回报 token 用量" : "调用失败 · token 用量未知";
    return `<article class="usage-entry"><div><b>${esc(labels[row.kind] || row.kind || "模型调用")}</b><small>${dt(row.created_at)} · ${esc(row.model || "未知模型")}</small></div><span class="usage-value${reported ? "" : " unknown"}">${detail}</span></article>`;
  }).join("");
  return `<div class="model-usage"><header><div><h3>${icon("database")}插件模型用量</h3><p>仅统计本插件发起、且模型返回的实际 token 用量。</p></div>${btn("refresh", "refresh-cw", "刷新用量", "", true)}</header><div class="usage-metrics">${periods.map(([label, row]) => metric(label, row)).join("")}</div><section class="usage-recent"><h4>最近调用</h4>${recent || `<p class="usage-empty">尚无记录。开始记忆整理后，这里会显示调用时间、模型与 token 用量。</p>`}</section><p class="usage-note">统计从此版本启用后开始，保留最近 1000 次记录。失败或模型未回报用量的请求会单独标出，不会估算；可选向量/重排服务当前不提供可读取的 token 账单，因此不计入上方合计。</p></div>`;
}
function settingsForm() {
  const s = state.settings;
  const active = scoped(Object.values(state.activity));
  const pending = (key) => active.reduce((v, r) => v + r[key], 0);
  const legacy = Object.entries(state.legacy || {})
    .filter(([id]) => !persona || id === persona)
    .reduce((n, [, v]) => n + v, 0);
  const toggle = (k, title) =>
    `<label class="switch">${title}<input name="${k}" type="checkbox" ${s[k] ? "checked" : ""}></label>`;
  const numeric = (k, title, min, max) =>
    `<label>${title}<input type="number" required min="${min}" max="${max}" name="${k}" value="${s[k]}"></label>`;
  const provider = (k, title) =>
    `<label>${title}<select name="${k}_provider">${option("", "关闭", !s[k + "_provider"])}${state.providers[k].map((p) => option(p, p, s[k + "_provider"] === p)).join("")}</select></label>`;
  $("list").innerHTML = `<div id="settingsTabs" role="group" aria-label="设置分区">${Object.entries(
    settingsSections,
  )
    .map(
      ([key, title]) =>
        `<button type="button" data-action="settings-tab" data-value="${key}">${title}</button>`,
    )
    .join("")}</div>
 <form id="settingsForm" class="fields"><p class="wide scope-hint">设置对全部人格生效。待整理数量和运行记录按所选人格显示。</p>
 <section class="wide" data-settings="timing"><h3 class="wide">${icon("bookmark")}普通记忆 · ${pending("memory_pending")} 条原话待处理</h3>
 <p class="feedback wide">每个会话达到轮次或空闲时间后，使用当前模型整理记忆。分段回复算一轮。手动和自动整理都可能产生模型费用。</p>
 ${toggle("auto_memory", "自动整理普通记忆")}${numeric("batch_chars", "每批输入字符上限（含夜间）", 5000, 200000)}
 ${numeric("memory_turns", "累计问答轮次", 1, 100)}${numeric("memory_idle_minutes", "空闲补整理（分钟，0 关闭）", 0, 1440)}
 <h3 class="wide">${icon("moon")}夜间整理印象 · ${pending("pending")} 条原话待处理</h3>${toggle("night", "自动夜间整理")}${toggle("impressions", "整理观点与印象")}
${numeric("hour", "每日整点（本地时间）", 0, 23)}<p class="feedback">每个人格分批处理积压内容；观点和印象由普通记忆与原话共同支撑。可在「观点与印象」页手动补跑。</p>
<h3 class="wide">${icon("clock-3")}普通记忆淡忘</h3>${numeric("forget_days", "基准淡忘周期（天）", 30, 3650)}
<p class="feedback wide">自动核心连续 180–360 天没有更新或相关话题命中时，会退回普通层；闲聊时顺带注入不续期。手动固定不会自动降级。普通记忆淡忘后会删除其历史版本；原话不再被记忆、印象或复盘引用时才随同轮回复一起删除。</p>
 </section><section class="wide" data-settings="live"><h3 class="wide">${icon("radio")}即时上下文 · 群聊与私聊接续</h3>
<p class="feedback wide">优先使用本会话。若同时开启原文共享和同一用户跨群聊与私聊共享，可自动补充本人最近的群聊、私聊各一轮，跳过已在上下文中的内容。私聊只辅助理解，不在群里复述；不带入他人的私聊。不额外请求模型。</p>
${toggle("live_context", "启用即时跨会话上下文")}${toggle("live_observe", "临时观察未 @ Bot 的群聊内容（仅短期缓存）")}
${numeric("live_thread_minutes", "群私话题接续（分钟，0 仅用近期窗口）", 0, 720)}
${numeric("live_proactive_tokens", "主动轮短期上下文上限（估算 Token）", 100, 1500)}
${numeric("live_tokens", "普通聊天短期上下文上限（估算 Token）", 100, 800)}
${numeric("live_user_minutes", "近期原话窗口（分钟，跨会话引用最多 30）", 1, 1440)}
${numeric("live_bot_minutes", "其他群聊中 Bot 已参与的上下文保留（分钟）", 1, 720)}
${numeric("live_observe_minutes", "未 @ 群聊旁观内容保留（分钟）", 1, 60)}
<p class="feedback wide">按发言时间接续对话，连发、插话和未回复的消息都算。每会话最多缓存 96 条消息（双方合计），共 128 个会话。每次带入多少取决于消息长度和 Token 上限。</p>
<p class="feedback wide">「我只在乎你」与普通聊天共用同一条话题线。默认回看 12 小时，读取、沉默和发言不清空，也不延长原话的有效期。已发送的主动私聊可接着追问；明确换题后不再自动接旧话。可在「查阅 → 实际注入」核对来源。</p>
<p class="feedback wide">话题接续需同时开启即时上下文、对话原文共享和同一用户共享。近期原话引用默认 30 分钟，其他成员对话 15 分钟，未参与的群消息 10 分钟。重载只恢复仍有效的本人对话，不恢复旁观消息。停用会清空即时缓存。</p>
 </section><section class="wide" data-settings="sharing"><h3 class="wide">${icon("lock-keyhole")}长期记忆跨会话共享</h3><p class="wide feedback">仅在同一人格、平台和机器人内生效。开启同一用户共享后，私聊可取本人参与的群聊和私聊记忆；群聊可取本群记忆和当前发言者自己的私聊记忆。重载恢复与双向自动补充还需要同时开启对话原文共享和即时上下文。</p>
 ${toggle("share_self", "她自己的观点")}${toggle("share_other", "同账号与受众的记忆、印象")}${toggle("share_raw", "同账号与受众的对话原文")}${toggle("share_same_user", "同一用户跨群聊与私聊共享记忆")}
 </section><section class="wide" data-settings="recall"><h3 class="wide">${icon("sliders-horizontal")}检索与上下文</h3><p class="wide feedback">控制每次回复可引用的记忆条数，以及注入上下文的字符预算。</p>
 ${numeric("core_limit", "每次核心注入上限", 1, 30)}${numeric("recall_limit", "普通召回条数上限", 1, 20)}
 ${numeric("context_chars", "注入字符上限", 600, 12000)}
 <h3 class="wide">${icon("database")}可选检索服务</h3><p class="wide feedback">启用后，所选服务将接收查询或部分记忆内容，可能产生费用。</p>${provider("embedding", "向量模型")}${provider("rerank", "重排模型")}
 </section><div class="actions wide"><button class="primary">${icon("save")}保存设置</button>${btn("refresh", "undo-2", "撤销更改", "", true)}
 ${legacy ? btn("legacy", "history", "补整理旧记录 · " + legacy, "", true) : ""}
 ${s.embedding_provider ? btn("index", "database", "补建索引 · " + state.stats.indexed, "", true) : ""}</div>
 <section class="wide history-log" data-settings="history">${modelUsagePanel()}<h3>普通记忆 · 各会话最近一次</h3>${
   scoped(state.memory_runs || [])
     .map(
       (r) =>
         `<p class="run"><b>${esc(r.persona_id)} · 尾号 ${esc(r.tail)}</b> · ${dt(r.last_run_at)}<br>${r.failed ? "失败 · " : ""}${esc(r.last_status)}</p>`,
     )
     .join("") || empty("暂无会话整理记录", "bookmark")
 }<h3>夜间印象 · 各人格最近一次</h3>${
   scoped(state.runs)
     .map(
       (r) =>
         `<p class="run"><b>${esc(r.persona_id)}</b> · ${dt(r.last_run_at)}<br>${esc(r.last_status)}</p>`,
     )
     .join("") || empty("暂无整理记录", "moon")
 }</section></form>`;
  const form = $("settingsForm");
  form.append(form.querySelector(".actions"));
  form.addEventListener(
    "invalid",
    () => settingsTab(form.querySelector(":invalid")?.closest("[data-settings]")?.dataset.settings),
    true,
  );
  settingsTab(settingsSection);
}

async function saving(task) {
  if (busy) return;
  busy = true;
  syncStatus();
  const roots = [$("top"), $("shell"), $("drawer")].filter((n) => !n.inert);
  for (const n of roots) n.inert = true;
  try {
    await task();
  } finally {
    for (const n of roots) n.inert = false;
    busy = false;
    syncStatus();
  }
}
function toggleStatus(m) {
  return m.status !== "active"
    ? { status: "active", reason: "手动恢复" }
    : m.evidence_mode
      ? { status: "retracted", reason: "手动撤回" }
      : { status: "archived", reason: "手动归档" };
}
async function batch(mode) {
  const change = (m) => {
    if (mode === "reduce" && !m.evidence_mode && m.importance > 0)
      return { importance: Math.max(0, Math.round(m.importance * 100) - 10) / 100, reason: "批量调整重要度" };
    if (mode === "pin" && !m.is_core) return { core_policy: "pinned", reason: "批量固定到核心" };
    if (mode === "exclude" && m.is_core) return { core_policy: "excluded", reason: "批量排除核心" };
    if (mode === "archive" || mode === "restore") return toggleStatus(m);
  };
  const jobs = items
    .filter((m) => selected.has(m.id))
    .map((m) => [m, change(m)])
    .filter(([, v]) => v);
  const label = {
    reduce: "下调重要度",
    archive: "归档记忆或撤回印象",
    restore: "恢复记录",
    pin: "固定到核心",
    exclude: "移出核心",
  }[mode];
  if (!jobs.length || !label) return;
  const explanation =
    mode === "reduce"
      ? "重要度降低 10 个百分点，最低至 0%。自动筛选的记忆可能移出核心。"
      : mode === "archive"
        ? "停止调用，保留原话和版本，可在「归档与撤回」恢复。"
        : mode === "exclude"
          ? "将排除自动入选，普通记忆会重新参与淡忘。"
          : "将产生新版本，保留原内容。";
  if (
    !(await confirmAction(
      `${label} · ${jobs.length} 条？`,
      `${explanation} ${jobs.length !== selected.size ? `跳过 ${selected.size - jobs.length} 条不适用记录。` : ""}`,
      "确认",
    ))
  )
    return;
  const failures = [];
  await saving(async () => {
    for (const [i, [m, payload]] of jobs.entries()) {
      $("sync").textContent = `保存 ${i + 1} / ${jobs.length}`;
      try {
        await writeItem(m, payload);
      } catch (e) {
        failures.push({ title: m.subject, error: e.message });
      }
    }
    await refresh();
  });
  if (failures.length) {
    drawer(
      "批量操作结果",
      `<p>已完成 ${jobs.length - failures.length} 条，${failures.length} 条未完成。</p>${failures.map((f) => `<p class="run">${esc(f.title)} · ${esc(f.error)}</p>`).join("")}`,
    );
  } else notice(`已完成 · ${jobs.length} 条`);
}
async function exportItems() {
  const subset = items.filter((m) => !selected.size || selected.has(m.id));
  if (!subset.length) return;
  if (
    !(await confirmAction(
      `导出 ${subset.length} 条记录？`,
      "仅导出当前会话筛选或勾选的条目，包括文本、标签和原话编号。文件不含对话原文、账号或版本历史，请妥善保存。",
      "导出 JSON",
    ))
  )
    return;
  const fields = [
    "id",
    "kind",
    "subject",
    "claim",
    "narrative",
    "import_mode",
    "import_source",
    "tags",
    "confidence",
    "importance",
    "core_policy",
    "is_core",
    "evidence_mode",
    "evidence_ids",
    "origin",
    "state",
    "status",
    "event_date",
    "expires_at",
    "observed_at",
    "updated_at",
    "last_accessed_at",
    "access_count",
  ];
  const records = subset.map((m) => Object.fromEntries(fields.map((k) => [k, m[k]])));
  const blob = new Blob([JSON.stringify({ exported: new Date().toISOString(), records }, null, 2)], {
    type: "application/json",
  });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `爱：天空覆层的观测者-${localDay()}.json`;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}
async function deskAction(key, v) {
  switch (key) {
    case "display":
      if (!displayModes[v] || !isLedger(page)) return;
      display = v;
      try {
        localStorage.setItem("perspective-memory-panel-view", v);
      } catch {}
      heading();
      paintRows();
      return;
    case "filters":
      showFilters = !showFilters;
      toolbar();
      return;
    case "deselect":
      clearSelection();
      paintRows();
      return;
    case "bulk":
      return batch(v);
    case "export":
      return exportItems();
    case "compare":
      return comparePicked();
    case "settings-tab":
      settingsTab(v);
      return;
    case "rules":
      settingsSection = "recall";
      return navigate("settings");
    case "edit-row":
    case "weigh":
      return detail(v, key);
    case "item-status": {
      const m = items.find((m) => m.id === v);
      if (!m) return;
      const title =
        m.status !== "active" ? "恢复生效？" : m.evidence_mode ? "撤回这条印象？" : "归档这条记忆？";
      if (await confirmAction(title, `「${m.subject}」的原话和历史版本都会保留。`))
        return saving(() => saveItem(m, toggleStatus(m)));
      return;
    }
    case "cancel-edit":
      return exitEditor(true);
    case "profile": {
      const ref = filter.ref;
      const personRef = filter.person_ref;
      page = domains[v] ? v : "views";
      filter = {
        ...blank(),
        ref,
        person_ref: personRef,
        kind: v === "self_reflection" ? "self_view" : modes[v] ? "other_view" : "",
        profile: modes[v] ? v : "",
      };
      showFilters = false;
      shell();
      toolbar();
      return list();
    }
    default:
      return action(key, v);
  }
}

async function action(key, v) {
  if (key === "menu") {
    menu(!document.body.classList.contains("menu-open"));
    return;
  }
  if (key === "close") return exitEditor();
  if (key === "page") {
    if (v === "settings" && page !== "settings") settingsSection = "timing";
    return navigate(v);
  }
  if (key === "refresh") {
    if (!dirty || (await confirmAction("重新载入？", "将放弃尚未保存的设置。"))) {
      dirty = false;
      return refresh();
    }
    return;
  }
  if (key === "person") return navigate("library", "", "", v);
  if (key === "clear-person") {
    filter.person_ref = "";
    filter.offset = 0;
    shell();
    toolbar();
    return list();
  }
  if (key.startsWith("graph-")) return MemoryGraph.action(key, v);
  if (key === "locate-record") {
    close();
    return navigate("graph", "", v);
  }
  if (key === "episode") {
    const result = await api("episode", null, { id: v });
    const messages = [result.episode, result.paired].filter(Boolean).sort((a, b) => a.id - b.id);
    drawer(
      "原话依据",
      messages
        .map(
          (e) =>
            token(
              e.id === result.episode.id ? "所选原话" : "同轮上下文",
              e.id === result.episode.id ? "kind" : "",
            ) + source(e),
        )
        .join(""),
    );
    return;
  }
  if (key === "open") return detail(v);
  if (key === "clear") return navigate(page, page === "graph" ? "" : filter.ref);
  if (key === "prev" || key === "next") {
    filter.offset = Math.max(
      0,
      filter.offset + (key === "prev" ? -1 : 1) * (["people", "raw"].includes(page) || isLedger(page) || page === "views" ? 30 : 1),
    );
    await list();
    window.scrollTo(0, 0);
    return;
  }
  if (key === "pin") {
    const m = $("drawer").open && current?.id === v ? current : items.find((i) => i.id === v);
    if (m)
      await saving(() =>
        saveItem(m, {
          core_policy: m.is_core ? "excluded" : "pinned",
          reason: m.is_core ? "手动排除核心" : "手动固定核心",
        }),
      );
    return;
  }
  if (key === "edit") return editor(current);
  if (key === "extract") {
    const e = items.find((i) => i.id === Number(v));
    return editor({
      source_id: e.id,
      claim: e.content.slice(0, 600),
      subject: "",
      kind: "fact",
      tags: [],
      state: "open",
      importance: 0.6,
      confidence: 1,
      core_policy: "auto",
    });
  }
  if (key === "status") {
    if (await confirmAction(v === "active" ? "恢复生效？" : "停止调用这条记录？", "原话和版本历史都会保留。"))
      await saving(() => saveItem(current, toggleStatus(current)));
    return;
  }
  if (key === "restore" && (await confirmAction("恢复此版本？", "当前内容会保存为历史版本。", "恢复"))) {
    return saving(async () => {
      await api(current.evidence_mode ? "restore" : "save", {
        id: current.id,
        updated_at: current.updated_at,
        version_id: v,
        restore_id: v,
      });
      await refresh();
      await detail(current.id);
      notice("已恢复");
    });
  }
  if (key === "run" || key === "impressions-run" || key === "index" || key === "legacy") {
    if (dirty) {
      notice("请先保存设置", true);
      return;
    }
    if (
      run ||
      !(await confirmAction(
        key === "legacy"
          ? "补整理一批旧版原话？"
          : key === "impressions-run"
            ? "立即整理积压的观点与印象？"
            : key === "run"
              ? "仅整理普通记忆？"
              : "补建最多 48 条索引？",
        key !== "index"
          ? "使用当前聊天模型处理" +
              personaLabel() +
              "的" +
              (key === "legacy"
                ? "旧记录。"
                : key === "impressions-run"
                  ? "积压原话与记忆，整理印象并复盘自动核心。被本人新原话推翻的导入核心会归档，可恢复。"
                  : "已完成的问答，每个待处理会话一批，不生成观点或印象。") +
              "可能产生费用。" +
              (filter.ref ? " 此操作按人格处理全部待整理会话，不限当前筛选。" : "")
          : "记忆内容会发送给已选向量服务，可能产生费用。",
        "开始",
      ))
    )
      return;
    run = true;
    shell();
    try {
      const r = await api(key === "index" ? "index" : "run", {
        confirm: true,
        persona_id: persona,
        legacy: key === "legacy",
        impressions: key === "impressions-run",
      });
      notice(
        key === "index"
          ? r.message
          : !r.ok
            ? r.results?.find((item) => !item.ok)?.message || r.message || "整理未完成，查看整理状态"
            : r.results?.length
              ? "整理完成"
              : "没有待处理的记录",
        !r.ok,
      );
    } finally {
      run = false;
      if (dirty || dirtyRecord) {
        shell();
        notice("整理已结束，保存当前修改后刷新查看");
      } else await refresh();
    }
  }
}
function guarded(fn) {
  return async (event) => {
    const el = event.target.closest("button") || event.submitter;
    if (el) el.disabled = true;
    try {
      await fn(event);
    } catch (error) {
      notice(error.message || "操作失败", true);
    } finally {
      if (el) el.disabled = false;
    }
  };
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-action]");
  if (b && !busy) guarded(() => deskAction(b.dataset.action, b.dataset.value))(e);
});
document.addEventListener(
  "submit",
  guarded(async (e) => {
    const form = e.target;
    if (!form.id) return;
    e.preventDefault();
    const fields = Object.fromEntries(new FormData(form));
    if (form.id === "editForm") {
      await saving(() => saveItem(current, payload(form)));
    } else if (form.id === "settingsForm") {
      const values = {};
      for (const [k, v] of Object.entries(state.settings)) {
        values[k] =
          typeof v === "boolean"
            ? form.elements[k].checked
            : typeof v === "number"
              ? Number(fields[k])
              : fields[k];
      }
      if (
        ["embedding_provider", "rerank_provider"].some((k) => values[k] && values[k] !== state.settings[k]) &&
        !(await confirmAction(
          "启用外部检索服务？",
          "选中的服务将接收查询和部分记忆内容，可能按次计费。",
          "启用",
        ))
      )
        return;
      if (
        ["share_self", "share_other", "share_raw", "share_same_user"].some((k) => values[k] && !state.settings[k]) &&
        !(await confirmAction(
          "启用跨会话共享？",
          "跨会话记忆会按平台、机器人、人格和发言者身份过滤。群聊可读取本群公开记录；其他人的私聊不会进入群聊上下文。原话仍需单独开启共享。",
          "启用",
        ))
      )
        return;
      if (
        values.live_context && !state.settings.live_context &&
        !(await confirmAction(
          "开启实时跨会话上下文？",
          `相关片段可能随请求发给当前模型。开启本人群私共享后，话题接续 ${values.live_thread_minutes || "仅近期窗口"}${values.live_thread_minutes ? " 分钟" : ""}，普通聊天最多约 ${values.live_tokens} Token，主动轮最多约 ${values.live_proactive_tokens} Token。其他用户私聊不会进入群聊。不额外调用模型。`,
          "开启",
        ))
      )
        return;
      await saving(async () => {
        await api("settings", values);
        dirty = false;
        await refresh();
        notice("设置已保存");
      });
    } else if (form.id === "diagnoseForm") {
      const r = await api("diagnose", { ref: Number(fields.ref), q: fields.q });
      if (!$("matches") || !form.isConnected) return;
      $("matches").innerHTML =
        `<h3>命中 ${r.results.length} 条 · ${r.elapsed} ms</h3><div class="tags">${token(r.history ? "历史查询" : "当前查询")}${token(r.chars + " / " + r.budget + " 字符")}${token("候选 " + (r.counts.ranked + r.counts.raw))}${Object.values(
          r.paths,
        )
          .map((v) => token(v))
          .join("")}</div>
   ${
     r.results
       .map(
         (
           m,
         ) => `<article class="hit"><div class="tags">${token(m.fields[0], "kind")} ${m.reasons.map((t) => token(t)).join("")} ${m.kind !== "raw" ? btn("open", "arrow-up-right", "查看记忆", m.id) : ""}</div>
   <p>${esc(m.fields.slice(1).join(" · "))}</p><small>${m.evidence_ids.map((i) => "#" + i).join(" / ")} · ${m.score}</small></article>`,
       )
       .join("") || empty("没有可用的记忆", "search")
   }
   <details><summary>实际注入文本</summary><pre>${esc(r.context)}</pre></details>`;
    }
  }),
);

document.addEventListener("input", (e) => {
  const el = e.target;
  if (el.type === "range" && el.form?.id === "editForm") {
    el.nextElementSibling.textContent = pct(el.value);
    el.style.setProperty("--level", pct(el.value / el.max));
  }
  if (el.form?.id === "settingsForm") {
    dirty = true;
    syncStatus();
  }
  if (el.form?.id === "editForm") {
    dirtyRecord = true;
    syncStatus();
    $("editState").textContent = "未保存";
    if ($("fade")) $("fade").innerHTML = fadePreview({ ...current, ...payload(el.form) }, true);
  }
  if (el.id === "query") {
    if (e.isComposing) return;
    filter.focus = "";
    filter.q = el.value;
    filter.offset = 0;
    clearSelection();
    clearTimeout(debounce);
    seq++;
    $("list").inert = true;
    debounce = setTimeout(() => list().catch((e) => notice(e.message, true)), 220);
  }
});
document.addEventListener(
  "change",
  guarded(async (e) => {
    const el = e.target;
    if (el.id === "pickAll" || el.matches(".pick")) {
      if (el.id === "pickAll") {
        selected.clear();
        if (el.checked) for (const m of items) selected.add(m.id);
      }
      const picks = el.id === "pickAll" ? $("list").querySelectorAll(".pick") : [el];
      for (const pick of picks) {
        pick.checked = el.checked;
        if (el.checked) selected.add(pick.value);
        else selected.delete(pick.value);
      }
      selectionBar();
      return;
    }
    if (el.id === "persona") {
      if (!(await mayLeave())) {
        el.value = persona;
        return;
      }
      persona = el.value;
      cachedTotals = null;
      await navigate(page, "");
    } else if (el.id === "ref") {
      scopeRef = el.value;
      cachedTotals = null;
      filter.person_ref = "";
      if (page === "diagnose") {
        filter.ref = scopeRef;
        filter.person_ref = "";
        $("diagnoseForm").elements.ref.value = scopeRef;
        $("matches").replaceChildren();
      } else {
        filter.ref = scopeRef;
        filter.offset = 0;
        filter.focus = "";
        filter.tag = "";
        if (!filter.ref) filter.profile = "";
        shell();
        toolbar();
        await list();
      }
    } else if (el.form?.id === "diagnoseForm" && el.name === "ref") {
      $("ref").value = scopeRef = filter.ref = el.value;
      $("matches").replaceChildren();
    } else if (["weight", "tag", "origin", "review"].includes(el.id)) {
      filter[el.id] = el.value;
      clearSelection();
      toolbar();
      paintRows();
    } else if (["kind", "order", "filter", "start", "end", "profile"].includes(el.id)) {
      if (
        el.type === "date" &&
        el.value &&
        ((el.id === "start" && filter.end && el.value > filter.end) ||
          (el.id === "end" && filter.start && el.value < filter.start))
      ) {
        el.value = filter[el.id];
        notice("起始日期不能晚于结束日期", true);
        return;
      }
      filter[el.id] = el.value;
      if (
        page === "views" &&
        el.id === "kind" &&
        ((filter.kind === "self_view" && filter.profile === "inferred") ||
          (filter.kind === "other_view" && filter.profile === "self_reflection"))
      ) {
        filter.profile = "";
        toolbar();
      }
      if (
        el.id === "profile" &&
        ((filter.kind === "self_view" && filter.profile === "inferred") ||
          (filter.kind === "other_view" && filter.profile === "self_reflection"))
      ) {
        filter.kind = "";
        toolbar();
      }
      filter.focus = "";
      filter.offset = 0;
      if (el.type === "date") toolbar();
      await list();
    }
  }),
);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && document.body.classList.contains("menu-open")) menu(false);
  if ($("confirm").open) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
    const form = $("editForm") || $("settingsForm");
    if (form) {
      e.preventDefault();
      if (!busy) form.requestSubmit();
    }
  }
  if (
    e.key === "/" &&
    !e.ctrlKey &&
    !e.metaKey &&
    !e.altKey &&
    !e.target.matches("input,textarea,select") &&
    !document.querySelector("dialog[open]") &&
    $("query") &&
    !document.body.classList.contains("menu-open")
  ) {
    e.preventDefault();
    $("query").focus();
  }
});
window.addEventListener("beforeunload", (e) => {
  if (dirty || dirtyRecord || busy) {
    e.preventDefault();
    e.returnValue = "";
  }
});
window.addEventListener("resize", () => {
  if (window.innerWidth > 880 && document.body.classList.contains("menu-open")) menu(false);
});
function setupTheme() {
  const root = document.documentElement;
  const button = $("themeSwitch");
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  let preference = root.dataset.panelTheme;
  const apply = () => {
    const host = root.dataset.theme;
    const fallback = root.classList.contains("dark") || media.matches ? "dark" : "light";
    const mode = preference || (host === "dark" || host === "light" ? host : fallback);
    if (root.dataset.panelTheme !== mode) root.dataset.panelTheme = mode;
    button.setAttribute("aria-checked", String(mode === "dark"));
    button.title = mode === "dark" ? "切换到白天模式" : "切换到夜间模式";
  };
  button.innerHTML = icon("sun", 16) + icon("moon", 16);
  apply();
  button.hidden = false;
  button.addEventListener("click", () => {
    preference = root.dataset.panelTheme === "dark" ? "light" : "dark";
    apply();
    try { localStorage.setItem(panelThemeKey, preference); } catch {}
  });
  window.addEventListener("storage", (event) => {
    if (event.key !== panelThemeKey && event.key !== null) return;
    preference = ["dark", "light"].includes(event.newValue) ? event.newValue : null;
    apply();
  });
  new MutationObserver(apply).observe(root, { attributes: true, attributeFilter: ["data-theme", "class"] });
  media.addEventListener?.("change", apply);
}
function setupDesk() {
  setupTheme();
  try {
    const pref = localStorage.getItem("perspective-memory-panel-view");
    if (Object.hasOwn(displayModes, pref)) display = pref;
  } catch {}
  document.querySelector(".brand").innerHTML =
    `<button type="button" id="menuButton" data-action="menu" aria-label="菜单" aria-controls="side" aria-expanded="false" class="icon">${icon("menu", 19)}</button>${crest}<strong>爱：天空覆层的观测者</strong>`;
  $("who").insertAdjacentHTML("afterbegin", icon("user-round", 15));
  $("where").insertAdjacentHTML("afterbegin", icon("messages-square", 15));
}
async function init() {
  setupDesk();
  $("list").innerHTML = empty("正在读取记忆", "loader-circle");
  bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
  if (!bridge) throw Error("未连接到 AstrBot 插件页面");
  await bridge.ready();
  await refresh();
}
init().catch((e) => {
  $("list").innerHTML = empty(e.message, "circle-alert") + btn("retry", "refresh-cw", "重新连接", "", true);
});
document.addEventListener("click", (e) => {
  if (e.target.closest('[data-action="retry"]')) location.reload();
});
