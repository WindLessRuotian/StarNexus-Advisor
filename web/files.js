// 右侧栏的“文件”页：上面是文件树，下面是查看器。
import { h, icon, iconButton, toast, act } from "/ui.js";

const opened = new Map(); // 每个文件夹各自记住展开了哪些
const MODE = { auto: "排版", source: "源码", exact: "原样" };
const size = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : n >= 1e3 ? `${Math.round(n / 1e3)} KB` : `${n} B`);

export function filesPanel({ api, dark, quote }) {
  const treeBox = h("div", { className: "tree", role: "tree", "aria-label": "文件树" }), view = h("div", { className: "viewer", hidden: true });
  const el = h("div", { className: "body filepane" }, treeBox, view);
  let place = null, viewing = null, turn = 0, drawn = "";

  const row = (depth, ic, name, props, extra) => h("button", { className: "trow", role: "treeitem", style: `padding-left:${8 + depth * 15}px`, title: name, ...props }, ic, h("span", { className: "grow" }, name), extra);
  async function level(path, depth) {
    const { items } = await api(`tree?scope=${encodeURIComponent(place.scope)}&path=${encodeURIComponent(path)}`);
    const open = opened.get(place.scope) || opened.set(place.scope, new Set()).get(place.scope);
    const parts = await Promise.all(items.map(async (x) => {
      const full = path ? `${path}/${x.name}` : x.name, on = viewing?.scope === place.scope && viewing.path === full;
      if (!x.dir) return [row(depth, icon("file", 14), x.name, { "aria-current": on ? "true" : null, className: `trow${place.changed.has(full) ? " changed" : ""}`, onclick: () => show(place.scope, full) }, h("small", {}, size(x.size)))];
      const is = open.has(full);
      return [row(depth, icon(is ? "down" : "right", 14), x.name, { "aria-expanded": String(is), onclick: () => { is ? open.delete(full) : open.add(full); drawTree(true); } }), ...(is ? await level(full, depth + 1).catch(() => []) : [])];
    }));
    if (!items.length && !depth) return [h("p", { className: "soft small", style: "padding:8px" }, "这个文件夹是空的。")];
    return parts.flat();
  }
  async function drawTree(force) {
    const key = JSON.stringify([place?.scope, place?.stamp, place?.files.map((f) => f.path), viewing?.scope, viewing?.path]);
    if (!force && key === drawn) return;
    drawn = key;
    const mine = ++turn, top = treeBox.scrollTop;
    const extra = place.files.length ? [h("p", { className: "small soft tcap" }, "对话里的附件"), ...place.files.map((f) => row(0, icon("file", 14), f.name, { "aria-current": viewing?.path === f.path ? "true" : null, onclick: () => show("file", f.path) }))] : [];
    let rows = [];
    if (place.scope) {
      try { rows = await level("", 0); } catch (err) { rows = [h("p", { className: "soft small", style: "padding:8px" }, err.message)]; }
      rows.unshift(h("div", { className: "tcap small soft row", title: place.label }, h("span", { className: "grow" }, place.label.split(/[\\/]/).filter(Boolean).pop() + (place.copy ? "（副本，还没应用）" : "")), iconButton("reload", "刷新文件树", () => drawTree(true))));
    }
    if (mine !== turn) return;
    treeBox.replaceChildren(...rows, ...extra, ...(rows.length || extra.length ? [] : [h("p", { className: "soft small", style: "padding:8px" }, "这个对话没有选文件夹，也没有附件。")]));
    treeBox.scrollTop = top;
  }

  function table(sheets) {
    const box = h("div", { className: "sheet" }), tabs = h("div", { className: "row tabs" });
    const pick = (i) => {
      const s = sheets[i], wide = Math.min(80, Math.max(1, ...s.rows.map((r) => r.length)));
      [...tabs.children].forEach((b, n) => b.setAttribute("aria-selected", String(n === i)));
      box.replaceChildren(h("table", {}, s.rows.map((r, n) => h("tr", {}, h("th", {}, String(n + 1)), Array.from({ length: wide }, (_, c) => h("td", {}, r[c] ?? ""))))), s.more ? h("p", { className: "soft small" }, "只显示了前 1000 行。") : "");
    };
    if (sheets.length > 1) tabs.append(...sheets.map((s, i) => h("button", { role: "tab", onclick: () => pick(i) }, s.name)));
    if (sheets.length) pick(0);
    return [tabs, box];
  }
  async function show(scope, path, how = "auto") {
    viewing = { scope, path, how };
    const me = viewing, slow = /\.(docx?|wps|pptx?|dps|xls|et)$/i.test(path) && (how === "exact" || !/\.docx$/i.test(path));
    view.hidden = false;
    view.replaceChildren(h("p", { className: "soft", style: "padding:16px" }, slow ? "正在用 WPS 转换，第一次要十几秒，之后就快了……" : "正在打开……"));
    if (place) drawTree();
    const at = `scope=${encodeURIComponent(scope)}&path=${encodeURIComponent(path)}`;
    let got;
    try { got = await api(`view?${at}&how=${how}&dark=${dark() ? 1 : 0}`); } catch (err) { got = { kind: "none", name: path.split(/[\\/]/).pop(), modes: how === "exact" ? ["auto", "exact"] : [], note: err.message }; }
    if (viewing !== me) return;
    const frame = (props) => h("iframe", { title: got.name, ...props });
    const body = got.kind === "pdf" ? frame({ src: got.url + "#navpanes=0&view=FitH" })
      : got.kind === "html" ? (() => { const f = frame({}); f.setAttribute("sandbox", "allow-same-origin allow-popups"); f.src = got.url; return f; })()
        : got.kind === "image" ? h("div", { className: "pic" }, h("img", { src: got.url, alt: got.name, title: "点一下切换原始大小", onclick: (e) => e.target.classList.toggle("full") }))
          : got.kind === "media" ? h("video", { src: got.url, controls: true })
            : got.kind === "table" ? table(got.sheets) : h("p", { className: "soft", style: "padding:16px" }, got.note);
    const page = /\.html?$/i.test(path) && scope.startsWith("run:");
    view.replaceChildren(h("div", { className: "vbar row" }, h("span", { className: "grow", title: path }, got.name),
      got.modes.map((m) => h("button", { "aria-pressed": String(m === how), onclick: () => show(scope, path, m) }, m === "auto" && got.kind === "table" ? "表格" : MODE[m])),
      page && h("button", { onclick: () => dispatchEvent(new CustomEvent("preview", { detail: path })) }, "看网页"),
      scope !== "file" && iconButton("chat", "把文件名写进输入框", () => quote(path)),
      iconButton("out", "用系统程序打开", act(() => api("open-file", { scope, path }))),
      iconButton("close", "关闭文件", () => { viewing = null; view.hidden = true; view.replaceChildren(); if (place) drawTree(); })),
    got.kind !== "none" && got.note && h("p", { className: "small warn", style: "padding:2px 10px" }, got.note), h("div", { className: "vbody" }, body));
  }
  return {
    el, show,
    get viewing() { return viewing; },
    clear() { viewing = null; view.hidden = true; view.replaceChildren(); },
    draw(next) { place = next; treeBox.hidden = !next.scope && !next.files.length && !!viewing; drawTree().catch((e) => toast(e.message)); },
    recolor() { if (viewing) show(viewing.scope, viewing.path, viewing.how); },
  };
}
