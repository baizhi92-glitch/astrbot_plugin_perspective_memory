"use strict";

// The job lives outside the panel. Navigation does not abandon a confirmed write.
// Keep only counters and the final report; never cache the old file or samples.
let migrationJob = null;
const migrationRunning = () => !!migrationJob && !["done", "failed", "unknown"].includes(migrationJob.phase);
const migrationPhases = {
  submitting: "正在提交导入请求", queued: "正在等待其他整理任务结束",
  reading: "正在读取旧库", checking: "正在核对范围与重复项",
  writing: "正在写入记忆", committing: "正在提交数据库事务",
  reconnecting: "正在重新获取进度", legacy: "正在核对并写入记忆",
};
function migrationLimit(promise, ms) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(Error("等待响应超时")), ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}
function renderMigrationStatus() {
  if (!migrationJob) return;
  syncStatus();
  if (page === "migration" && $("mcReport")) $("mcReport").renderJob?.();
}
function migrationTick() {
  const job = migrationJob;
  if (!job || !migrationRunning()) return;
  const bar = $("mcProgress");
  if (bar) {
    const timed = job.total > 0 && (job.phase === "checking" || job.phase === "writing");
    const count = timed ? fmt(job.processed) + " / " + fmt(job.total) + " 条 · " + Math.floor(job.processed * 100 / job.total) + "%" :
      job.expected ? "预计 " + fmt(job.expected) + " 条" : "";
    $("mcStep").textContent = migrationPhases[job.phase] || "正在处理";
    $("mcCount").textContent = count;
    $("mcElapsed").textContent = "已用时 " + Math.floor((performance.now() - job.since) / 1000) + " 秒";
    if (timed) {
      bar.max = job.total;
      bar.value = job.processed;
    } else bar.removeAttribute("value");
  }
}
function beginMigration(job) {
  migrationJob = job;
  job.since = performance.now() - Math.max(0, job.started ? Date.now() - job.started * 1000 : 0);
  job.timer = setInterval(migrationTick, 1000);
  renderMigrationStatus();
}
function finishMigration(job, phase, result) {
  if (job !== migrationJob || !migrationRunning()) return;
  clearInterval(job.timer);
  job.phase = phase;
  job.result = result;
  renderMigrationStatus();
  if (phase === "done") {
    notice("导入完成 · 已写入 " + fmt(result.written) + " 条");
    // A slow snapshot must neither keep the report waiting nor replace another page.
    syncAfterImport();
  } else notice(result.message, true);
}
function uncertainImport(job) {
  finishMigration(job, "unknown", {message:"连接中断，无法确认是否写入。请先重新预览，核对已导入的条目，不要重复提交。"});
}
async function followMigration(job) {
  let failures = 0;
  while (migrationJob === job && migrationRunning()) {
    try {
      const response = await migrationLimit(api("import-status", null, {id:job.id}), 10000);
      const status = response.job;
      if (!status || status.id !== job.id) return uncertainImport(job);
      if (status.phase === "done" || status.phase === "failed") {
        finishMigration(job, status.phase, status.result);
        return;
      }
      failures = 0;
      Object.assign(job, {phase:status.phase, processed:status.processed, total:status.total});
    } catch {
      if (++failures >= 3) return uncertainImport(job);
      job.phase = "reconnecting";
    }
    migrationTick();
    await new Promise(resolve => setTimeout(resolve, failures ? 1800 : document.hidden ? 2000 : 600));
  }
}
function resumeMigration(snapshot) {
  const active = snapshot.import_job;
  if (!active?.id || migrationRunning() || (active.id === migrationJob?.id && migrationJob.phase !== "unknown")) return;
  const job = {...active, label:active.persona};
  beginMigration(job);
  followMigration(job);
}
async function submitMigration(payload, plan, label) {
  if (migrationRunning()) return;
  const background = !!state.import_progress;
  const job = {label, persona:payload.persona, source:payload.source, expected:plan.accepted,
    phase:background ? "submitting" : "legacy"};
  beginMigration(job);
  try {
    const result = await migrationLimit(api("import", {...payload, confirm:true, token:plan.token, background}),
      background ? 30000 : 180000);
    if (result.job?.id) {
      Object.assign(job, result.job);
      migrationTick();
      return followMigration(job);
    }
    if (Number.isInteger(result.written)) finishMigration(job, "done", result);
    else uncertainImport(job);
  } catch (error) {
    if (error.pluginResponse) finishMigration(job, "failed", {message:error.message});
    else uncertainImport(job);
  }
}

function mountMigration() {
  const persons = new Map([...(state.import_personas || []), ...state.personas].map(p => [p.id, p.name]));
  if (!persons.size) persons.set("default", "默认人格");
  const target = persona || (persons.size === 1 ? persons.keys().next().value : "");
  $("list").innerHTML = `<div class="migration">
    <section class="migration-setup">
      <header>${icon("migrate", 22)}<div><h2 id="mcTitle">我会牢牢记住你</h2><small id="mcSub">Memory Companion → 爱：天空覆层的观测者</small></div></header>
      <label>读取来源<select id="mcSource">
        <optgroup label="我会牢牢记住你">
          <option value="local">我会牢牢记住你 · 本机数据库</option>
          <option value="jsonl">我会牢牢记住你 · JSONL</option>
        </optgroup>
        <optgroup label="LivingMemory">
          <option value="living_file">LivingMemory · 备份 / 导出文件</option>
          <option value="living_local">LivingMemory · 本机数据库</option>
        </optgroup>
      </select></label>
      ${livingFields}
      <label id="mcFileRow" hidden>旧库文件 · 最大 32 MB<input type="file" id="mcFile" accept=".jsonl,application/x-ndjson"></label>
      <label id="mcPersonaRow">导入到人格<select id="mcPersona">${option("", "请选择人格", !target)}${[...persons].map(([id, label]) => option(id, label, id === target)).join("")}</select></label>
      ${livingTargets}
      <label id="mcRefRow">会话范围<select id="mcRef"></select></label>
      ${livingOptions}
      <p id="mcHint"></p>
      <button type="button" id="mcPreview" class="plain-cta">${icon("scan-search")}预览导入</button>
      <small>仅复制记忆，不改旧库。不调用模型，也不会把旧摘要当作原话。</small>
    </section>
    <section class="migration-report" id="mcReport" aria-live="polite"></section>
  </div>`;
  const report = $("mcReport"), source = $("mcSource"), file = $("mcFile"),
    person = $("mcPersona"), ref = $("mcRef"), preview = $("mcPreview");
  let revision = 0;
  const living = mountLiving(source, person, ref, report, reset);
  const canPreview = () => living.active() ? living.allowed() : !!person.value && (source.value !== "jsonl" || !!file.files.length);
  const actionName = () => living.active() && !living.catalogue() ? "读取来源" : "预览导入";
  function reset(updateScope = false) {
    revision++;
    living.sync();
    const lm = living.active();
    $("mcTitle").textContent = lm ? "LivingMemory" : "我会牢牢记住你";
    $("mcSub").textContent = lm ? "迁移到爱：天空覆层的观测者" : "Memory Companion → 爱：天空覆层的观测者";
    $("mcPersonaRow").hidden = $("mcRefRow").hidden = lm && !living.catalogue();
    preview.innerHTML = icon("scan-search") + actionName();
    if (updateScope) report.updateScopes("");
    $("mcFileRow").hidden = source.value !== "jsonl";
    $("mcHint").textContent = lm ? living.hint() : source.value === "local"
      ? "读取同一台 AstrBot 的主库。仅接收原人格一致或未标人格的记忆，私聊和群聊分开。"
      : "使用旧插件的便携导出文件。缺少有效状态的记录将归档，核对后才能生效。";
    preview.disabled = !canPreview();
    if (lm) return living.overview();
    report.innerHTML = `<div class="migration-empty">${icon("layers", 30)}<h2>先核对，再写入</h2>
      <p>这里会列出目标会话、分类、内容样例和跳过原因。<br>预览不会修改任何记忆。</p></div>`;
  }
  report.updateScopes = (selected = ref.value) => {
    ref.innerHTML = option("", "按原会话自动匹配", !selected) + state.people
      .filter(p => p.persona_id === person.value)
      .map(p => option(p.ref, personTitle(p), String(p.ref) === selected)).join("");
  };
  for (const field of [source, file, person, ref]) field.addEventListener("change", () => reset(field === person || field === source));
  reset(true);

  const rows = dict => Object.entries(dict).map(([title, n]) =>
    `<div><span>${esc(title)}</span><b>${fmt(n)}</b></div>`).join("");
  const show = (result, name, done = false, output = report) => {
    const { total, accepted, skipped, core, archived, samples, routes, reasons, kinds } = result;
    output.innerHTML = `<header><div><small>${done ? "已完成" : "导入预览"} · ${esc(name)}</small>
      <h2>${done ? "已写入" : "可导入"} ${fmt(accepted)} 条记忆</h2></div>
      ${!done && accepted ? `<button type="button" id="mcApply" class="primary">${icon("migrate")}确认导入</button>` : ""}</header>
      <div class="mc-stats">${[["来源总数", total], ["直接生效", accepted - archived], ["归档待核对", archived], ["跳过", skipped]]
        .map(([label,n]) => `<div><small>${label}</small><strong>${fmt(n)}</strong></div>`).join("")}</div>
      ${accepted ? `<div class="tags">${core ? token("含核心 " + fmt(core), "gold") : ""}${Object.entries(kinds).map(([k, n]) => token(k + " " + fmt(n))).join("")}</div>` : ""}
      ${result.origin === "livingmemory" ? `<p class="lm-route">LivingMemory · ${esc(result.original || "未标人格")} / ${esc(result.adapter)} → ${esc(name)} / ${esc(result.platform)} · 机器人 …${esc(result.bot_tail)}</p>` : ""}
      ${archived ? `<p class="mc-warn">${fmt(archived)} 条${result.origin === "livingmemory" ? "用户核心块缺少完整人格归属" : "没有有效状态"}。请在「归档与撤回」核对后再恢复，不会自动召回。</p>` : ""}
      ${skipped ? `<div class="mc-rows"><h3>跳过原因</h3>${rows(reasons)}</div>` : ""}
      ${accepted ? `<details class="mc-rows" ${Object.keys(routes).length <= 4 ? "open" : ""}><summary>会话归属 · ${Object.keys(routes).length}</summary>${rows(routes)}</details>` : `<p>没有可写入的记忆。请核对来源与目标会话。</p>`}
      ${done ? `<div class="actions"><button type="button" id="mcOpen">${icon("library")}查看导入记录</button>
        ${archived && archived < accepted ? `<button type="button" id="mcArchives">${icon("archive")}查看归档</button>` : ""}</div>` : ""}
      ${samples.length ? `<h3>内容样例 · ${samples.length} 条</h3>${samples.map(item =>
        `<article><div>${token(item.kind)} ${item.core ? token("核心", "gold") : ""}${item.status === "archived" ? token("归档待核对", "warn") : ""}<strong>${esc(item.title)}</strong></div>
         <p>${esc(item.text)}</p><small>${esc(item.location)} · ${dt(item.date)}</small></article>`).join("")}` : ""}`;
  };
  function failure(err) {
    report.innerHTML = `<p role="alert" class="mc-warn">${esc(err.message || "导入未完成，请刷新后重试")}</p>`;
  }
  report.renderJob = () => {
    const job = migrationJob;
    const active = migrationRunning();
    living.toggle(active);
    file.disabled = active;
    preview.disabled = active || !canPreview();
    preview.innerHTML = icon(active ? "loader-circle" : "scan-search") + (active ? "正在导入…" : actionName());
    if (!job) return;
    if (active) {
      revision++;
      report.innerHTML = `<div class="mc-progress">
        <header><small>记忆迁移 · ${esc(job.label)}</small><span id="mcElapsed" aria-live="off"></span></header>
        <h2>${icon("loader-circle",20)}正在导入记忆…</h2>
        <progress id="mcProgress" aria-label="当前阶段处理进度"></progress>
        <div class="mc-step"><span id="mcStep"></span><b id="mcCount" aria-live="off"></b></div>
        <p>可以切换页面查看其他内容，返回这里继续看进度。请勿重复导入或重载插件。</p></div>`;
      migrationTick();
    } else if (job.phase === "done") {
      show(job.result, job.label, true);
      report.scrollIntoView({block:"start", behavior:"instant"});
      const openRecords = async archived => {
        persona = job.persona;
        await navigate(archived ? "archives" : "library", "", "", "", job.result.origin || "memory_companion");
      };
      $("mcOpen").onclick = () => openRecords(job.result.archived === job.result.written);
      if ($("mcArchives")) $("mcArchives").onclick = () => openRecords(true);
    } else failure(job.result);
  };
  if (migrationJob) {
    if ([...person.options].some(o => o.value === migrationJob.persona)) person.value = migrationJob.persona;
    source.value = migrationJob.source || "local";
    reset(true);
    report.renderJob();
  } else if (livingCatalogue) {
    source.value = livingCatalogue.source;
    reset(true);
  }
  preview.onclick = async () => {
    if (migrationRunning() || !canPreview()) return;
    migrationJob = null;
    const ticket = ++revision, valid = () => report.isConnected && revision === ticket;
    const payload = {source: source.value, persona: person.value, ref: Number(ref.value)};
    const label = person.selectedOptions[0].textContent;
    report.innerHTML = empty("正在核对来源与归属…", "loader-circle");
    preview.disabled = true;
    preview.innerHTML = icon("loader-circle") + "正在预览…";
    try {
      if (living.active()) {
        if (!living.catalogue()) {
          preview.innerHTML = icon("loader-circle") + "正在读取…";
          return await living.read(valid);
        }
        Object.assign(payload, living.config());
      }
      if (payload.source === "jsonl") {
        const picked = file.files[0];
        if (!picked || picked.size > 32 * 1024 * 1024) throw Error("请选择不超过 32 MB 的 JSONL 文件");
        payload.file = await picked.text();
      }
      if (!valid()) return;
      const plan = await migrationLimit(api("import", payload), 90000);
      if (!valid()) return;
      show(plan, label);
      report.scrollIntoView({block:"start", behavior:"instant"});
      if (!plan.accepted) return;
      $("mcApply").onclick = async () => {
        if (!await confirmAction(`向「${label}」导入 ${fmt(plan.accepted)} 条记忆？`,
          `${fmt(plan.accepted - plan.archived)} 条将生效，${fmt(plan.archived)} 条归档，跳过 ${fmt(plan.skipped)} 条。仅复制，不覆盖现有记忆。`, "确认写入") || !valid()) return;
        await submitMigration(payload, plan, label);
      };
    } catch (err) {
      if (valid()) failure(err);
    } finally {
      if (valid()) {
        preview.disabled = !canPreview();
        preview.innerHTML = icon("scan-search") + actionName();
      }
    }
  };
}
