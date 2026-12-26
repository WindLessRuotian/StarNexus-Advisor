import { $, h, icon, iconButton, toast, act, menu, closeMenu, ask, md, inline, grip } from "/ui.js";
import { filesPanel } from "/files.js";
import { sky, IDS } from "/sky.js";

const TOKEN = document.querySelector("meta[name=token]").content;
const NAMES = { claude: "Claude", gpt: "GPT", gemini: "Gemini", deepseek: "DeepSeek" };
const EFFORT = { low: "低", medium: "中", high: "高", xhigh: "很高", max: "最高" };
// 做法由系统判断，这里只用来在对话里标出这一轮走了哪条路。
const MODES = { council: "三方会审", build: "协作开发" };
const VERDICT = {
  pass: ["good", "其他厂商的模型审查过，没有未解决的严重问题。"],
  same_vendor: ["warn", "没有严重问题，但审查者和主笔来自同一家，独立性有限。"],
  unreviewed: ["warn", "没有人审查过这次改动，请自己仔细看。"],
  open_issues: ["bad", "已经返工并做完最后审查，下面这些意见还没解决，由你来定："],
  unfinished: ["warn", "这一轮中途停下了，改动没有审查完。"],
};
const OUTCOME = { applied: "已应用到项目，还没有提交 git", branched: "已存为分支", discarded: "已丢弃" };
const SEV = { blocker: "必须改", major: "重要", minor: "次要" };
const TOOLS = {
  git: ["Git", "用来隔离和撤销改动。安装时 Windows 会问你要不要允许，点“是”。"],
  claude: ["Claude", "用你的 Claude 订阅账号登录。"],
  gpt: ["GPT", "用你的 ChatGPT 账号登录。"],
  gemini: ["Gemini", "用你的 Google 账号登录。"],
};

let S = null, run = null, seen = 0;           // 服务端状态、当前对话、已显示的版本
let route = { page: "new" };
let panel = localStorage.panel || "";          // "" | toc | diff | web
let diffTurn = "", diffKey = "";
const drafts = new Map();                      // 每个对话各自保留没发出去的内容
const opened = new Map();                      // 用户手动展开或收起过的步骤
const store = (k, v) => (v === undefined ? JSON.parse(localStorage[k] || "null") : (localStorage[k] = JSON.stringify(v)));

async function api(path, body, raw) {
  const res = await fetch("/api/" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-TriBody-Token": TOKEN, ...(raw ? { "X-File-Name": encodeURIComponent(raw) } : { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : raw ? body : JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw Object.assign(new Error(data.error || "出错了"), { status: res.status });
  return data;
}
// 图片接口要带令牌，不能直接写进 src；取回来后按路径缓存。
const pictures = new Map();
function picture(path, alt) {
  const img = h("img", { alt, title: alt });
  if (!pictures.has(path)) pictures.set(path, fetch("/api/image?path=" + encodeURIComponent(path), { headers: { "X-TriBody-Token": TOKEN } }).then((r) => (r.ok ? r.blob() : Promise.reject())).then((b) => URL.createObjectURL(b)));
  pictures.get(path).then((u) => (img.src = u), () => { pictures.delete(path); img.replaceWith(h("span", { className: "soft small" }, "图片已不在")); });
  return img;
}
function zoom(path, alt) {
  const box = h("dialog", { className: "zoom", onclose: () => box.remove(), onclick: () => box.close() }, picture(path, alt), h("p", {}, alt));
  document.body.append(box);
  box.showModal();
}
const thumb = (path, alt) => h("button", { className: "thumb", "aria-label": `放大：${alt}`, onclick: () => zoom(path, alt) }, picture(path, alt), h("span", {}, alt));

// 侧栏宽度：左右各记一份。右栏的几个标签共用同一个宽度，切换时不会忽宽忽窄。
const FREE = 380; // 中间对话至少留这么宽
const room = () => innerWidth - FREE;
const clamp = (v, low, high) => Math.round(Math.max(low, Math.min(high, v)));
function sizes() {
  const saved = store("widths") || {}, shown = !$("panel").hidden, folded = document.body.classList.contains("folded");
  const left = clamp(saved.side || 272, 190, Math.max(190, Math.min(480, room() - (shown ? 240 : 0))));
  $("side").style.width = `${left}px`;
  const def = innerWidth * 0.42;
  const float = innerWidth <= 1080; // 窄窗口里右栏是浮层，可以盖住对话
  $("panel").style.width = `${clamp(saved.wide || def, 240, Math.max(240, float ? innerWidth * 0.92 : room() - (folded ? 0 : left)))}px`;
  $("grip-side").hidden = folded;
  $("grip-panel").hidden = !shown;
  $("grip-panel").style.right = float ? `${$("panel").offsetWidth - 4}px` : "";
}
const resize = (key, v) => { store("widths", { ...store("widths"), [key]: v }); sizes(); };
grip($("grip-side"), { label: "拖动调整左侧栏宽度", sign: 1, get: () => $("side").offsetWidth, set: (v) => resize("side", v), reset: () => resize("side", 0) });
grip($("grip-panel"), { label: "拖动调整右侧栏宽度", sign: -1, get: () => $("panel").offsetWidth, set: (v) => resize("wide", v), reset: () => resize("wide", 0) });
addEventListener("resize", () => sizes());
const clock = (t) => new Date(t * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
const day = (t) => new Date(t * 1000).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
const span = (s) => (s < 60 ? `${Math.max(1, Math.round(s))} 秒` : `${Math.floor(s / 60)} 分 ${Math.round(s % 60)} 秒`);
const count = (n) => (n >= 1e4 ? `${(n / 1e4).toFixed(1)} 万` : String(n));
const base = (p) => p.split(/[\\/]/).filter(Boolean).pop() || p;
const live = (r) => ["running", "waiting_plan", "waiting_quota"].includes(r?.status);
const isDark = () => (localStorage.theme || "auto") === "dark" || ((localStorage.theme || "auto") === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);

const canvas = h("canvas", { "aria-hidden": "true" });
let booted = false, paintHome;
function theme(next) {
  if (next) localStorage.theme = next;
  document.documentElement.dataset.theme = isDark() ? "dark" : "light";
  window.shell?.theme({ light: "light", dark: "dark" }[localStorage.theme] || "system");
  if (booted) { files.recolor(); if (route.page === "new") drawHome(); }
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => theme());
const go = (hash) => { if (location.hash === hash) render(); else location.hash = hash; };
const open = (id) => go("#/c/" + id);

// —— 侧栏 ——
function topbar() {
  $("topbar").replaceChildren(
    iconButton("menu", "菜单", (e) => menu(e.currentTarget, [
      { label: "新建对话", hint: "Ctrl + J", icon: "plus", run: () => go("#/new") }, { label: "搜索", hint: "Ctrl + K", icon: "search", run: find }, null,
      "外观", ...[["auto", "跟随系统"], ["light", "浅色"], ["dark", "深色"]].map(([id, label]) => ({ label, checked: (localStorage.theme || "auto") === id, run: () => theme(id) })), null,
      { label: "面板", run: () => go("#/usage") }, { label: "模型与技能", run: () => go("#/models") }, { label: "设置", run: () => go("#/settings") }])),
    iconButton("sidebar", "收起侧栏", () => fold(true)), iconButton("back", "后退", () => history.back()), iconButton("forward", "前进", () => history.forward()));
}
function fold(on) { document.body.classList.toggle("folded", on); localStorage.folded = on ? "1" : ""; render(); }
function nav() {
  const item = (ic, label, run, page) => h("button", { onclick: run, "aria-current": route.page === page ? "page" : null, className: "item" }, icon(ic), label);
  $("nav").replaceChildren(item("plus", "新建", () => go("#/new"), "new"), item("search", "搜索", find), item("library", "资料库", () => go("#/library"), "library"), item("gauge", "面板", (e) => { const r = e.currentTarget.getBoundingClientRect(); reveal = [r.left + 21, r.top + r.height / 2]; go("#/usage"); }, "usage"));
}
function manage(anchor, r) {
  menu(anchor, [
    { label: r.pinned ? "取消置顶" : "置顶", run: () => api(`runs/${r.id}/update`, { pinned: !r.pinned }) },
    { label: "重命名", run: async () => { const v = await ask({ title: "重命名对话", fields: [{ label: "名字", value: r.title }], ok: "保存" }); if (v) await api(`runs/${r.id}/update`, { title: v[0] }); } },
    { label: "派生新对话", hint: "带上全部内容，另走一条路", disabled: live(r), run: async () => open((await api(`runs/${r.id}/fork`, {})).id) },
    { label: "导出为 Markdown", run: () => save(r) }, null,
    { label: "删除", danger: true, disabled: live(r), run: async () => {
      if (!(await ask({ title: "删除这个对话？", text: `“${r.title}”会被永久删除，不能恢复。`, ok: "删除", danger: true }))) return;
      await api(`runs/${r.id}/delete`, {});
      if (route.id === r.id) go("#/new");
    } }]);
}
async function save(r) {
  const { text } = await api(`runs/${r.id}/export`);
  const url = URL.createObjectURL(new Blob([text], { type: "text/markdown" }));
  h("a", { href: url, download: r.title.replace(/[\\/:*?"<>|]/g, "_") + ".md" }).click();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
function list() {
  const shut = new Set(store("shut") || []), ids = new Set(S.runs.map((r) => r.id));
  const kids = (id) => S.runs.filter((r) => r.parent === id);
  const row = (r, child) => [h("div", { className: `item${child ? " child" : ""}`, "aria-current": route.id === r.id ? "page" : null, title: r.title },
    h("button", { className: "open", "aria-label": r.title, onclick: () => open(r.id) }),
    r.status === "running" ? h("i", { className: "mark busy", title: "进行中" }) : ["ready", "waiting_plan", "waiting_quota"].includes(r.status) && h("i", { className: "mark", title: "等你处理" }),
    h("span", { className: "name" }, r.title), iconButton("more", `管理 ${r.title}`, (e) => manage(e.currentTarget, r))), !child && !r.pinned && kids(r.id).filter((k) => !k.pinned).map((k) => row(k, true))];
  const group = (key, title, tip, rows) => rows.length ? h("section", { className: "group" },
    h("button", { title: tip, "aria-expanded": String(!shut.has(key)), onclick: () => { shut.has(key) ? shut.delete(key) : shut.add(key); store("shut", [...shut]); list(); } }, h("span", {}, title), icon(shut.has(key) ? "right" : "down", 13)),
    !shut.has(key) && rows.map((r) => row(r))) : null;
  // 派生的对话跟在原对话下面；隔了多层或原对话已删、已置顶时单独列出。
  const parent = (r) => S.runs.find((p) => p.id === r.parent);
  const top = S.runs.filter((r) => !r.pinned && (!ids.has(r.parent) || parent(r).pinned || ids.has(parent(r).parent)));
  const folders = [...new Set(top.map((r) => r.workspace))].filter(Boolean);
  const at = $("list").scrollTop;
  $("list").replaceChildren(...[group("pinned", "已置顶", "", S.runs.filter((r) => r.pinned)), ...folders.map((f) => group(f, base(f), f, top.filter((r) => r.workspace === f))),
    group("none", "无文件夹", "", top.filter((r) => !r.workspace)), !S.runs.length && h("p", { className: "soft small", style: "padding:14px 10px" }, "还没有对话。")].filter(Boolean));
  $("list").scrollTop = at;
}
const left = (b) => (b.quota.length ? Math.round(Math.min(...b.quota.map((q) => q.left_pct))) : null);
function stateText(b) {
  if (b.busy) return "工作中";
  if (b.state === "cooling") return `冷却到 ${clock(b.cool_until)}`;
  if (b.state !== "ready") return b.reason;
  return left(b) !== null ? `剩 ${left(b)}%${b.level === 2 ? "，快到底" : b.level ? "，省着用" : ""}` : b.verified ? "可用" : "待确认";
}
function account() {
  const away = S.bodies.filter((b) => b.state !== "ready"), pct = S.bodies.map(left).filter((x) => x !== null), low = pct.length ? Math.min(...pct) : 100;
  $("account").replaceChildren(h("span", { className: "dots" }, stars().map((b) => h("i", { className: `dot ${b.id} ${b.state === "ready" ? "" : "off"}` }))),
    h("span", { className: "grow" }, away.length === 3 ? "三家都没就绪" : away.length ? `缺 ${away.map((b) => b.label).join("、")}` : `${stars().length} 家齐全`), icon("down", 14),
    pct.length > 0 && h("i", { className: "ring", style: `--p:${low}%`, title: `最紧的一家还剩 ${low}%` }));
  $("account").onclick = (e) => menu(e.currentTarget, [...S.bodies.map((b) => h("div", { className: b.id, style: "padding:5px 10px" },
    h("div", { className: "row" }, h("i", { className: `dot ${b.state === "ready" ? "" : "off"}` }), h("span", { className: "grow" }, b.label), h("span", { className: "soft small" }, stateText(b))),
    b.quota.map((q) => h("small", {}, `${quotaName(q.window)} 剩 ${Math.round(q.left_pct)}%${q.resets_at ? `，${day(q.resets_at)} 重置` : ""}`)))), null,
    S.deepseek.balance.length > 0 && h("div", { className: "row", style: "padding:5px 10px" }, h("i", { className: "dot", style: "--c:var(--deepseek)" }), h("span", { className: "grow" }, "DeepSeek"), h("span", { className: "soft small" }, `余额 ${money(S.deepseek)}`)), S.deepseek.balance.length > 0 && null,
    { label: "面板", run: () => go("#/usage") }, { label: "模型与技能", run: () => go("#/models") }, { label: "设置", run: () => go("#/settings") }], { up: true, wide: true });
}
const QUOTA = { "5h": "5 小时", weekly: "每周", "7 天": "每周" };
const quotaName = (w) => { const [span, only] = w.split(" · "); return (QUOTA[span] || span) + (only ? `（仅 ${only}）` : ""); };
const money = (d) => (d.balance.some((b) => +b.total) ? d.balance.filter((b) => +b.total) : d.balance.slice(0, 1)).map((b) => `${{ CNY: "¥", USD: "$" }[b.currency] || b.currency + " "}${b.total}`).join("、");
function updateButton() {
  const u = S.update, box = $("update"), busy = u.percent !== null;
  box.hidden = !u.latest;
  if (!u.latest) return;
  box.disabled = busy;
  box.title = u.error;
  box.replaceChildren(h("i", { className: "dot" }), h("span", { className: "grow" }, busy ? `正在下载 ${u.latest}，${u.percent}%` : u.ready ? `重启并更新到 ${u.latest}` : u.error ? "下载失败，点这里重试" : `有新版 ${u.latest}，点这里下载`));
  box.onclick = act(async () => {
    if (!u.ready) { S = await api("update/download", {}); return updateButton(); }
    if (!(await ask({ title: `更新到 ${u.latest}？`, text: "星枢会关闭，在后台装好新版，再自动打开，大约半分钟。对话、设置和资料库都会保留。", ok: "重启并更新" }))) return;
    await api("update/install", {});
    window.close();
  });
}
function side() {
  topbar(); nav(); list(); account(); updateButton();
  $("demo").hidden = !S.demo;
  const waiting = S.runs.filter((r) => ["waiting_plan", "waiting_quota", "ready"].includes(r.status)).length;
  document.title = `${waiting ? `(${waiting}) ` : ""}星枢${S.edition ? " · " + S.edition : ""}`;
}
function find() {
  closeMenu();
  const hits = h("div", { className: "hits" }), box = h("dialog", { className: "dialog find", onclose: () => box.remove() });
  let turn = 0;
  const show = async () => {
    const mine = ++turn, q = input.value.trim();
    const rows = q ? await api("search?q=" + encodeURIComponent(q)) : S.runs.slice(0, 8).map((r) => ({ ...r, snippet: r.workspace ? base(r.workspace) : "" }));
    if (mine !== turn) return;
    hits.replaceChildren(...(rows.length ? rows.map((r) => h("button", { onclick: () => { box.close(); open(r.id); } }, r.title, h("small", {}, r.snippet))) : [h("p", { className: "soft", style: "padding:12px" }, "没有找到。")]));
  };
  const input = h("input", { placeholder: "搜索所有对话", "aria-label": "搜索所有对话", oninput: act(show), onkeydown: (e) => {
    if (e.key === "Enter") hits.querySelector("button")?.click();
    if (e.key === "ArrowDown") { e.preventDefault(); hits.querySelector("button")?.focus(); } } });
  box.append(input, hits);
  document.body.append(box);
  box.addEventListener("pointerdown", (e) => { if (e.target === box) box.close(); });
  box.showModal();
  show();
}

// —— 发送设置 ——
// 平时自动选人；用户在输入框旁点名后才固定用那一家。
const chosen = () => store("chosen");
const bySlug = (body) => body === "gemini" || S.config.bodies[body]?.via === "agy"; // 走 agy 的，思考强度写在模型名里
function current(body) {
  const p = (store("picks") || {})[body];
  if (p) return p;
  const cfg = S.config.bodies[body];
  if (!bySlug(body)) return { model: cfg.model, effort: cfg.effort };
  const m = cfg.model.match(/^(.*)-(low|medium|high|xhigh|max)$/);
  return m ? { model: m[1], effort: m[2] } : { model: cfg.model, effort: "" };
}
const modelName = (body, id) => (S.models[body] || []).find((m) => m.id === id)?.label || id || "默认模型";
function pickModel(anchor, redraw) {
  const who = chosen(), now = who && current(who), efforts = who ? (S.models[who] || []).find((m) => m.id === now.model)?.efforts || [] : [];
  const set = (body, pick) => { store("chosen", body); if (pick) store("picks", { ...store("picks"), [body]: pick }); redraw(); };
  menu(anchor, [{ label: "自动", hint: S.config.workflow.advisor ? "Gemini 日常回答和定方案，GPT 写代码，Claude 只当顾问" : "按特长选人：Claude 写作和代码，GPT 逻辑推理，Gemini 看图和长文档", checked: !who, run: () => set(null) },
    ...S.bodies.flatMap((b) => [`${b.label}${b.state === "ready" ? "" : `（${b.reason}）`}`, ...(S.models[b.id] || []).map((m) => ({
      label: m.label, checked: who === b.id && now.model === m.id, disabled: b.state === "off" || b.state === "missing",
      run: () => { const old = current(b.id).effort; set(b.id, { model: m.id, effort: m.efforts.includes(old) ? old : m.efforts.includes("medium") ? "medium" : m.efforts[0] || "" }); } }))]),
    efforts.length > 0 && null, efforts.length > 0 && "思考强度", ...efforts.map((e) => ({ label: EFFORT[e], checked: now.effort === e, run: () => set(who, { ...now, effort: e }) }))], { up: true, align: "right", wide: true });
}

// 从资料库里挑文件。返回选中的几份。
async function pickDocs() {
  const { docs } = await api("library"), picked = new Set();
  return new Promise((done) => {
    const rows = h("div", { className: "hits" }), ok = h("button", { className: "primary", disabled: true, onclick: () => box.close("ok") }, "添加");
    const show = () => {
      const q = input.value.trim().toLowerCase(), hit = docs.filter((x) => x.name.toLowerCase().includes(q));
      rows.replaceChildren(...(hit.length ? hit.map((x) => h("label", { className: "pick" }, h("input", { type: "checkbox", checked: picked.has(x.id), onchange: (e) => {
        e.target.checked ? picked.add(x.id) : picked.delete(x.id);
        ok.disabled = !picked.size; ok.textContent = picked.size ? `添加 ${picked.size} 份` : "添加"; } }), h("span", { className: "grow" }, x.name), h("small", {}, day(x.at))))
        : [h("p", { className: "soft", style: "padding:12px" }, docs.length ? "没有找到。" : "资料库还是空的，先到“资料库”里上传。")]));
    };
    const input = h("input", { placeholder: "在资料库里找", "aria-label": "在资料库里找", oninput: show });
    const box = h("dialog", { className: "dialog find", onclose: () => { box.remove(); done(box.returnValue === "ok" ? docs.filter((x) => picked.has(x.id)) : []); } },
      input, rows, h("div", { className: "row end", style: "padding:10px 14px" }, h("button", { onclick: () => box.close() }, "取消"), ok));
    document.body.append(box); box.showModal(); show();
  });
}

let freshFolder = ""; // 新对话选的文件夹，发出后清空：默认总是不选
// —— 输入框 ——
function composer(key) {
  const d = drafts.get(key) || { text: "", files: [] };
  drafts.set(key, d);
  const bound = () => (route.page === "chat" ? run?.workspace : freshFolder);
  const chips = h("div", { className: "files" }), opts = h("div", { className: "opts" }), btn = h("button", { className: "send" });
  const box = h("textarea", { rows: 1, value: d.text, "aria-label": "消息" });
  const size = () => { box.style.height = "auto"; box.style.height = Math.min(260, box.scrollHeight) + "px"; };

  const add = act(async (files) => {
    for (const f of files) {
      if (f.size > 100e6) { toast(`${f.name} 超过 100 MB，加不了`); continue; }
      const saved = await api("upload", f, f.name || "粘贴的图片.png");
      if (saved.note) toast(saved.note);
      d.files.push({ ...saved, thumb: saved.image ? URL.createObjectURL(f) : "" });
    }
    draw();
  });
  const picker = h("input", { type: "file", multiple: true, hidden: true, onchange: () => { add([...picker.files]); picker.value = ""; } });

  const send = act(async () => {
    const text = box.value.trim() || (d.files.length ? "看看这些文件" : "");
    if (!text) return;
    const known = S.config.projects[bound()] || {}, who = chosen(), pick = who ? current(who) : {};
    // 怎么做交给后台判断；计划、侦察这些开关用设置里的。
    const msg = { mode: "auto", text, files: d.files.map(({ path }) => ({ path })), options: { body: who || "", model: pick.model, effort: pick.effort, check: known.check || "", setup: known.setup || "" } };
    const made = route.page === "chat" ? await api(`runs/${run.id}/send`, msg) : await api("runs", { ...msg, workspace: freshFolder });
    freshFolder = "";
    d.text = box.value = ""; d.files = [];
    if (made.id) open(made.id); else { draw(); size(); }
  });
  const stop = act(() => api(`runs/${run.id}/cancel`, {}));

  function folder(anchor) {
    if (route.page === "chat" && run.workspace) return toast("这个对话已经绑定了项目。换项目请新建对话。");
    const use = async (path) => {
      if (route.page === "chat") await api(`runs/${run.id}/update`, { workspace: path }); else { freshFolder = path; if (path) panel = localStorage.panel = "files"; drawPanel(); }
      draw();
    };
    const recent = Object.entries(S.config.projects).sort((a, b) => (b[1].at || 0) - (a[1].at || 0)).slice(0, 8).map(([p]) => p);
    menu(anchor, [{ label: "不选文件夹", hint: "聊天、看文档都不用选；做新东西会自动新建", checked: !bound(), run: () => { freshFolder = ""; draw(); drawPanel(); } }, recent.length > 0 && null, recent.length > 0 && "最近的项目",
      ...recent.map((p) => ({ label: base(p), hint: p, checked: bound() === p, run: () => use(p) })), null,
      { label: "选择文件夹…", icon: "folder", run: async () => { const { path } = await api("pick-folder", { initial: bound() || "" }); if (path) await use(path); } }], { up: true, wide: true });
  }
  async function commands() {
    const path = bound();
    if (!path) return toast("先选项目文件夹");
    const known = S.config.projects[path] || {};
    const v = await ask({ title: `${base(path)} 的检查命令`, text: "协作开发每次改完都会自动运行，没通过就返工。只会运行你在这里填的命令。", ok: "保存",
      fields: [{ label: "检查命令", value: known.check, hint: "例如 npm test" }, { label: "准备命令，首次检查前运行一次", value: known.setup, hint: "例如 npm ci" }] });
    if (v) { S = await api("config", { projects: { [path]: { ...known, check: v[0].trim(), setup: v[1].trim() } } }); draw(); }
  }
  const skills = (anchor) => menu(anchor, [...S.skills.map((s) => ({ label: "/" + s.name, hint: s.text.slice(0, 46), run: () => { box.value = `/${s.name} ${box.value.replace(/^\/\S*\s*/, "")}`; d.text = box.value; size(); box.focus(); } })),
    null, { label: "管理技能", run: () => go("#/models") }], { up: true, wide: true });

  function draw() {
    const who = chosen(), pick = who && current(who), path = bound(), busy = route.page === "chat" && live(run);
    chips.hidden = !d.files.length;
    chips.replaceChildren(...d.files.map((f) => h("span", { className: "chip" }, f.thumb ? h("img", { src: f.thumb, alt: "" }) : icon("file", 14), h("span", {}, f.name), iconButton("close", `移除 ${f.name}`, () => { d.files = d.files.filter((x) => x !== f); draw(); }))));
    opts.replaceChildren(
      h("button", { title: path || "可以不选", onclick: (e) => folder(e.currentTarget) }, icon("folder", 15), h("span", {}, path ? base(path) : "不选文件夹")),
      h("button", { className: `right ${who || ""}`, title: "选谁来做，默认自动", onclick: (e) => pickModel(e.currentTarget, draw) }, who ? h("i", { className: "dot" }) : icon("spark", 14), h("span", {}, who ? modelName(who, pick.model) : "自动选模型"), who && pick.effort && h("b", {}, EFFORT[pick.effort] || pick.effort)));
    const empty = !box.value.trim() && !d.files.length, halt = busy && empty;
    btn.className = `send${halt ? " halt" : ""}`;
    btn.title = halt ? "停止" : busy ? (run.status === "waiting_plan" ? "按这条意见重做计划" : "排队，这一轮结束后发送") : "发送";
    btn.setAttribute("aria-label", btn.title);
    btn.replaceChildren(icon(halt ? "stop" : "up"));
    btn.disabled = !halt && empty;
    btn.onclick = halt ? stop : send;
    box.placeholder = route.page !== "chat" ? "想做什么？输入 / 可以用技能" : run?.status === "waiting_plan" ? "想改计划就写在这里" : busy ? "继续写，这一轮结束后会自动发送" : "回复";
  }
  box.addEventListener("input", () => { d.text = box.value; size(); draw(); if (box.value === "/") skills(box); });
  box.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (box.value.trim() || d.files.length) send(); } });
  box.addEventListener("paste", (e) => { const files = [...e.clipboardData.files]; if (files.length) { e.preventDefault(); add(files); } });

  const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
  let ear = null;
  // 桌面程序里没有浏览器的在线识别，改用 Windows 自带的语音输入。
  const mic = window.shell ? iconButton("mic", "语音输入（Windows 自带，等同 Win+H）", act(async () => { box.focus(); await api("dictate", {}); })) : Speech && iconButton("mic", "语音输入（由浏览器的在线语音服务识别）", () => {
    if (ear) return ear.stop();
    const before = box.value;
    ear = Object.assign(new Speech(), { lang: "zh-CN", interimResults: true, continuous: true });
    ear.onresult = (e) => { d.text = box.value = before + [...e.results].map((r) => r[0].transcript).join(""); size(); draw(); };
    ear.onerror = (e) => { if (e.error !== "aborted" && e.error !== "no-speech") toast(e.error === "not-allowed" ? "没有麦克风权限，请在窗口里允许使用麦克风" : `语音识别用不了：${e.error}`); };
    ear.onend = () => { ear = null; mic.classList.remove("on"); };
    ear.start();
    mic.classList.add("on");
  });
  const el = h("div", { className: "composer" }, chips, h("div", { className: "write" },
    iconButton("plus", "添加", (e) => { const a = e.currentTarget; menu(a, [{ label: "本地文件或图片", hint: "也可以直接粘贴或拖进来", icon: "file", run: () => picker.click() }, { label: "从资料库选", hint: "用之前上传过的文档", icon: "library", run: async () => { for (const x of await pickDocs()) if (!d.files.some((f) => f.path === x.path)) d.files.push({ ...x, thumb: "" }); draw(); box.focus(); } }, { label: "技能", hint: "常用的提示词", icon: "plug", run: () => skills(a) }, bound() && { label: "检查命令", hint: "改完代码自动运行", icon: "code", run: commands }], { up: true, wide: true }); }),
    box, picker, mic, btn), opts);
  el.addEventListener("dragover", (e) => { e.preventDefault(); el.classList.add("drop"); });
  el.addEventListener("dragleave", () => el.classList.remove("drop"));
  el.addEventListener("drop", (e) => { e.preventDefault(); el.classList.remove("drop"); add([...e.dataTransfer.files]); });
  draw();
  requestAnimationFrame(size);
  return { el, draw, focus: () => box.focus() };
}
let dock = null;

// —— 对话内容 ——
function planView(p) {
  const part = (title, items) => items?.length ? [h("h3", {}, title), h("ul", {}, items.map((x) => h("li", {}, inline(x))))] : [];
  return h("div", { className: "md" }, h("p", {}, inline(p.summary || "")), h("ol", {}, (p.steps || []).map((s) => h("li", {}, h("b", {}, s.title), "　", inline(s.detail)))),
    part("两版方案的分歧", p.differences), part("怎样算完成", p.acceptance), part("风险", p.risks), part("想问你", p.questions), p.files?.length ? h("p", { className: "small soft" }, "涉及文件：" + p.files.join("、")) : null);
}
const tail = (s) => {
  const last = s.log.at(-1);
  if (["plan", "draft", "review"].includes(s.role) && last?.[0] === "text" && /^\s*[{`]/.test(last[1])) return "正在整理结果……"; // 结构化输出，不给人看原文
  return last ? last[1].split("\n").filter((x) => x.trim()).pop()?.slice(0, 90) : "";
};
function brief(s) {
  if (s.status === "running") return tail(s) || "正在想……";
  if (s.status === "skipped") return "缺席";
  if (s.status === "cancelled") return "已停止";
  if (s.role === "check") return s.data?.why || "";
  if (s.role === "shot") return s.data?.shots?.length ? `${s.data.shots.length} 张，交给审查者看` : s.text;
  if (s.role === "review") { const n = s.data?.findings?.length; return s.status === "failed" ? "没完成" : n ? `提了 ${n} 条意见` : "没有发现问题"; }
  return s.status === "failed" ? "没完成" : "";
}
const tools = (s) => s.log.filter(([k]) => k === "tool").map(([, t]) => h("div", { title: t }, t));
function fold2(id, start, title, body, cls = "") {
  const el = h("details", { className: `step ${cls}`, open: opened.get(id) ?? start }, h("summary", {}, title, icon("right", 14)), h("div", { className: "in" }, body));
  el.firstChild.addEventListener("click", () => opened.set(id, !el.open));
  return el;
}
function stepView(t, s, last) {
  if (s.role === "user") return h("div", { className: "user" }, h("div", {}, s.text));
  const tag = t.mode === "council" && s.role === "answer" && Object.entries(t.sources).find(([, b]) => b === s.body)?.[0];
  const findings = s.role === "review" ? s.data?.findings || [] : [];
  const head = [s.status === "running" ? h("i", { className: "mark busy" }) : null, h("span", {}, s.title), s.body && h("span", { className: "who" }, NAMES[s.body] + (tag ? `（${tag}）` : "")),
    h("span", { className: "small", style: "overflow:hidden;text-overflow:ellipsis;white-space:nowrap" }, brief(s)), s.ended && s.role !== "check" && h("span", { className: "small" }, span(s.ended - s.started))];
  const partial = s.status === "running" && !["plan", "draft", "review"].includes(s.role) ? s.log.filter(([k]) => k === "text").map(([, x]) => x).join("\n\n") : "";
  const body = [s.notes.map((n) => h("p", { className: "note" }, n)), h("div", { className: "tools" }, tools(s)),
    ["plan", "draft"].includes(s.role) && s.data ? planView(s.data) : s.role === "check" ? h("pre", { className: "out" }, s.text) : s.role === "shot" ? h("div", { className: "thumbs" }, (s.data?.shots || []).map((x) => thumb(x.path, x.label))) : md(s.text || partial),
    findings.map((f) => h("div", { className: "finding" }, h("span", { className: `sev ${f.severity}` }, SEV[f.severity] || f.severity), h("code", {}, f.file + (f.line ? `:${f.line}` : "")), h("p", {}, inline(f.issue)), f.suggestion && h("p", { className: "soft" }, "建议：", inline(f.suggestion))))];
  const start = (s.role === "plan" && last && t.status === "waiting_plan") || (s.role === "check" && s.status === "failed" && last);
  return fold2(s.id, start, head, body, s.body);
}
function by(t, s) {
  return h("div", { className: `by ${s.body}` }, h("i", { className: "dot" }), `${NAMES[s.body]} · ${s.model ? modelName(s.body, bySlug(s.body) ? s.model.replace(/-(low|medium|high|xhigh|max)$/, "") : s.model) : ""} · ${span(t.ended - t.at)}${t.light && !t.options.chosen ? " · 任务简单，自动用了轻量模型" : ""}`,
    iconButton("copy", "复制回答", act(async () => { await navigator.clipboard.writeText(s.text); toast("已复制"); }), { style: "padding:3px" }));
}
function changeCard(t) {
  const pending = !t.outcome && run.status === "ready", busy = !t.outcome && live(run);
  const [tone, line] = VERDICT[t.verdict] || ["", ""], sum = (k) => t.changed.reduce((a, f) => a + (f[k] || 0), 0);
  const does = (path, done) => act(async () => { await api(`runs/${run.id}/${path}`, {}); if (done) toast(done); });
  return h("div", { className: "card" }, h("div", { className: "row" }, h("b", { className: "grow" }, `改了 ${t.changed.length} 个文件 `, h("span", { className: "good" }, `+${sum("added")}`), " ", h("span", { className: "bad" }, `−${sum("removed")}`)),
    t.changed.some((f) => /\.html?$/i.test(f.file)) && h("button", { onclick: () => openWeb(t.changed.find((f) => /\.html?$/i.test(f.file)).file) }, icon("globe", 15), " 预览页面"),
    h("button", { onclick: () => { diffTurn = t.id; diffKey = ""; setPanel("diff"); } }, "查看改动")),
    h("div", { className: "changed" }, t.changed.slice(0, 8).map((f) => h("div", {}, h("button", { className: "grow linky", title: "在右侧查看", onclick: () => viewFile("run:" + run.id, f.file) }, f.file), h("span", { className: "soft" }, f.added === null ? "二进制" : `+${f.added} −${f.removed}`))), t.changed.length > 8 && h("p", { className: "soft" }, `还有 ${t.changed.length - 8} 个`)),
    line && !busy && h("p", { className: `small ${tone}`, style: "margin-top:8px" }, line),
    !busy && !t.outcome && (t.open || []).map((f) => h("p", { className: "small", style: "margin-top:6px" }, h("b", {}, `${NAMES[f.by]}：`), inline(f.issue))),
    t.outcome ? h("p", { className: "soft small", style: "margin-top:8px" }, OUTCOME[t.outcome] + (t.branch ? `：${t.branch}` : "")) : pending && [h("p", { className: "small soft" }, "改动还在隔离副本里，你的项目没有动过。想再改就直接回复。"),
      h("div", { className: "row" }, h("button", { className: "primary", onclick: does("apply", "已写入你的项目，还没有提交 git。") }, "应用到项目"), h("button", { onclick: does("branch") }, "存为分支"), h("span", { className: "grow" }),
        h("button", { className: "plain danger", onclick: act(async () => { if (await ask({ title: "丢弃这次改动？", text: "你的项目不受影响。丢弃后仍能在这里查看改了什么。", ok: "丢弃", danger: true })) await api(`runs/${run.id}/discard`, {}); }) }, "丢弃"))]);
}
function needCard(t, last) {
  const again = () => api(`runs/${run.id}/send`, { mode: "auto", text: t.text, files: t.files.map(({ path }) => ({ path })), options: t.options.chosen ? t.options : {} });
  const fix = act(async () => {
    if (t.need === "folder") {
      const { path } = await api("pick-folder", { initial: "" });
      if (!path) return;
      await api(`runs/${run.id}/update`, { workspace: path });
    } else await api("workspace", { path: run.workspace, init: true });
    await again();
  });
  return h("div", { className: "card" }, h("p", {}, t.error), last && !live(run) && h("div", { className: "row" }, h("button", { className: "primary", onclick: fix }, t.need === "folder" ? "选文件夹并继续" : "初始化 git 并继续")));
}
function turnView(t, last) {
  const steps = t.steps.filter((s) => !["user", "route"].includes(s.role)), out = [h("div", { className: "user", id: "t-" + t.id },
    t.files.length > 0 && h("span", { className: "files" }, t.files.map((f) => f.image ? thumb(f.path, f.name) : h("button", { className: "chip", title: "在右侧查看", onclick: () => viewFile("file", f.path) }, icon("file", 14), h("span", {}, f.name)))), h("div", {}, t.text), MODES[t.mode] && h("small", {}, MODES[t.mode]))];
  if (t.mode === "open") { out.push(h("p", {}, t.result, "　", h("button", { onclick: () => showPage(t.open) }, "再打开一次"))); return h("article", {}, out); }
  const routing = t.steps.find((s) => s.role === "route");
  if (routing?.status === "running") out.push(h("div", { className: "by" }, h("i", { className: "mark busy" }), "正在看你想做什么"));
  const final = t.mode === "solo" ? steps[0] : t.mode === "council" ? steps.find((s) => s.role === "synth") || (t.verdict === "alone" ? steps.find((s) => s.body === t.lead && s.text) : null) : steps.filter((s) => s.role === "build" && s.status === "done").at(-1);
  if (t.mode === "solo" && final) {
    const used = tools(final), text = final.text || final.log.filter(([k]) => k === "text").map(([, x]) => x).join("\n\n");
    if (final.status === "running" && !text) out.push(h("div", { className: `by ${final.body}` }, h("i", { className: "mark busy" }), final.body ? `${NAMES[final.body]} 正在想` : "正在准备"));
    if (used.length || final.notes.length) out.push(fold2(final.id, false, [`${final.status === "running" ? "正在使用工具，已" : "用了"} ${used.length} 次工具`], [final.notes.map((n) => h("p", { className: "note" }, n)), h("div", { className: "tools" }, used)]));
    if (text) out.push(h("div", { className: "answer" }, md(text)));
  } else {
    for (const s of t.steps) if (s.role !== "route") if (s !== final || s.status === "running" || t.mode === "build") out.push(stepView(t, s, s === t.steps.at(-1)));
    if (final?.status === "done" && !(t.mode === "build" && t.status === "running")) out.push(h("div", { className: "answer" }, md(final.text)));
    if (t.verdict === "alone") out.push(h("p", { className: "warn small" }, "这次只有一家在场，没有形成会审。"));
    if (t.verdict === "empty") out.push(h("p", { className: "warn small" }, "主笔没有改动任何文件。"));
  }
  if (t.ended && final?.text) out.push(by(t, final));
  if (t.changed.length && t.status !== "running") out.push(changeCard(t));
  if (t.status === "waiting_plan") out.push(h("div", { className: "card" }, h("p", {}, "计划可以吗？想改就直接在下面回复。"), h("div", { className: "row" }, h("button", { className: "primary", onclick: act(() => api(`runs/${run.id}/plan`, { approve: true })) }, "按计划开工"))));
  if (t.status === "waiting_quota") out.push(h("div", { className: "card" }, h("p", { className: "warn", style: "white-space:pre-wrap" }, t.ask), h("p", { className: "small soft", style: "margin-top:8px" }, "继续会接着用它的额度；停下的话，已经做好的部分会留着。也可以等额度重置后再继续。"),
    h("div", { className: "row" }, h("button", { className: "primary", onclick: act(() => api(`runs/${run.id}/go-on`, {})) }, "继续"), h("button", { onclick: act(() => api(`runs/${run.id}/cancel`, {})) }, "停下"))));
  if (t.status === "cancelled") out.push(h("p", { className: "soft small" }, "已停止。"));
  if (t.created) out.splice(1, 0, h("p", { className: "small soft" }, `新建了项目文件夹：${t.created}`));
  if (t.need) out.push(needCard(t, last)); // 缺文件夹或 git，补上就能接着做，不算出错
  else if (t.error) out.push(h("p", { className: "bad", style: "white-space:pre-wrap;margin-top:8px" }, t.error));
  out.push(...t.notes.map((n) => h("p", { className: "note" }, n)));
  if (last && t.status === "done" && !t.rating && t.lead) {
    const vote = (v) => act(() => api(`runs/${run.id}/rate`, { turn: t.id, rating: v }));
    out.push(h("div", { className: "card rate" }, h("span", { className: "grow" }, `${NAMES[t.lead]} 这次表现如何？`), [["bad", "差"], ["ok", "一般"], ["good", "好"]].map(([v, x]) => h("button", { className: "plain", onclick: vote(v) }, x)), iconButton("close", "不评价", vote("skip"))));
  }
  return h("article", {}, out);
}
function drawTurns() {
  const box = $("scroll"), host = $("turns"), end = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  const old = new Map([...host.children].map((n) => [n.dataset.id, n]));
  // 内容没变的轮次保留原节点，选中的文字和滚动位置就不会丢。
  const next = run.turns.map((t, i) => {
    const last = i === run.turns.length - 1, sig = JSON.stringify([t, last, t.changed.length ? run.status : ""]);
    let node = old.get(t.id);
    if (!node || node.sig !== sig) { node = Object.assign(turnView(t, last), { sig }); node.dataset.id = t.id; }
    return node;
  });
  const top = box.scrollTop;
  host.replaceChildren(...next);
  box.scrollTop = end ? box.scrollHeight : top;
}
function drawLines() {
  const others = S.runs.filter((r) => r.status === "running" && r.id !== run?.id), q = run?.queue || [];
  $("lines").replaceChildren(...[others.length > 0 && h("div", { className: "line" }, h("i", { className: "mark busy" }), h("span", { className: "grow" }, `另有 ${others.length} 个对话正在进行`), h("button", { onclick: () => open(others[0].id) }, "去看看")),
    ...q.map((m) => h("div", { className: "line" }, h("span", { className: "grow", style: "overflow:hidden;text-overflow:ellipsis;white-space:nowrap" }, `${live(run) ? "排队中" : "没有发送"}：${m.text}`), h("button", { onclick: act(() => api(`runs/${run.id}/unqueue`, { message: m.id })) }, "移除"))),
    q.length > 0 && !live(run) && h("div", { className: "line" }, h("button", { onclick: act(() => api(`runs/${run.id}/flush`, {})) }, "继续发送"))].filter(Boolean));
}
function head(title, extra = []) {
  return h("header", { className: "head" }, document.body.classList.contains("folded") && iconButton("sidebar", "展开侧栏", () => fold(false)), h("h1", {}, title), extra);
}
function chatPage() {
  dock = composer(run.id);
  $("main").replaceChildren(h("div", { id: "head" }), h("div", { className: "scroll", id: "scroll" }, h("div", { className: "col", id: "turns" })), h("div", { className: "dock" }, h("div", { id: "lines" }), dock.el));
  drawChat();
  $("scroll").scrollTop = $("scroll").scrollHeight;
  dock.focus();
}
function drawChat() {
  seen = run.rev;
  $("head").replaceChildren(head(run.title, [iconButton("more", "管理对话", (e) => manage(e.currentTarget, run)), h("span", { className: "grow" }), iconButton("share", "导出为 Markdown", act(() => save(run))),
    iconButton("folder", "文件", () => setPanel(panel === "files" ? "" : "files"), { "aria-pressed": String(panel === "files") }),
    iconButton("globe", "内置浏览器", () => setPanel(panel === "web" ? "" : "web"), { "aria-pressed": String(panel === "web") }),
    iconButton("outline", "步骤与改动", () => setPanel(panel ? "" : "toc"), { "aria-pressed": String(!!panel) })]));
  drawTurns(); drawLines(); dock.draw(); drawPanel();
  followOpen();
}

// —— 右侧面板 ——
function setPanel(next) { panel = localStorage.panel = next; drawPanel(); }
const files = filesPanel({ api, dark: isDark, quote: (path) => { const box = document.querySelector(".composer textarea"); if (!box) return; box.value = `${box.value}${box.value && !/\s$/.test(box.value) ? " " : ""}\`${path}\` `; box.dispatchEvent(new Event("input")); box.focus(); } });
let filesOf = "";
// 在右侧打开一个文件。scope 是 file 时，path 是附件或资料库里的完整路径。
function viewFile(scope, path) { panel = localStorage.panel = "files"; files.show(scope, path); drawPanel(); }
addEventListener("view-file", (e) => { if (run?.workspace) viewFile("run:" + run.id, e.detail); });
function drawPanel() {
  const chat = route.page === "chat" && !!run, owner = chat ? run.id : `${route.page}:${freshFolder}`;
  if (filesOf !== owner) { // 换了对话就不再停在上一个对话的文件上；刚点开的除外
    if (filesOf && files.viewing && !(files.viewing.scope === "file" || files.viewing.scope === "run:" + run?.id || files.viewing.scope === "dir:" + freshFolder)) files.clear();
    filesOf = owner;
  }
  // 新建页选了文件夹、资料库里点开文档时，也能看文件。
  const show = panel && (chat || (panel === "files" && ((route.page === "new" && (freshFolder || files.viewing)) || (route.page === "library" && files.viewing))));
  $("panel").hidden = !show;
  $("panel").className = panel === "toc" ? "" : panel;
  sizes();
  if (!show) return;
  const tab = (id, name) => h("button", { role: "tab", "aria-selected": String(panel === id), onclick: () => { diffTurn = ""; setPanel(id); } }, name);
  let body = $("panel").querySelector(".body:not(.web, .filepane)"), site = $("panel").querySelector(".body.web");
  const key = `${panel}:${owner}`;
  if (!body || body.dataset.for !== key) { // 只在切换时重建：挪动 iframe 会让网页重新加载
    if (site && site.dataset.run !== owner) { site.remove(); site = null; }
    if (!site) { site = h("div", { className: "body web" }); site.dataset.run = owner; $("panel").append(site); }
    if (!files.el.isConnected) $("panel").append(files.el);
    body?.remove(); $("panel").querySelector(".tabs.bar")?.remove();
    body = h("div", { className: "body" }); body.dataset.for = key; diffKey = "";
    $("panel").prepend(h("div", { className: "bar tabs" }, chat && [tab("toc", "步骤"), tab("diff", "改动")], tab("files", "文件"), chat && tab("web", "浏览器"), h("span", { className: "grow" }), iconButton("close", "关闭面板", () => setPanel(""))), body);
    body.hidden = panel === "web" || panel === "files"; site.hidden = panel !== "web"; files.el.hidden = panel !== "files"; // 浏览器和文件只藏起来，切回来时还在原处
  }
  if (panel === "files") return files.draw(chat ? { scope: run.workspace ? "run:" + run.id : "", label: run.workspace, copy: !!run.tree, changed: new Set(run.changed.map((f) => f.file)),
    files: [...new Map(run.turns.flatMap((t) => t.files).map((f) => [f.path, f])).values()], stamp: `${run.status === "ready"}:${run.turns.flatMap((t) => t.steps).filter((s) => s.role === "build" && s.ended).length}:${run.turns.filter((t) => t.outcome).length}` }
    : { scope: route.page === "new" && freshFolder ? "dir:" + freshFolder : "", label: freshFolder, copy: false, changed: new Set(), files: [], stamp: "" });
  if (panel === "web") return drawWeb(site).catch((e) => toast(e.message));
  if (panel === "diff") return drawDiff(body).catch((e) => toast(e.message));
  const jump = (id) => () => $(id)?.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  const mark = (x) => (x === "running" ? h("i", { className: "mark busy" }) : icon({ failed: "close", cancelled: "stop", skipped: "close", waiting_plan: "more", waiting_quota: "more" }[x] || "check", 14));
  body.replaceChildren(h("div", { className: "toc" }, run.turns.map((t) => [h("button", { onclick: jump("t-" + t.id) }, h("span", {}, t.text)), t.mode !== "solo" && t.steps.filter((s) => !["user", "route"].includes(s.role)).map((s) => h("button", { className: "sub", onclick: jump("t-" + t.id) }, mark(s.status), h("span", {}, `${s.title}${s.body ? ` · ${NAMES[s.body]}` : ""}`)))])));
}
// 按对话里的要求打开网页。没有桌面外壳时，外部网站交给系统浏览器。
function showPage(target) {
  if (/^https?:/.test(target) && !window.shell && !/^https?:\/\/(localhost|127\.0\.0\.1)(:|\/|$)/.test(target)) return act(() => api("open-url", { url: target }))();
  openWeb(target);
}
const started = Date.now() / 1000, shownPages = new Set();
function followOpen() {
  const t = run.turns.at(-1);
  // 只对刚发生的生效；翻看旧对话时不会突然跳出网页。
  if (t?.open && t.status === "done" && t.ended > started && Date.now() / 1000 - t.ended < 15 && !shownPages.has(t.id)) { shownPages.add(t.id); showPage(t.open); }
}
// 内置浏览器。网页放在独立来源的 iframe 里，脚本碰不到星枢本身。
let web = { run: "", url: "", stamp: "" };
function openWeb(target) {
  if (/^https?:\/\//.test(target)) web = { ...web, run: run?.id || "", want: target };
  else web = { ...web, run: run.id, want: "file:" + decodeURIComponent(target).replace(/^file:\/+/, "").replace(/\\/g, "/") };
  panel = "web"; localStorage.panel = panel;
  drawChat();
}
addEventListener("preview", (e) => {
  const url = e.detail, local = /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\]|[^/]*\.localhost)(:|\/|$)/.test(url);
  // 没有桌面外壳时，外部网站大多禁止嵌入，直接交给系统浏览器。
  if (/^https?:/.test(url) && !local && !(window.shell && run)) return act(() => api("open-url", { url }))();
  if (run) openWeb(url);
});
async function drawWeb(host) {
  // 改动更新、应用或丢弃后，网页内容会变，自动刷新一次。
  const stamp = `${run.status === "ready"}:${run.turns.flatMap((t) => t.steps).filter((s) => s.role === "build" && s.ended).length}:${run.turns.filter((t) => t.outcome).length}`;
  if (host.dataset.stamp === stamp && !web.want) return;
  const first = !host.dataset.stamp;
  host.dataset.stamp = stamp;
  const id = run.id, info = await api(`runs/${id}/preview`);
  if (panel !== "web" || run?.id !== id || !host.isConnected) return;
  const full = (p) => `${info.origin}/${p.split("/").map(encodeURIComponent).join("/")}`;
  const want = web.want, mine = web.run === id;
  web.want = "";
  let url = mine && web.url ? web.url : "";
  if (want?.startsWith("file:")) {
    const path = want.slice(5), hit = info.pages.find((p) => path === p || path.endsWith("/" + p));
    if (hit) url = full(hit); else toast("项目里找不到这个网页文件");
  } else if (want) url = want;
  if (!url && info.pages.length) url = full(info.pages[0]);
  const shown = (u) => (info.origin && u.startsWith(info.origin + "/") ? decodeURIComponent(u.slice(info.origin.length + 1)) : u);
  const load = (u) => { web = { ...web, run: id, url: u }; host.querySelector(".addr").value = shown(u); host.querySelector(".blank").hidden = !!u;
    // 每次都换新的 iframe：打开过禁止嵌入的网址后，旧的那个会一直白屏。
    const old = host.querySelector("iframe, webview"), own = !!info.origin && u.startsWith(info.origin + "/");
    if (old?.tagName === "WEBVIEW" && u && old.partition === (own ? "preview" : "persist:web")) { old.loadURL(u).catch(() => {}); return; }
    old?.remove();
    if (!u) return;
    const frame = document.createElement(window.shell ? "webview" : "iframe");
    frame.title = "网页";
    if (window.shell) {
      // 桌面程序里是真正的浏览器页面。外部网站和项目网页各用各的会话。
      frame.setAttribute("partition", own ? "preview" : "persist:web");
      frame.setAttribute("allowpopups", "");
      const moved = () => {
        const now = frame.getURL();
        if (!now || now === "about:blank") return;
        web = { ...web, url: now };
        if (document.activeElement !== host.querySelector(".addr")) host.querySelector(".addr").value = shown(now);
        host.querySelector(".go-back").disabled = !frame.canGoBack();
        host.querySelector(".go-next").disabled = !frame.canGoForward();
      };
      for (const name of ["did-navigate", "did-navigate-in-page", "did-stop-loading"]) frame.addEventListener(name, moved);
      frame.addEventListener("did-start-loading", () => host.classList.add("loading"));
      frame.addEventListener("did-stop-loading", () => host.classList.remove("loading"));
      frame.addEventListener("did-fail-load", (e) => { if (e.isMainFrame && e.errorCode !== -3) toast(`打不开 ${e.validatedURL}（${e.errorDescription}）`); });
    } else frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms allow-modals allow-popups allow-pointer-lock allow-downloads");
    frame.setAttribute("src", u);
    host.querySelector(".stage").prepend(frame);
  };
  if (first) {
    const enter = () => {
      const v = host.querySelector(".addr").value.trim();
      if (!v) return;
      if (/^https?:\/\//.test(v)) load(v);
      else if (/^(localhost|127\.0\.0\.1)(:|\/|$)/.test(v) || /^:?\d{2,5}(\/|$)/.test(v)) load("http://" + (/^:?\d/.test(v) && !v.startsWith("127.") ? "localhost:" + v.replace(/^:/, "") : v));
      else if (/^[\w-]+(\.[\w-]+)+/.test(v) && !/\.html?$/i.test(v)) load("https://" + v);
      else if (window.shell && !/\.html?$/i.test(v) && !host.pages.includes(v)) load("https://www.bing.com/search?q=" + encodeURIComponent(v));
      else host.origin ? load(host.origin + "/" + v.split("/").map(encodeURIComponent).join("/")) : toast("先选项目，或者输入完整网址");
    };
    const view = () => host.querySelector("webview");
    host.append(h("div", { className: "nav" }, window.shell && [iconButton("back", "网页后退", () => view()?.goBack(), { disabled: true, className: "ib go-back" }), iconButton("forward", "网页前进", () => view()?.goForward(), { disabled: true, className: "ib go-next" })],
      iconButton("reload", "刷新", () => { if (view()) view().reload(); else if (web.url) load(web.url); }),
      h("input", { className: "addr", spellcheck: false, "aria-label": "网址或网页文件", placeholder: window.shell ? "输入网址、搜索内容，或 localhost:5173" : "输入 localhost:5173，或项目里的网页文件", onkeydown: (e) => { if (e.key === "Enter") enter(); } }),
      iconButton("down", "项目里的网页", (e) => menu(e.currentTarget, host.pages.length ? host.pages.map((p) => ({ label: p, checked: web.url === `${host.origin}/${p.split("/").map(encodeURIComponent).join("/")}`, run: () => load(`${host.origin}/${p.split("/").map(encodeURIComponent).join("/")}`) })) : ["项目里还没有网页文件"], { align: "right", wide: true })),
      iconButton("phone", "切换手机宽度", () => host.classList.toggle("narrow")),
      iconButton("out", "用系统浏览器打开", act(async () => { if (web.url) await api("open-url", { url: web.url }); }))),
      h("p", { className: "from small soft" }), h("div", { className: "stage" }, h("p", { className: "blank soft" }, "这里可以看项目里的网页。项目用开发服务器的话，先把它跑起来，再在上面输入地址，例如 localhost:5173。")));
  }
  Object.assign(host, { pages: info.pages, origin: info.origin });
  host.querySelector(".from").textContent = info.copy ? "正在看隔离副本里的版本，还没应用到你的项目。" : "";
  host.querySelector(".from").hidden = !info.copy;
  // 正在看外部网站时，项目有更新也不打断。
  if (first || want || !url || url.startsWith(info.origin + "/")) load(url);
}
async function drawDiff(host) {
  const t = run.turns.find((x) => x.id === diffTurn), key = `${run.id}:${diffTurn}:${run.status}:${run.turns.flatMap((x) => x.steps).filter((s) => s.role === "build" && s.ended).length}`;
  if (key === diffKey) return;
  diffKey = key;
  const { diff } = await api(`runs/${run.id}/diff?turn=${t ? t.id : ""}`);
  if (key !== diffKey) return;
  const files = diff.split(/^(?=diff --git )/m).filter((x) => x.trim());
  host.replaceChildren(...(files.length ? files.map((f) => {
    const lines = f.replace(/\n$/, "").split("\n"), at = lines.findIndex((l) => l.startsWith("@@"));
    const name = (lines.find((l) => l.startsWith("+++ b/")) || lines.find((l) => l.startsWith("--- a/")) || lines[0].replace(/^diff --git a\/.* (?=b\/)/, "+++ ")).slice(6);
    const shown = at < 0 ? lines.slice(1) : lines.slice(at), n = (c) => (at < 0 ? 0 : shown.filter((l) => l[0] === c).length);
    return h("details", { className: "file", open: shown.length < 600 }, h("summary", {}, name, "　", h("span", { className: "good" }, `+${n("+")}`), " ", h("span", { className: "bad" }, `−${n("-")}`)),
      h("pre", {}, shown.map((l) => h("span", { className: { "+": "a", "-": "d", "@": "h" }[l[0]] || "" }, l || " "))));
  }) : [h("p", { className: "soft", style: "padding:8px" }, "还没有改动。")]));
}

// —— 其他页面 ——
// 四家放在一起看。DeepSeek 没有剩余额度的说法，用余额代替。
function stars() {
  const d = S.deepseek, on = d.key && S.config.workflow.router === "deepseek";
  return [...S.bodies, ...(d.key ? [{ id: "deepseek", label: "DeepSeek", state: on && !d.note ? "ready" : "off", reason: d.note || "没有启用", calls_5h: d.calls_5h || 0, busy: 0, quota: [] }] : [])];
}
const IDEAS = [["做一个番茄钟网页，能开始、暂停、重置", "做东西"], ["帮我打开 B 站", "看网页"], ["你们三家讨论一下：个人博客用什么搭最省心", "会审"], ["/讲明白 什么是向量数据库", "提问"]];
function drawHome() {
  const box = $("home-more");
  if (!box) return;
  const recent = S.runs.slice(0, 4), col = (title, kids) => h("section", {}, h("h3", {}, title), kids);
  box.replaceChildren(
    col("试试这样说", IDEAS.map(([text, tag]) => h("button", { className: "idea", onclick: () => { const b = document.querySelector(".composer textarea"); b.value = text; b.dispatchEvent(new Event("input")); b.focus(); } }, h("span", { className: "grow" }, text), h("small", {}, tag)))),
    col("接着做", recent.length ? recent.map((r) => h("button", { className: "idea", onclick: () => open(r.id) }, h("span", { className: "grow" }, r.title), h("small", {}, { running: "进行中", ready: "等你处理", waiting_plan: "等你确认" }[r.status] || day(r.updated)))) : h("p", { className: "soft small" }, "还没有对话。")),
    col("四家状态", stars().map((b) => { const n = b.id === "deepseek" ? null : left(b); return h("div", { className: `stat ${b.id}` }, h("span", {}, b.label), h("div", { className: "meter" }, h("i", { style: `width:${n ?? (b.state === "ready" ? 100 : 0)}%` })), h("small", {}, n !== null ? `${n}%` : b.id === "deepseek" && S.deepseek.balance.length ? money(S.deepseek) : b.state === "ready" ? "可用" : b.reason)); })));
  paintHome ||= sky(canvas, { full: false });
  paintHome({ bodies: stars(), live: S.bodies.filter((b) => b.busy).map((b) => ({ body: b.id })), says: {} });
}
function newPage() {
  dock = composer("new");
  $("main").replaceChildren(head(""), h("div", { className: "home" }, canvas, h("div", { className: "home-in" }, h("h2", {}, "这次要做什么？"), h("div", { className: "dock" }, h("div", { id: "lines" }), dock.el), h("div", { id: "home-more" }))));
  run = null;
  drawLines(); drawPanel(); drawHome(); dock.focus();
}
const page = (title, note, ...kids) => { $("main").replaceChildren(head(""), h("div", { className: "scroll" }, h("div", { className: "page" }, title && h("h2", {}, title), note && h("p", { className: "soft" }, note), kids))); drawPanel(); };
let libKind = "docs", libText = "";
const sizeText = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`);
const upload = act(async (files) => {
  const bad = [];
  let done = 0;
  for (const f of files) {
    if (f.size > 100e6) { toast(`${f.name} 超过 100 MB，加不了`); continue; }
    const doc = await api("library-upload", f, f.name);
    done += 1;
    if (doc.note) bad.push(doc.note);
  }
  if (done) toast([`已存入资料库：${done} 份`, ...bad].join("\n"));
  libKind = "docs"; await libraryPage();
});
async function libraryPage() {
  const { docs, items } = await api("library"), names = { change: "代码改动", council: "会审结论", file: "对话附件" };
  if (route.page !== "library") return;
  const picker = h("input", { type: "file", multiple: true, hidden: true, onchange: () => upload([...picker.files]) });
  const use = (x) => { const d = drafts.get("new") || { text: "", files: [] }; if (!d.files.some((f) => f.path === x.path)) d.files.push({ ...x, thumb: "" }); drafts.set("new", d); go("#/new"); };
  const drop = async (x) => { if (await ask({ title: `删除“${x.name}”？`, text: "会从资料库永久删除。以前的对话里仍有它的名字，但打不开内容了。", ok: "删除", danger: true })) { await api(`library/${x.id}/delete`, {}); await libraryPage(); } };
  const rows = h("div");
  const show = () => {
    const q = libText.toLowerCase(), hit = libKind === "docs" ? docs.filter((x) => x.name.toLowerCase().includes(q)) : items.filter((x) => x.kind === libKind && `${x.title} ${x.name || ""}`.toLowerCase().includes(q));
    rows.replaceChildren(...(hit.length ? hit.map((x) => libKind === "docs"
      ? h("div", { className: "doc" }, x.image ? thumb(x.path, x.name) : icon("file", 20), h("div", { className: "grow" }, h("button", { className: "name linky", title: "在右侧查看", onclick: () => viewFile("file", x.path) }, x.name), h("small", {}, [sizeText(x.size), day(x.at), x.note].filter(Boolean).join(" · "))),
        h("button", { onclick: () => use(x) }, "用它提问"), iconButton("more", `管理 ${x.name}`, (e) => menu(e.currentTarget, [{ label: "用系统程序打开", icon: "out", run: () => api(`library/${x.id}/open`, {}) }, { label: "删除", danger: true, run: () => drop(x) }], { align: "right" })))
      : h("button", { className: "lib", onclick: () => { if (x.kind === "change") { diffTurn = x.turn; diffKey = ""; panel = localStorage.panel = "diff"; } open(x.run); } }, x.kind === "file" ? x.name : x.title,
        h("small", {}, [x.kind === "change" && `${x.files.length} 个文件，${x.outcome ? OUTCOME[x.outcome] : "等你处理"}`, x.workspace && base(x.workspace), day(x.at)].filter(Boolean).join(" · "))))
      : [h("p", { className: "soft", style: "padding:18px 6px" }, q ? "没有找到。" : libKind === "docs" ? "还没有文档。把文件拖到这里，或点右上角上传。" : "这里还没有东西。")]));
  };
  page("", "", h("div", { className: "row" }, h("h2", { className: "grow" }, "资料库"), picker, h("button", { className: "primary", onclick: () => picker.click() }, "上传文档")),
    h("p", { className: "soft" }, "存一次，以后哪个对话都能用。支持 PDF、Word、Excel、PPT（含旧格式）、图片、代码和各种文本，单个不超过 100 MB。"),
    h("div", { className: "row tabs", style: "margin:16px 0 8px" }, [["docs", "文档"], ...Object.entries(names)].map(([k, n]) => h("button", { role: "tab", "aria-selected": String(libKind === k), onclick: () => { libKind = k; libraryPage(); } }, n)),
      h("span", { className: "grow" }), h("input", { style: "width:200px", placeholder: "筛选", "aria-label": "筛选", value: libText, oninput: (e) => { libText = e.target.value; show(); } })), rows);
  show();
}
addEventListener("dragover", (e) => { if (route.page === "library") e.preventDefault(); });
addEventListener("drop", (e) => { if (route.page === "library" && e.dataTransfer.files.length) { e.preventDefault(); upload([...e.dataTransfer.files]); } });
let exam = null; // 最近一次对比结果，切换页面后还能看到
const KEY_PAGE = "https://platform.deepseek.com/api_keys";
function routerCard() {
  const d = S.deepseek, on = S.config.workflow.router === "deepseek", use = (router) => act(async () => { S = await api("config", { workflow: { router } }); pluginsPage(); });
  const fill = act(async () => {
    const v = await ask({ title: "填写 DeepSeek 的 API key", text: "加密后只存在这台电脑上，填完后界面也看不到原文。不要把 key 发到任何聊天里。", ok: "保存", fields: [{ label: "API key", hint: "sk-…", secret: true }] });
    if (v) { S = await api("deepseek", { key: v[0] }); exam = null; pluginsPage(); }
  });
  const test = act(async (e) => { e.currentTarget.textContent = "正在考 10 道题……"; try { exam = await api("deepseek", { exam: true }); S = await api("state"); } finally { pluginsPage(); } });
  return h("section", { className: "card" }, h("div", { className: "row" }, h("i", { className: `dot ${on && !d.note ? "" : "off"}`, style: "--c:var(--deepseek)" }), h("h3", {}, "DeepSeek"),
      h("span", { className: "soft small grow" }, !d.key ? "没有填 key，现在由 Claude 判断意图" : d.note ? `${d.note}，暂时由 Claude 判断` : on ? "正在负责判断意图" : "key 已保存，没有启用"),
      d.key ? h("button", { onclick: test }, on ? "重新对比" : "对比并启用") : h("button", { onclick: fill }, "填写 key"),
      d.key && h("button", { onclick: use(on ? "claude" : "deepseek") }, on ? "停用" : "直接启用")),
    h("p", { className: "small soft" }, "只用来判断你想做什么、该由谁来做，不写代码也不参加会审。出错或余额用完时自动换回 Claude。会发给它：你这句话、最近两轮对话的开头、附件和项目里网页的文件名；不发文件内容、代码和本机路径。"),
    !d.key && h("p", { className: "setup small" }, "先在 DeepSeek 网站注册、充值，新建一个 key，再回来填写。 ", h("button", { onclick: act(() => api("open-url", { url: KEY_PAGE })) }, "打开网站")),
    exam && h("div", { className: "small" }, h("p", { className: exam.enabled ? "good" : "warn" }, exam.error ? `没考成：${exam.error}。继续由 Claude 判断。` : `对了 ${exam.right}/${exam.total}，平均 ${exam.seconds} 秒（Claude 平均要 2 秒多）。${exam.enabled ? "已启用。" : "没有全对，先不启用。"}`),
      exam.rows.filter((r) => !r.ok && !exam.error).map((r) => h("p", { className: "soft" }, `“${r.text}” 判断成了 ${r.got || r.error}`))),
    d.key && h("div", { className: "row" }, h("button", { onclick: fill }, "更换 key"), h("button", { className: "plain danger", onclick: act(async () => { if (await ask({ title: "删除保存的 key？", text: "会从这台电脑上删掉，并换回 Claude 判断。DeepSeek 网站上的 key 不受影响。", ok: "删除", danger: true })) { S = await api("deepseek", { delete: true }); exam = null; pluginsPage(); } }) }, "删除 key")));
}
function pluginsPage() {
  const edit = (s) => act(async () => {
    const v = await ask({ title: s ? `编辑 /${s.name}` : "新建技能", text: s ? "" : "写一段常用的要求，以后在输入框里打 / 就能用。", ok: "保存", fields: [{ label: "名字", value: s?.name, hint: "例如 周报" }, { label: "内容", value: s?.text, rows: 7 }] });
    if (!v) return;
    S = await api("skills", { name: v[0], text: v[1] });
    if (s && s.name !== v[0].trim()) S = await api("skills", { name: s.name, delete: true });
    pluginsPage();
  });
  page("模型与技能", "接入的模型，以及你自己的技能。", S.bodies.map((b) => {
    const out = h("p", { className: "small soft", hidden: true });
    return h("section", { className: `card ${b.id}` }, h("div", { className: "row" }, h("i", { className: `dot ${b.state === "ready" ? "" : "off"}` }), h("h3", {}, b.label), h("span", { className: "soft small grow" }, stateText(b)),
      ["cooling", "login", "missing", "reserve"].includes(b.state) && h("button", { onclick: act(async () => { S = await api(`bodies/${b.id}/wake`, {}); render(); }) }, "重新检测"),
      h("button", { onclick: act(async () => { out.hidden = false; out.textContent = "正在发一句最短的话……"; const r = await api(`bodies/${b.id}/test`, {}); out.textContent = r.ok ? `通了，用时 ${r.seconds} 秒，回复：${r.text}` : `没通：${r.error}`; }) }, "试一句")), out,
      ["missing", "login"].includes(b.state) && h("p", { className: "setup" }, "还不能用。 ", h("button", { onclick: () => go("#/setup") }, "打开配置向导")));
  }), h("div", { className: "row", style: "margin-top:12px" }, h("button", { onclick: () => go("#/setup") }, "配置向导")), routerCard(), h("div", { className: "row", style: "margin-top:28px" }, h("h3", { className: "grow" }, "技能"), h("button", { onclick: edit(null) }, "新建技能")),
    S.skills.map((s) => h("section", { className: "card" }, h("div", { className: "row" }, h("b", { className: "grow" }, "/" + s.name), h("button", { onclick: edit(s) }, "编辑"), h("button", { className: "plain danger", onclick: act(async () => { if (await ask({ title: `删除 /${s.name}？`, ok: "删除", danger: true })) { S = await api("skills", { name: s.name, delete: true }); pluginsPage(); } }) }, "删除")), h("p", { className: "soft", style: "white-space:pre-wrap" }, s.text.trim()))));
}
// —— 配置向导 ——
const toolReady = (t) => t.installed && t.login === true;
function setupPage() {
  const send = (t, action) => act(async () => { S = await api(`setup/${t.id}/${action}`, {}); setupPage(); });
  const shared = S.config.bodies.claude.via === "agy", tools = S.setup, n = tools.filter(toolReady).length, d = S.deepseek, models = tools.filter((t) => t.id !== "git");
  const finish = () => { localStorage.setupDone = 1; go("#/new"); };
  const key = act(async () => {
    const v = await ask({ title: "填写 DeepSeek 的 API key", text: "加密后只存在这台电脑上，填完后界面也看不到原文。保存后会用 10 道题试一下，全对才启用。", ok: "保存并试一下", fields: [{ label: "API key", hint: "sk-…", secret: true }] });
    if (!v) return;
    S = await api("deepseek", { key: v[0] });
    toast("已保存，正在试……");
    try { exam = await api("deepseek", { exam: true }); toast(exam.enabled ? "DeepSeek 已启用" : exam.error ? `没试成：${exam.error}` : `对了 ${exam.right}/${exam.total}，先不启用`); }
    finally { S = await api("state"); if (route.page === "setup") setupPage(); }
  });
  const step = (t, i) => {
    const [label, tip] = TOOLS[t.id], ok = toolReady(t), busy = t.phase, unknown = t.installed === null, title = t.id === "gemini" && shared ? "Gemini 和 Claude" : label;
    const text = busy === "install" ? "正在安装，一般要一两分钟……" : busy === "login" ? "已打开登录窗口，请在浏览器里登录" : ok ? "已就绪" : unknown ? "正在检查……" : !t.installed ? "没有安装" : "已安装，还没登录";
    return h("section", { className: `card wiz ${t.id}${ok ? " ok" : ""}` }, h("div", { className: "row" }, h("span", { className: "num" }, ok ? icon("check", 16) : i + 1), h("h3", {}, title), h("span", { className: "soft small grow", role: "status" }, text),
      busy ? h("button", { onclick: send(t, "cancel") }, "取消") : !ok && !unknown && h("button", { className: "primary", onclick: send(t, t.installed ? "login" : "install") }, !t.installed ? "安装" : "去登录")),
      !ok && h("p", { className: "small soft" }, t.id === "gemini" && shared ? "两家共用反重力，登录一次就行。用你的 Google 账号登录，Claude 的额度要付费的 Google AI Pro 才有。" : tip, !t.installed && !unknown ? ` 来源：${t.source}` : ""),
      busy === "login" && h("p", { className: "setup small" }, "浏览器没有自动打开，或者网页给了你一串验证码，就看那个黑色窗口：里面有网址，验证码也粘贴在那里。"),
      (busy === "install" || t.error) && t.log.length > 0 && h("pre", { className: "wizlog" }, t.log.join("\n")), t.error && h("p", { className: "small warn" }, t.error));
  };
  page("配置向导", `点按钮就行，不用敲命令。登录在各家官网完成，星枢看不到你的密码。${n}/${tools.length} 项就绪。`, tools.map(step),
    h("section", { className: `card wiz deepseek${d.key ? " ok" : ""}` }, h("div", { className: "row" }, h("span", { className: "num" }, d.key ? icon("check", 16) : tools.length + 1), h("h3", {}, "DeepSeek"), h("span", { className: "tag" }, "可选"), h("span", { className: "soft small grow" }, d.key ? "已填写" : "不填也能用"),
      !d.key && h("button", { onclick: act(() => api("open-url", { url: KEY_PAGE })) }, "获取 key"), !d.key && h("button", { onclick: key }, "填写 key")),
      !d.key && h("p", { className: "small soft" }, `只用来更快地判断你想做什么。不填就由 ${shared ? "Gemini" : "Claude"} 判断，以后也能在“模型与技能”里填。`)),
    h("div", { className: "row", style: "margin-top:20px" }, h("span", { className: "grow small soft" }, models.some(toolReady) ? "缺一两家也能用，任务会自动改派。" : "至少要有一家模型登录成功，才能开始。"),
      h("button", { onclick: act(async () => { S = await api("detect", {}); setupPage(); }) }, "重新检测"), h("button", { className: models.some(toolReady) ? "primary" : "", onclick: finish }, models.some(toolReady) ? "开始使用" : "以后再说")));
}
// —— 面板 ——
const skyCanvas = h("canvas", { className: "sky", title: "拖动旋转，滚轮缩放，双击复位" });
let paintSky, reveal = null;
const ROLES = { scout: "侦察", plan: "写方案", build: "写代码", review: "审查", answer: "回答", advise: "当顾问", synth: "综合", route: "判断意图", exam: "考题", test: "试一句" };
const HOURS = { "5h": 5, "5 小时": 5, weekly: 168, "7 天": 168 };
const FAILED = { quota: "额度用完", auth: "要登录", hang: "卡住", timeout: "超时", cancelled: "已停止", missing: "未安装" };
const lasts = (hrs) => (hrs >= 48 ? `${Math.round(hrs / 24)} 天` : hrs >= 1 ? `${hrs.toFixed(1)} 小时` : `${Math.round(hrs * 60)} 分钟`);
// 用掉的除以这一段已经过去的时间，就是平均每小时烧多少。刚重置不到 10 分钟时不算，误差太大。
function burn(q) {
  const span = HOURS[q.window.split(" · ")[0]], rest = q.resets_at && (q.resets_at - Date.now() / 1000) / 3600, past = span - rest;
  if (!span || !rest || rest <= 0 || past < 0.17) return null;
  const rate = (100 - q.left_pct) / past;
  return { rate, rest, lasts: rate > 0 ? q.left_pct / rate : Infinity };
}
function advice() {
  const by = Object.fromEntries(S.bodies.map((b) => [b.id, b])), off = S.bodies.filter((b) => b.state !== "ready");
  if (off.length === 3) return ["bad", "三家现在都用不了，先到“模型与技能”里看看。"];
  if (off.length) { const writer = S.config.roles.build.find((id) => by[id].state === "ready"); return ["warn", `${off.map((b) => `${b.label} ${b.reason}`).join("；")}。写代码现在由 ${writer ? NAMES[writer] : "没有人"} 来做，其余步骤自动换人。`]; }
  const low = S.bodies.filter((b) => b.level);
  if (low.length) return ["warn", `${low.map((b) => `${b.label} 剩 ${left(b)}%`).join("、")}，正在省着用：少走步骤，小活换省的型号${low.some((b) => b.level === 2) ? "，大任务会先问你" : ""}。`];
  const tight = S.bodies.flatMap((b) => b.quota.map((q) => ({ b, q, x: burn(q) }))).filter(({ x }) => x && x.lasts < x.rest).sort((m, n) => m.x.lasts - n.x.lasts)[0];
  if (tight) return ["warn", `照现在的速度，${tight.b.label} 的${quotaName(tight.q.window)}额度大约 ${lasts(tight.x.lasts)}后用完，比重置早。大任务可以缓一缓。`];
  return ["good", "三家都在，额度够用，按正常分工。"];
}
function gauge(b, log) {
  const top = h("header", {}, h("i", { className: `dot ${b.state === "ready" ? "" : "off"}` }), h("h3", {}, b.label), h("span", { className: "grow small soft" }, b.id === "deepseek" ? "判断意图" : S.config.workflow.advisor === b.id ? `顾问 · ${modelName(b.id, current(b.id).model)}` : modelName(b.id, current(b.id).model)), h("span", { className: "small state" }, b.busy ? "工作中" : b.state === "ready" ? "待命" : b.reason));
  const fact = (k, v) => h("div", {}, h("small", {}, k), h("b", {}, v)), calls = fact("近 5 小时", `${b.calls_5h} 次`);
  if (b.id === "deepseek") {
    const mine = log.filter((x) => x.body === "deepseek" && x.status === "ok").slice(0, 30), avg = mine.length ? mine.reduce((a, x) => a + x.seconds, 0) / mine.length : 0;
    return h("section", { className: "hud deepseek" }, top, h("div", { className: "big" }, S.deepseek.balance.length ? money(S.deepseek) : "—"), h("div", { className: "facts" }, fact("平均用时", avg ? `${avg.toFixed(2)} 秒` : "—"), calls));
  }
  const q = [...b.quota].sort((m, n) => m.left_pct - n.left_pct)[0], pct = q ? Math.round(q.left_pct) : null, x = q && burn(q);
  return h("section", { className: `hud ${b.id}` }, top, h("div", { className: "gauge-in" }, h("div", { className: "big-ring", style: `--p:${pct ?? 0}%`, role: "img", "aria-label": pct === null ? "额度未知" : `剩余 ${pct}%` }, h("b", {}, pct === null ? "—" : pct, pct !== null && h("small", {}, "%"))),
      h("div", { className: "facts" }, fact("每小时用掉", x ? `${x.rate.toFixed(1)}%` : "—"), fact("还能用", !x ? "—" : x.lasts >= x.rest ? "撑到重置" : lasts(x.lasts)), fact("距重置", q?.resets_at ? lasts(Math.max(0, (q.resets_at - Date.now() / 1000) / 3600)) : "—"), calls)),
    h("p", { className: "small soft" }, q ? b.quota.map((y) => `${quotaName(y.window)}剩 ${Math.round(y.left_pct)}%`).join("　") : "还没有读到剩余额度"));
}
// 干活时间线：每一条是一次真实调用，长短是用时。时间范围取能看到内容的最短一档。
function lanes(log, titles) {
  const now = Date.now() / 1000, hours = [1, 6, 24].find((n) => log.filter((x) => x.at > now - n * 3600).length >= 8) || 24, from = now - hours * 3600, pos = (t) => ((t - from) / (now - from)) * 100;
  return h("section", { className: "hud lanes" }, h("header", {}, h("h3", {}, "干活时间线"), h("span", { className: "grow small soft" }, `最近 ${hours} 小时`)),
    stars().map((b) => h("div", { className: `lane ${b.id}` }, h("span", {}, b.label), h("div", {}, log.filter((x) => x.body === b.id && x.at > from).map((x) => h("button", { style: `left:${Math.max(0, pos(x.at - x.seconds))}%;width:${(x.seconds / (now - from)) * 100}%`, className: x.status === "ok" ? "" : "fail",
      title: `${NAMES[x.body]} ${ROLES[x.role] || x.role}，${clock(x.at)}，${x.seconds.toFixed(1)} 秒${titles[x.run] ? `\n${titles[x.run]}` : ""}`, "aria-label": `${NAMES[x.body]} ${ROLES[x.role] || x.role} ${clock(x.at)}`, onclick: () => titles[x.run] && open(x.run) })))),),
    h("div", { className: "lane axis" }, h("span"), h("div", {}, [0, 1, 2, 3, 4].map((i) => h("small", { style: `left:${i * 25}%` }, i === 4 ? "现在" : clock(from + (i * hours * 3600) / 4))))));
}
async function usagePage(data) {
  if (!data && !document.body.classList.contains("cockpit")) return; // 扩散动画还没开始，别抢先换画面
  const u = data || await api("usage");
  if (route.page !== "usage") return;
  const titles = Object.fromEntries(S.runs.map((r) => [r.id, r.title])), [tone, line] = advice(), all = stars(), wait = S.runs.filter((r) => ["ready", "waiting_plan", "waiting_quota"].includes(r.status)), scroll = document.querySelector(".log")?.scrollTop || 0;
  all.forEach((b) => { if (b.id === "deepseek") b.calls_5h = u.deepseek.h5.calls_5h; b.busy = u.live.filter((x) => x.body === b.id).length; });
  const says = Object.fromEntries(all.map((b) => [b.id, u.live.find((x) => x.body === b.id)?.step || (b.state === "ready" ? "" : b.reason)])), cards = all.map((b) => gauge(b, u.log));
  const detail = () => {
    const cell = (x) => `${x.calls_5h} 次 / ${count(x.tokens_in_5h + x.tokens_out_5h)}`, days = [...new Set(u.days.map((d) => d.day))].reverse(), ids = all.map((b) => b.id), week = (id) => (id === "deepseek" ? u.deepseek : u.bodies[id]);
    const box = h("dialog", { className: "dialog wide", onclose: () => box.remove() }, h("h2", {}, "每天的次数和 token"), h("p", { className: "soft small" }, "星枢自己记录的，不包括你在别处用的；剩余额度是整个账号的。"),
      h("table", {}, h("tr", {}, h("th", {}, ""), all.map((b) => h("th", {}, b.label))), h("tr", {}, h("td", {}, "最近 7 天"), ids.map((id) => h("td", {}, cell(week(id).d7)))),
        days.map((d) => h("tr", {}, h("td", {}, d), ids.map((id) => { const x = u.days.find((y) => y.day === d && y.body === id); return h("td", {}, x ? `${x.calls} 次 / ${count(x.tokens_in + x.tokens_out)}` : "—"); }))),
        h("tr", {}, h("td", {}, "你的评价：好 / 一般 / 差"), ids.map((id) => h("td", {}, u.ratings[id] ? ["good", "ok", "bad"].map((k) => u.ratings[id][k]).join(" / ") : "—")))), h("div", { className: "row end", style: "margin-top:14px" }, h("button", { onclick: () => box.close() }, "关闭")));
    document.body.append(box); box.showModal();
  };
  $("main").replaceChildren(h("div", { className: "cock", "data-theme": "dark" }, skyCanvas,
    h("header", { className: "cock-top" }, h("h1", {}, "星枢"), h("p", { className: tone }, line), h("button", { onclick: detail }, "每天明细"), h("button", { onclick: leavePanel, title: "Esc" }, icon("close", 16), "关闭")),
    h("div", { className: "wing" }, cards.filter((_, i) => i % 2 === 0)), h("div", { className: "wing right" }, cards.filter((_, i) => i % 2)),
    h("div", { className: "deck" }, lanes(u.log, titles),
      h("section", { className: "hud feed" }, h("header", {}, h("h3", {}, u.live.length || wait.length ? "现在" : "最近派活"), h("span", { className: "small soft" }, u.live.length ? `${u.live.length} 步进行中` : "")), h("div", { className: "log" },
        u.live.map((x) => h("button", { className: `entry ${x.body}`, onclick: () => open(x.run) }, h("i", { className: "mark busy" }), h("span", { className: "grow" }, `${NAMES[x.body] || "准备中"} ${x.step}`), h("small", {}, span(Date.now() / 1000 - x.started)))),
        wait.map((r) => h("button", { className: "entry", onclick: () => open(r.id) }, h("i", { className: "mark" }), h("span", { className: "grow" }, r.title), h("small", { className: "warn" }, r.status === "ready" ? "等你处理" : "等你确认"))),
        u.log.slice(0, 40).map((x) => h("button", { className: `entry ${x.body}`, disabled: !titles[x.run], title: titles[x.run] || "", onclick: () => open(x.run) }, h("i", { className: "dot" }), h("span", { className: "grow" }, `${NAMES[x.body]} ${ROLES[x.role] || x.role}`, x.status !== "ok" && h("span", { className: "bad" }, ` ${FAILED[x.status] || "出错"}`)), h("small", {}, `${x.seconds < 10 ? x.seconds.toFixed(1) : Math.round(x.seconds)} 秒`), h("small", {}, day(x.at)))))))));
  document.querySelector(".log").scrollTop = scroll;
  drawPanel();
  paintSky ||= sky(skyCanvas, { full: true });
  paintSky({ bodies: all, live: u.live, says });
}
let before = "#/new";
function leavePanel() { go(before); }
// 面板从按钮的位置圆形扩散开，关闭时再收回去。
async function sweep(kind, change) {
  const root = document.documentElement, [x, y] = reveal || [40, 160];
  if (!document.startViewTransition || matchMedia("(prefers-reduced-motion: reduce)").matches) return change();
  root.style.setProperty("--rx", `${x}px`); root.style.setProperty("--ry", `${y}px`);
  root.style.setProperty("--rr", `${Math.ceil(Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y)))}px`);
  root.classList.add(kind);
  const move = document.startViewTransition(change);
  try { await move.updateCallbackDone; await move.finished; } catch { /* 动画被打断没关系，页面已经换好 */ } finally { root.classList.remove(kind); }
}
function settingsPage() {
  const cfg = structuredClone(S.config), f = cfg.workflow;
  const txt = (o, k, label, hint = "") => h("label", { className: "field" }, h("span", {}, label), h("input", { type: "text", value: o[k], placeholder: hint, oninput: (e) => (o[k] = e.target.value.trim()) }));
  const num = (o, k, label) => h("label", { className: "field" }, h("span", {}, label), h("input", { type: "number", min: 0, value: o[k], oninput: (e) => (o[k] = e.target.valueAsNumber) }));
  const tick = (o, k, label) => h("label", { className: "check" }, h("input", { type: "checkbox", checked: o[k], onchange: (e) => (o[k] = e.target.checked) }), label);
  const roles = { plan: "规划", build: "动手", review: "替补审查", synth: "综合", scout: "侦察" };
  const chain = (k) => h("label", { className: "field" }, h("span", {}, roles[k]), h("select", { onchange: (e) => (cfg.roles[k] = e.target.value.split(",")) }, [...new Set([cfg.roles[k].join(","), "claude,gemini,gpt", "claude,gpt,gemini", "gemini,claude,gpt", "gemini,gpt,claude", "gpt,claude,gemini", "gpt,gemini,claude", "gemini", "claude", "gpt"])].map((v) => h("option", { value: v }, v.split(",").map((x) => NAMES[x]).join(" → ")))));
  page("设置", "", S.bodies.map((b) => { const c = cfg.bodies[b.id]; return h("section", { className: `card ${b.id}` }, h("div", { className: "row" }, h("i", { className: "dot" }), h("h3", { className: "grow" }, b.label), tick(c, "enabled", "启用")),
    h("div", { className: "two" }, txt(c, "model", "默认模型", "留空用命令行自己的默认"), bySlug(b.id) ? h("p", { className: "small soft", style: "align-self:end" }, "它的思考强度写在模型名末尾，例如 -medium。") : txt(c, "effort", "默认思考强度", "low、medium、high、xhigh、max"),
      num(c, "cap_5h", "5 小时最多调用几次（0 为不限）"), num(c, "reserve_pct", "额度低于百分之几就不再派活")),
    b.id === "claude" && h("div", {}, tick(c, "allow_commands", "允许主笔自己运行命令（Claude Code 的 auto 模式）")),
    h("details", { className: "adv" }, h("summary", {}, "高级"), h("div", { className: "two", style: "margin-top:8px" }, txt(c, "bin", "程序路径", "留空自动查找"), txt(c, "saver_model", "轻量型号（简单任务和省额时用）", "留空则只降低思考强度"), num(c, "idle_timeout_s", "多少秒没动静就换人")))); }),
    h("section", { className: "card" }, h("h3", {}, "协作开发"), h("div", {}, h("p", { className: "small soft" }, "固定审查席。GPT 查逻辑和边界，Gemini 通读项目查遗漏，Claude 用全新会话看整体。缺席的由其他家按同样的重点补上。"), S.bodies.map((b) => h("label", { className: "check" }, h("input", { type: "checkbox", checked: f.review_panel.includes(b.id), onchange: (e) => (f.review_panel = S.bodies.map((x) => x.id).filter((id) => (id === b.id ? e.target.checked : f.review_panel.includes(id)))) }), b.label))),
      h("div", {}, h("p", { className: "small soft" }, "出方案的两家。各写一版，再由主笔合并并标出分歧；对话里选的主笔总会参与。"), S.bodies.map((b) => h("label", { className: "check" }, h("input", { type: "checkbox", checked: f.planners.includes(b.id), onchange: (e) => (f.planners = S.bodies.map((x) => x.id).filter((id) => (id === b.id ? e.target.checked : f.planners.includes(id)))) }), b.label))),
      h("p", { className: "small soft" }, "各步骤按顺序找人，前一个不可用就换下一个。对话里选的主笔总是排最前。"), h("div", { className: "two" }, Object.keys(roles).map(chain)), h("div", {}, tick(f, "approve_plan", "动手前先让我看计划"), tick(f, "auto_light", "简单的任务自动用轻量模型"), tick(f, "use_scout", "请 Gemini 先侦察"), tick(f, "dual_plan", "两家各出一版方案")), h("div", { className: "two" }, num(f, "max_rounds", "审查不过时最多返工几轮"), num(f, "step_timeout_s", "单步最长多少秒"))),
    h("section", { className: "card" }, tick(cfg.saver, "on", "省额规则：额度不多时自动省着用"), h("div", { className: "two" }, num(cfg.saver, "low_pct", "剩余低于百分之几开始省"), num(cfg.saver, "ask_pct", "剩余低于百分之几先问我"), num(cfg.saver, "task_pct", "一个任务用掉百分之几就问我（0 为不问）")),
      h("p", { className: "small soft" }, "开始省：只出一版方案、跳过侦察、少一席审查，回答和综合换成省的型号，活优先派给额度多的一家。先问我：协作开发和会审会停下来等你点“继续”。你点名的模型不会被换掉。查不到剩余额度时按正常处理。")),
    h("section", { className: "card" }, tick(f, "screenshots", "改动涉及网页时自动截图，交给 Gemini 看图审查"), h("p", { className: "small soft" }, "用系统自带的 Edge 在后台打开页面，截电脑和手机两种尺寸。")),
    h("section", { className: "card" }, h("div", { className: "row" }, h("h3", {}, "更新"), h("span", { className: "grow small soft", role: "status" }, !S.update.enabled ? `${S.version}，从源码运行，不检查更新` : S.update.latest ? `现在是 ${S.version}，有新版 ${S.update.latest}` : S.update.error || (S.update.checked_at ? `${S.version}，已是最新版` : S.version)),
      S.update.enabled && h("button", { onclick: act(async (e) => { const b = e.currentTarget; b.disabled = true; b.textContent = "正在检查……"; S = await api("update/check", {}); side(); settingsPage(); }) }, "检查更新")), tick(cfg, "update_check", "自动检查更新"), h("p", { className: "small soft" }, "每 6 小时到 GitHub 看一次有没有新版本，下载和安装都要你点了才做。换版本后第一次启动会先备份对话和设置。")),
    h("section", { className: "card" }, tick(cfg, "pass_api_keys", "把环境变量里的 API key 传给命令行"), h("p", { className: "small soft" }, "默认不传，避免绕过订阅按量计费。")),
    h("div", { className: "row", style: "margin-top:16px" }, h("button", { className: "primary", onclick: act(async () => { const { projects, ...rest } = cfg; for (const b of Object.values(rest.bodies)) delete b.command; S = await api("config", rest); store("picks", {}); side(); toast("已保存"); }) }, "保存")));
}

// —— 导航与同步 ——
async function render() {
  closeMenu();
  const [, p = "new", id] = location.hash.split("/"), was = route.page;
  if (was === "new" && p !== "new") freshFolder = ""; // 离开新建页就忘掉，下次仍是不选
  route = { page: p === "c" ? "chat" : p, id };
  const cock = p === "usage", swap = (fn) => () => { document.body.classList.toggle("cockpit", cock); return fn(); };
  if (cock) {
    const u = await api("usage"); // 先取好数据，扩散时画面就是完整的
    if (route.page !== "usage") return;
    run = null;
    const show = swap(() => { side(); return usagePage(u); });
    return was === "usage" ? show() : sweep("sweep-in", show);
  }
  before = location.hash || "#/new";
  if (route.page === "chat") {
    let next;
    try { next = await api("runs/" + id); } catch (err) { toast(err.message); return go("#/new"); }
    if (route.id !== id) return;
    run = next;
  } else run = null;
  const show = swap(() => { side(); return run ? chatPage() : (({ library: libraryPage, models: pluginsPage, setup: setupPage, settings: settingsPage })[route.page] || newPage)(); });
  return was === "usage" ? sweep("sweep-out", show) : show();
}
addEventListener("hashchange", act(render));
addEventListener("keydown", (e) => {
  if (!(e.ctrlKey || e.metaKey)) return;
  if (e.key === "k") { e.preventDefault(); if (!document.querySelector("dialog")) find(); }
  if (e.key === "j") { e.preventDefault(); go("#/new"); }
});
addEventListener("keydown", (e) => { if (e.key === "Escape" && route.page === "usage" && !document.querySelector("dialog, .menu")) leavePanel(); });
async function sync() {
  for (;;) {
    try {
      const next = await api("changes?since=" + S.rev), moved = next.rev !== S.rev;
      S = next;
      if (!moved) continue;
      side();
      if (route.page === "chat" && run) {
        const brief = S.runs.find((r) => r.id === route.id);
        if (brief && brief.rev !== seen) {
          const fresh = await api("runs/" + route.id);
          if (route.id === fresh.id && run) { run = fresh; drawChat(); }
        } else drawLines();
      } else if (route.page === "setup") setupPage(); else if (route.page === "usage") { if (!document.querySelector(".menu")) await usagePage(); } else if (route.page === "new") { drawLines(); dock.draw(); drawHome(); }
      await new Promise((r) => setTimeout(r, 150));
    } catch (err) {
      if (err.status === 403) return location.reload();
      $("account").textContent = "和本机服务断开了，正在重连……";
      await new Promise((r) => setTimeout(r, 2000));
    }
  }
}
S = await api("state");
theme();
booted = true;
document.body.classList.toggle("folded", !!localStorage.folded || innerWidth < 760);
if (!S.demo && !localStorage.setupDone && !S.setup.every(toolReady)) location.hash = "#/setup";
await render();
sync();
