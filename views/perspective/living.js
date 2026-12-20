"use strict";

// Only the source catalogue and its short-lived handle survive panel navigation.
// A file is never kept in localStorage, a migration job or a preview POST.
let livingCatalogue = null;
const isLivingSource = source => source === "living_file" || source === "living_local";
const livingFields = `
  <div id="lmSource" hidden>
    <label id="lmFileRow">备份或导出文件
      <input type="file" id="lmFile" accept=".tar.gz,.tgz,.db,.json,.csv">
      <small>tar.gz / tgz / db ≤ 512 MiB · JSON / CSV ≤ 32 MiB</small>
    </label>
    <div class="lm-chosen" id="lmChosen" hidden>
      <span id="lmName"></span><button id="lmDiscard" type="button">重新选择</button>
    </div>
    <label id="lmGroupRow" hidden>来源人格 · 平台<select id="lmGroup"></select></label>
  </div>`;
const livingTargets = `
  <div id="lmMapping" hidden>
    <label>接收记忆的机器人<select id="lmAccount"></select></label>
    <div id="lmManual" hidden>
      <label>目标平台实例 ID<input id="lmPlatform" autocomplete="off" maxlength="120"></label>
      <label>机器人自身账号<input id="lmBot" autocomplete="off" maxlength="120" placeholder="不是聊天对象的账号"></label>
    </div>
    <label class="lm-check" id="lmRemapRow" hidden>
      <input id="lmRemap" type="checkbox"><span id="lmRemapText"></span>
    </label>
  </div>`;
const livingOptions = `
  <div id="lmOptions" hidden>
    <label class="lm-check" id="lmProactiveRow"><input id="lmProactive" type="checkbox" checked><span></span></label>
    <label class="lm-check" id="lmAtomsRow"><input id="lmAtoms" type="checkbox"><span></span></label>
    <label class="lm-check" id="lmBlocksRow"><input id="lmBlocks" type="checkbox"><span></span></label>
    <small id="lmCoreHint" hidden>核心块可能跨人格共用。仅匹配原私聊，先归档，核对恢复后才参与召回。</small>
  </div>`;

function mountLiving(source, person, ref, report, reset) {
  const file = $("lmFile"), group = $("lmGroup"), account = $("lmAccount");
  const platform = $("lmPlatform"), bot = $("lmBot"), remap = $("lmRemap");
  const atoms = $("lmAtoms"), blocks = $("lmBlocks"), discard = $("lmDiscard");
  const proactive = $("lmProactive");
  const active = () => isLivingSource(source.value);
  const catalogue = () => active() && livingCatalogue?.source === source.value ? livingCatalogue : null;
  const chosen = () => catalogue()?.groups.find(g => g.key === group.value);
  const chosenAccount = () => catalogue()?.accounts.find(a => a.key === account.value);
  const release = key => key && api("living-source", {action:"discard", upload:key}).catch(() => {});
  let reading = false;
  const fields = [file, group, account, platform, bot, remap, proactive, atoms, blocks, discard];
  function toggle(lock) {
    for (const f of [source, person, ref, ...fields]) f.disabled = lock;
  }
  function populate(info) {
    group.innerHTML = info.groups.map(g => option(g.key,
      (g.persona || "未标人格") + " · " + g.platform + " · " + fmt(g.total) + " 条", g.key === info.selected)).join("");
    account.innerHTML = option("", "请选择目标机器人") +
      info.accounts.map(a => option(a.key, a.platform + " · 机器人 …" + a.tail)).join("") +
      option("manual", "手动指定平台和机器人账号");
  }
  function defaults(g) {
    const info = catalogue();
    info.selected = g.key;
    const same = info.accounts.filter(a => a.platform === g.platform);
    account.value = same.length === 1 ? same[0].key : !info.accounts.length ? "manual" : "";
    platform.value = g.platform;
    bot.value = "";
    if (g.persona && [...person.options].some(o => o.value === g.persona)) person.value = g.persona;
    ref.value = "";
    atoms.checked = blocks.checked = remap.checked = false;
    proactive.checked = true;
    $("lmProactiveRow").hidden = !g.proactive;
    $("lmProactiveRow").querySelector("span").textContent = "包含主动互动记录（" + fmt(g.proactive) + " 条）";
    $("lmAtomsRow").hidden = !g.atoms;
    $("lmBlocksRow").hidden = !g.blocks;
    $("lmAtomsRow").querySelector("span").textContent = "同时导入细分事实（" + fmt(g.atoms) + " 条待核对）";
    $("lmBlocksRow").querySelector("span").textContent = "保留用户核心块（" + fmt(g.blocks) + " 条，仅归档）";
    $("lmCoreHint").hidden = !g.blocks;
  }
  function sync() {
    $("lmSource").hidden = !active();
    const info = catalogue();
    const loaded = !!info;
    $("lmFileRow").hidden = source.value !== "living_file" || loaded;
    $("lmGroupRow").hidden = $("lmChosen").hidden = $("lmMapping").hidden = !loaded;
    $("lmOptions").hidden = true;
    if (!loaded) return;
    if (!chosen()) {
      populate(info);
      defaults(chosen());
      report.updateScopes("");
    }
    const g = chosen(), dest = chosenAccount();
    $("lmName").textContent = info.name;
    $("lmOptions").hidden = !(g.proactive || g.atoms || g.blocks);
    $("lmManual").hidden = account.value !== "manual";
    const destPlatform = dest?.platform || (account.value === "manual" ? platform.value.trim() : "");
    const moved = !!destPlatform && !!person.value && (g.persona !== person.value || g.platform !== destPlatform);
    $("lmRemapRow").hidden = !moved;
    $("lmRemapText").textContent = "我确认将「" + (g.persona || "未标人格") + " / " + g.platform +
      "」迁到「" + person.value + " / " + destPlatform + "」，两边用户与群号对应同一身份。";
  }
  function allowed() {
    if (reading || !state.living_import) return false;
    if (!catalogue()) return source.value === "living_local" || !!file.files.length;
    return !!(chosen() && person.value && account.value &&
      (account.value !== "manual" || (platform.value.trim() && bot.value.trim())) &&
      ($("lmRemapRow").hidden || remap.checked));
  }
  function config() {
    const info = catalogue();
    const extra = {group:group.value, account:account.value, remap:remap.checked,
      proactive:proactive.checked, atoms:atoms.checked, blocks:blocks.checked};
    if (info.upload) extra.upload = info.upload;
    if (account.value === "manual") Object.assign(extra, {platform:platform.value.trim(), bot:bot.value.trim()});
    return extra;
  }
  function hint() {
    if (!catalogue()) return source.value === "living_file"
      ? "原备份不必解压。文件分块传给当前 AstrBot，读取结束即清理临时文件。单独的 .db 请使用已完成写入的独立快照。"
      : "只读同一 AstrBot 实例的 livingmemory.db，不需要启动旧插件。";
    return "用户和群号保持不变，群摘要仅供原群使用。一个来源导完，可切换其他来源继续。";
  }
  function overview() {
    const info = catalogue(), g = chosen();
    if (!state.living_import) {
      report.innerHTML = '<p class="mc-warn" role="alert">当前仍在运行旧版爱：天空覆层的观测者。请在 AstrBot 插件管理中重载「爱：天空覆层的观测者」，再刷新此页。</p>';
      return;
    }
    if (!info || !g) {
      report.innerHTML = `<div class="migration-empty">${icon("layers",30)}<h2>先读取来源，再选择归属</h2><p>读取只分析原人格、平台和会话数量。<br>预览并确认后才会写入。</p></div>`;
      return;
    }
    report.innerHTML = `<header><div><small>LivingMemory · 共 ${fmt(info.documents)} 条长期记忆</small>
      <h2>选择要迁移的来源</h2></div></header>
      <div class="lm-groups">${info.groups.map(x => `<button type="button" data-group="${esc(x.key)}" aria-pressed="${x === g}">
        <span><b>${esc(x.persona || "未标人格")}</b><small>${esc(x.platform)} · ${fmt(x.windows)} 个会话</small></span><strong>${fmt(x.total)} 条</strong></button>`).join("")}</div>
      <p>本次只处理选中的一组。核对目标人格和机器人后，点击「预览导入」。</p>
      ${info.unbound ? `<p class="mc-warn">${fmt(info.unbound)} 条缺少唯一可信的来源窗口，不参与迁移。</p>` : ""}
      ${info.upload ? "<p>文件已读取，15 分钟无操作后清除。可在有效期内分组导入，无需重新上传。</p>" : ""}`;
    for (const b of report.querySelectorAll("[data-group]")) b.onclick = () => {
      if (group.value !== b.dataset.group) {
        group.value = b.dataset.group;
        defaults(chosen());
        reset(true);
      }
    };
  }
  async function read(valid) {
    const readAPI = data => migrationLimit(api("living-source", data), 120000);
    let upload, name = "本机 LivingMemory", cancelled = false, failure;
    reading = true;
    toggle(true);
    report.innerHTML = `<div class="mc-progress"><h2>${icon("loader-circle",20)}<span id="lmStep">正在读取来源…</span></h2>
      <progress id="lmBar" aria-label="读取文件进度"></progress><div class="mc-step"><span id="lmCount"></span>
      <button type="button" id="lmCancel">取消读取</button></div><p>仅预览，不会写入。读取期间请留在此页。</p></div>`;
    const bar = $("lmBar"), phase = $("lmStep"), count = $("lmCount"), cancel = $("lmCancel");
    report.scrollIntoView({block:"nearest",behavior:"instant"});
    cancel.onclick = () => {
      cancelled = true;
      cancel.disabled = true;
      phase.textContent = "正在取消…";
    };
    try {
      let info;
      if (source.value === "living_file") {
        const f = file.files[0], kind = /\.(tar\.gz|tgz)$/i.test(f?.name) ? "tar" : f?.name.split(".").pop().toLowerCase();
        if (!f || !["tar","db","json","csv"].includes(kind)) throw Error("请选择 LivingMemory 备份、数据库或原生导出文件");
        const limit = ["json","csv"].includes(kind) ? 32 : 512;
        if (!f.size || f.size > limit * 1048576) throw Error("文件为空或超过 " + limit + " MiB");
        name = f.name;
        const begin = await readAPI({action:"begin", kind, size:f.size});
        upload = begin.upload;
        phase.textContent = "正在分块读取备份";
        bar.max = f.size;
        bar.value = 0;
        for (let offset = 0; offset < f.size;) {
          if (cancelled || !valid()) return;
          const blob = f.slice(offset, offset + begin.chunk);
          const part = await new Promise((resolve,reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result.split(",")[1]);
            reader.onerror = () => reject(Error("读取文件失败，请重新选择"));
            reader.readAsDataURL(blob);
          });
          if (cancelled || !valid()) return;
          const result = await readAPI({action:"chunk", upload, offset, part});
          if (result.received !== offset + blob.size) throw Error("读取位置不一致，请重新选择文件");
          bar.value = offset = result.received;
          count.textContent = (offset / 1048576).toFixed(1) + " / " + (f.size / 1048576).toFixed(1) +
            " MiB · " + Math.floor(100 * offset / f.size) + "%";
        }
        if (cancelled || !valid()) return;
        phase.textContent = "正在核对数据库和会话归属…";
        bar.removeAttribute("value");
        info = await readAPI({action:"finish", upload});
      } else info = await readAPI({action:"local"});
      if (cancelled || !valid()) return;
      if (livingCatalogue?.upload) release(livingCatalogue.upload);
      livingCatalogue = {...info, source:source.value, name, upload};
      upload = null;
      file.value = "";
      populate(info);
      defaults(chosen());
    } catch (err) {
      failure = err;
    } finally {
      if (upload) release(upload);
      reading = false;
      if (valid()) {
        toggle(false);
        reset(true);
        if (failure && !cancelled) report.innerHTML = `<p class="mc-warn" role="alert">${esc(failure.message || "读取失败，请重试")}</p>`;
      }
    }
  }

  group.onchange = () => { defaults(chosen()); reset(true); };
  for (const el of [account, person, platform, bot]) el.addEventListener(
    el.tagName === "INPUT" ? "input" : "change", () => {
      if (!active()) return;
      remap.checked = false;
      if (el !== person) reset(true);
    });
  for (const el of [file, remap, proactive, atoms, blocks]) el.onchange = () => reset();
  discard.onclick = () => {
    release(livingCatalogue?.upload);
    livingCatalogue = null;
    file.value = "";
    group.replaceChildren();
    reset(true);
  };
  return {active, catalogue, chosen, allowed, config, sync, read, overview, hint, toggle};
}
