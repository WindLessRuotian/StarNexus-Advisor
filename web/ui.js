// 通用小件：建节点、图标、菜单、对话框、提示、Markdown。

export const $ = (id) => document.getElementById(id);

export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el) el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(9).filter((x) => x != null && x !== false));
  return el;
}

const PATHS = {
  menu: "M4 7h16M4 12h16M4 17h10", sidebar: "M4 5h16v14H4zM9.5 5v14", back: "M14.5 6 8.5 12l6 6", forward: "M9.5 6l6 6-6 6",
  chat: "M5 6h14v10h-8l-4 3.5V16H5z", code: "M9 7l-5 5 5 5M15 7l5 5-5 5", plus: "M12 5v14M5 12h14", search: "M11 5a6 6 0 1 0 0 12 6 6 0 0 0 0-12zM15.5 15.5 20 20",
  library: "M5 5h4v14H5zM10.5 5h4v14h-4zM16 6l3.5-.8L22 18l-3.5.8z", plug: "M9 4v5M15 4v5M6.5 9h11v3a5.5 5.5 0 0 1-11 0zM12 17.5V21", more: "M6 12h.01M12 12h.01M18 12h.01",
  down: "M7 10l5 5 5-5", right: "M10 7l5 5-5 5", share: "M12 15V4M8 8l4-4 4 4M5 13v6h14v-6", outline: "M9 7h11M9 12h11M9 17h11M4.5 7h.01M4.5 12h.01M4.5 17h.01",
  mic: "M12 4a2.5 2.5 0 0 0-2.5 2.5v5a2.5 2.5 0 0 0 5 0v-5A2.5 2.5 0 0 0 12 4zM6.5 11.5a5.5 5.5 0 0 0 11 0M12 17v3", up: "M12 19V5M6 11l6-6 6 6", stop: "M8 8h8v8H8z",
  globe: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM4 12h16M12 4c3 2.5 3 13.5 0 16M12 4c-3 2.5-3 13.5 0 16", reload: "M19 12a7 7 0 1 1-2.2-5.1M19 4v4h-4", out: "M13 5h6v6M19 5l-8 8M17 14v5H5V7h5", phone: "M8 3h8v18H8zM11 18h2",
  gauge: "M4.5 17a8.5 8.5 0 1 1 15 0M12 14l4-5M12 14h.01",
  spark: "M12 4l2 6 6 2-6 2-2 6-2-6-6-2 6-2z",
  folder: "M4 6h6l2 2.5h8V18H4z", close: "M7 7l10 10M17 7 7 17", check: "M5 12.5l4.5 4.5L19 7.5", file: "M7 4h7l4 4v12H7zM14 4v4h4", copy: "M9 9h10v11H9zM15 9V4H5v11h4",
};
export function icon(name, size = 18) {
  const el = document.createElement("span");
  el.className = "icon";
  const width = ["more", "outline"].includes(name) ? 2 : 1.6;
  el.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="${name === "stop" ? "currentColor" : "none"}" stroke="currentColor" stroke-width="${width}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${PATHS[name]}"/></svg>`;
  return el;
}
export const iconButton = (name, label, onclick, props = {}) => h("button", { className: "ib", title: label, "aria-label": label, onclick, ...props }, icon(name));

// 可拖动的分隔条。双击恢复默认，也能用左右方向键调。
export function grip(el, { label, get, set, reset, sign }) {
  Object.assign(el, { tabIndex: 0 });
  for (const [k, v] of Object.entries({ role: "separator", "aria-orientation": "vertical", "aria-label": label, title: `${label}，双击恢复默认` })) el.setAttribute(k, v);
  el.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    e.preventDefault();
    el.setPointerCapture(e.pointerId);
    const from = e.clientX, start = get();
    const move = (m) => set(start + (m.clientX - from) * sign);
    const end = () => { el.removeEventListener("pointermove", move); document.body.classList.remove("dragging"); };
    document.body.classList.add("dragging"); // 拖动时让网页预览不抢鼠标
    el.addEventListener("pointermove", move);
    el.addEventListener("lostpointercapture", end, { once: true });
  });
  el.addEventListener("dblclick", reset);
  el.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: -24, ArrowRight: 24 }[e.key];
    if (step) { e.preventDefault(); set(get() + step * sign); }
  });
}

let toastTimer;
export function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), Math.min(12000, 3000 + text.length * 60));
}
// 按钮执行期间禁用，出错时把原因告诉用户。
export const act = (fn) => async (ev) => {
  // 只禁用按钮；输入框一旦禁用就会丢焦点。
  const btn = ev?.currentTarget instanceof HTMLButtonElement ? ev.currentTarget : null;
  if (btn) btn.disabled = true;
  try { return await fn(ev); } catch (err) { toast(err.message); } finally { if (btn) btn.disabled = false; }
};

// 弹出菜单。items：{label, hint, icon, checked, danger, run}，字符串是小标题，null 是分隔线。
let openMenu = null;
export function closeMenu() { openMenu?.close(); }
export function menu(anchor, items, { up = false, align = "left", wide = false } = {}) {
  const again = openMenu?.anchor === anchor;
  closeMenu();
  if (again) return;
  const box = h("div", { className: `menu${wide ? " wide" : ""}`, role: "menu" }, items.filter((x) => x !== false).map((it) =>
    it === null ? h("hr") : typeof it === "string" ? h("p", {}, it) : it instanceof Node ? it : h("button", {
      role: it.checked === undefined ? "menuitem" : "menuitemradio", "aria-checked": it.checked === undefined ? null : String(!!it.checked),
      className: it.danger ? "danger" : "", disabled: !!it.disabled, onclick: act(async () => { if (!it.stay) closeMenu(); await it.run?.(); }),
    }, it.icon && icon(it.icon, 16), h("span", { className: "grow" }, it.label, it.hint && h("small", {}, it.hint)), it.checked && icon("check", 16))));
  document.body.append(box);
  const r = anchor.getBoundingClientRect(), w = box.offsetWidth, tall = box.offsetHeight;
  box.style.left = `${Math.max(8, Math.min(align === "right" ? r.right - w : r.left, innerWidth - w - 8))}px`;
  const top = up || r.bottom + tall + 8 > innerHeight ? r.top - tall - 6 : r.bottom + 6;
  box.style.top = `${Math.max(8, top)}px`;
  const outside = (e) => { if (!box.contains(e.target) && !anchor.contains(e.target)) closeMenu(); };
  const keys = (e) => {
    const all = [...box.querySelectorAll("button:not(:disabled)")], at = all.indexOf(document.activeElement);
    if (e.key === "Escape") { closeMenu(); anchor.focus(); }
    else if (e.key === "ArrowDown") all[(at + 1) % all.length]?.focus();
    else if (e.key === "ArrowUp") all[(at - 1 + all.length) % all.length]?.focus();
    else return;
    e.preventDefault();
  };
  document.addEventListener("pointerdown", outside, true);
  document.addEventListener("keydown", keys, true);
  openMenu = { anchor, close() { box.remove(); openMenu = null; document.removeEventListener("pointerdown", outside, true); document.removeEventListener("keydown", keys, true); } };
  (box.querySelector("[aria-checked=true]") || box.querySelector("button"))?.focus({ preventScroll: true });
}

// 模态框。返回填写的值；取消返回 null。
export function ask({ title, text, fields = [], ok = "确定", danger = false }) {
  return new Promise((done) => {
    const inputs = fields.map((f) => h(f.rows ? "textarea" : "input", { value: f.value || "", placeholder: f.hint || "", rows: f.rows || null, "aria-label": f.label, ...(f.secret && { type: "password", autocomplete: "off", spellcheck: false }) }));
    const box = h("dialog", { className: "dialog", onclose: () => { box.remove(); done(box.returnValue === "ok" ? (fields.length ? inputs.map((i) => i.value) : true) : null); } },
      h("form", { method: "dialog" }, h("h2", {}, title), text && h("p", {}, text),
        fields.map((f, i) => h("label", { className: "field" }, h("span", {}, f.label), inputs[i])),
        h("div", { className: "row end" }, h("button", { value: "cancel", formNoValidate: true, type: "button", onclick: () => box.close("cancel") }, "取消"),
          h("button", { value: "ok", className: danger ? "primary danger" : "primary" }, ok))));
    document.body.append(box);
    box.showModal();
    inputs[0]?.select?.();
  });
}

function inline(text) {
  return text.split(/(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\([^)\s]+\))/).map((p) => {
    if (p.startsWith("`") && p.length > 2) return h("code", {}, p.slice(1, -1));
    if (p.startsWith("**") && p.length > 4) return h("b", {}, inline(p.slice(2, -2)));
    const link = p.match(/^\[([^\]]+)\]\((.+)\)$/);
    if (!link) return p;
    // 模型常用本地路径链接到网页文件，点开就在内置浏览器里看。
    if (/\.html?$/i.test(link[2]) && !/^https?:/.test(link[2])) return h("button", { className: "linky", title: link[2], onclick: () => dispatchEvent(new CustomEvent("preview", { detail: link[2] })) }, link[1]);
    return /^https?:\/\//.test(link[2]) ? h("a", { href: link[2], onclick: (e) => { e.preventDefault(); dispatchEvent(new CustomEvent("preview", { detail: link[2] })); } }, link[1]) : h("button", { className: "linky", title: link[2], onclick: () => { let p = link[2].split("#")[0]; try { p = decodeURIComponent(p); } catch {} dispatchEvent(new CustomEvent("view-file", { detail: p })); } }, link[1]);
  });
}
// 够用的 Markdown：只生成固定几种节点，内容全部按纯文本放入。
export function md(text) {
  const box = h("div", { className: "md" });
  let list = null, code = null, para = null, table = null;
  for (const line of (text || "").split("\n")) {
    if (/^\s*```/.test(line)) { code = code ? null : box.appendChild(h("pre")); list = para = table = null; continue; }
    if (code) { code.append(line + "\n"); continue; }
    if (/^\s*\|.*\|\s*$/.test(line)) {
      const cells = line.trim().slice(1, -1).split("|").map((c) => c.trim());
      if (cells.every((c) => /^:?-+:?$/.test(c))) continue;
      const first = !table;
      if (first) table = box.appendChild(h("table"));
      table.append(h("tr", {}, cells.map((c) => h(first ? "th" : "td", {}, inline(c)))));
      list = para = null;
      continue;
    }
    table = null;
    const head = line.match(/^#{1,6}\s+(.*)/), item = line.match(/^(\s*)(?:[-*]|(\d+)[.)])\s+(.*)/);
    if (head) { box.append(h("h3", {}, inline(head[1]))); list = para = null; }
    else if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) { box.append(h("hr")); list = para = null; }
    else if (item) {
      const kind = item[2] ? "OL" : "UL";
      if (item[1].length >= 2 && list?.lastElementChild) {
        const last = list.lastElementChild;
        const sub = last.lastElementChild?.tagName === kind ? last.lastElementChild : last.appendChild(h(kind.toLowerCase()));
        sub.append(h("li", {}, inline(item[3])));
      } else {
        if (list?.tagName !== kind) list = box.appendChild(h(kind.toLowerCase(), item[2] ? { start: +item[2] } : {}));
        list.append(h("li", {}, inline(item[3])));
      }
      para = null;
    } else if (!line.trim()) para = null;
    else if (para) para.append(h("br"), ...inline(line).flat());
    else { para = box.appendChild(h("p", {}, inline(line))); list = null; }
  }
  return box;
}
export { inline };
