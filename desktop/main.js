// 星枢的桌面外壳。界面和逻辑都在本机服务里，这里只管窗口和右侧栏的真浏览器。
//
// 右侧栏会打开任意网站，所以两边必须隔开：
// - 外部网页用单独的会话，没有 Node、没有预加载脚本，也请求不到星枢的服务；
// - 星枢自己的页面不允许跳到别处，只暴露一个改标题栏颜色的小接口。
"use strict";
const { app, BrowserWindow, Menu, dialog, ipcMain, nativeTheme, screen, session, shell } = require("electron");
const fs = require("node:fs");
const { spawn } = require("node:child_process");
const path = require("node:path");

const arg = (name) => process.argv.find((a) => a.startsWith(`--${name}=`))?.slice(name.length + 3);
// 源码运行时由 Python 拉起并带上 --url；安装版反过来，由这里拉起后台。
const pack = app.isPackaged ? require("./package.json") : {}, advisor = pack.edition === "advisor", title = advisor ? "星枢 · 顾问版" : "星枢";
const demo = app.isPackaged && process.argv.includes("--demo");
const home = new URL(app.isPackaged ? `http://127.0.0.1:${demo ? 8788 : advisor ? 8789 : 8787}/` : arg("url") || "http://127.0.0.1:8777/");
const own = process.env.TRIBODY_HOME || path.join(process.env.LOCALAPPDATA || "", advisor ? "StarNexus-Advisor" : "StarNexus");
if (home.protocol !== "http:" || home.hostname !== "127.0.0.1") throw new Error("只能打开本机的星枢服务");
if (app.isPackaged) app.setPath("userData", path.join(own, demo ? "data-demo" : advisor ? "data-advisor" : "data", "app"));
else if (arg("data")) app.setPath("userData", path.resolve(arg("data")));
app.setName(title);
app.setAppUserModelId(app.isPackaged ? (advisor ? "local.starnexus.advisor" : "local.starnexus") : "local.tribody.desktop");

async function health() {
  try {
    const info = await (await fetch(new URL("health", home), { signal: AbortSignal.timeout(2000) })).json();
    return info.app === "tribody" ? info : null;
  } catch { return null; }
}
const pause = (ms) => new Promise((r) => setTimeout(r, ms));
/** 后台不在就拉起来。关掉窗口后它会把没做完的任务做完再退出，所以这里不杀它。 */
async function backend() {
  let up = await health();
  // 刚升级完时旧版后台可能还没退，等它走。
  for (let i = 0; up && up.version !== app.getVersion() && i < 60; i++) { await pause(1000); up = await health(); }
  if (up) return;
  const exe = path.join(process.resourcesPath, "backend", "starnexus-server.exe");
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => !/^(ELECTRON_|CLAUDE_CODE_|NODE_OPTIONS)/.test(k)));
  let failed = "";
  const child = spawn(exe, ["host", "--port", home.port, ...(demo ? ["--demo"] : [])], { detached: true, stdio: "ignore", windowsHide: true, env });
  child.on("error", (err) => (failed = err.message));
  child.on("exit", (code) => (failed = `后台退出了，退出码 ${code}`));
  child.unref();
  for (let i = 0; i < 160 && !failed; i++) { if (await health()) return; await pause(250); }
  throw new Error(failed || "后台 40 秒没有响应");
}

const WEB = "persist:web"; // 外部网站，登录状态会保留
const PREVIEW = "preview"; // 项目里的网页，用完即丢
const isWeb = (url) => /^https?:\/\//i.test(url);
let win = null;

function lockDown(ses) {
  const mine = [`http://127.0.0.1:${home.port}/*`, `http://localhost:${home.port}/*`, `ws://127.0.0.1:${home.port}/*`, `ws://localhost:${home.port}/*`];
  ses.webRequest.onBeforeRequest({ urls: mine }, (_, done) => done({ cancel: true }));
  // 摄像头、麦克风、定位、通知等一律不给；需要时用系统浏览器。
  const fine = new Set(["fullscreen", "pointerLock", "clipboard-sanitized-write"]);
  ses.setPermissionRequestHandler((_, name, done) => done(fine.has(name)));
  ses.setPermissionCheckHandler((_, name) => fine.has(name));
}

app.on("web-contents-created", (_, page) => {
  // 只有星枢自己的页面能放浏览器，而且只能是下面这种最受限的配置。
  page.on("will-attach-webview", (event, prefs, params) => {
    delete prefs.preload;
    Object.assign(prefs, { nodeIntegration: false, nodeIntegrationInSubFrames: false, contextIsolation: true, sandbox: true, webSecurity: true, allowRunningInsecureContent: false, webviewTag: false });
    if (page !== win?.webContents || !isWeb(params.src) || ![WEB, PREVIEW].includes(params.partition)) event.preventDefault();
  });
  const guest = () => page.getType() === "webview" || page !== win?.webContents;
  page.on("will-navigate", (event) => {
    if (guest() ? !isWeb(event.url) : new URL(event.url).origin !== home.origin) event.preventDefault();
  });
  page.setWindowOpenHandler(({ url, disposition }) => {
    if (!guest()) {
      if (isWeb(url)) shell.openExternal(url);
      return { action: "deny" };
    }
    if (!isWeb(url) && url !== "about:blank") return { action: "deny" };
    // 真正的弹窗（多半是第三方登录）给一个小窗口；普通的“新标签页打开”就在原处打开。
    if (disposition === "new-window") return { action: "allow", overrideBrowserWindowOptions: { parent: win, width: 520, height: 680, autoHideMenuBar: true } };
    if (isWeb(url)) page.loadURL(url).catch(() => {});
    return { action: "deny" };
  });
});

const boundsFile = () => path.join(app.getPath("userData"), "bounds.json");
function savedBounds() {
  try {
    const b = JSON.parse(fs.readFileSync(boundsFile(), "utf8")), area = screen.getDisplayMatching(b).workArea;
    // 上次用的显示器可能已经拔掉，露不出标题栏就不用旧位置。
    const seen = b.x < area.x + area.width - 80 && b.x + b.width > area.x + 80 && b.y >= area.y - 10 && b.y < area.y + area.height - 60;
    return seen && b.width >= 640 && b.height >= 480 ? b : null;
  } catch { return null; }
}

function open() {
  const last = savedBounds();
  win = new BrowserWindow({
    width: 1360, height: 880, ...last, minWidth: 720, minHeight: 520, title, icon: path.join(__dirname, "icon.png"), show: false,
    autoHideMenuBar: true, backgroundColor: nativeTheme.shouldUseDarkColors ? "#0a0e16" : "#f6f8fb",
    webPreferences: { preload: path.join(__dirname, "preload.js"), webviewTag: true, contextIsolation: true, sandbox: true, nodeIntegration: false, spellcheck: false, plugins: true }, // plugins：显示 PDF 用
  });
  if (last?.max) win.maximize();
  win.once("ready-to-show", () => win.show());
  win.on("close", () => { try { fs.writeFileSync(boundsFile(), JSON.stringify({ ...win.getNormalBounds(), max: win.isMaximized() })); } catch {} });
  win.on("closed", () => { win = null; app.quit(); });
  win.loadURL(home.href);
}

if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on("second-instance", () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
  app.whenReady().then(async () => {
    if (app.isPackaged) {
      try { await backend(); } catch (err) { dialog.showErrorBox("星枢打不开", `${err.message}。\n可以重新安装试试；如果被安全软件拦下，请放行后再打开。`); return app.quit(); }
    }
    [WEB, PREVIEW].forEach((name) => lockDown(session.fromPartition(name)));
    const own = new Set(["clipboard-sanitized-write", "fullscreen"]);
    session.defaultSession.setPermissionRequestHandler((_, name, done) => done(own.has(name)));
    session.defaultSession.setPermissionCheckHandler((_, name) => own.has(name));
    // 菜单栏平时不显示，留着是为了快捷键：撤销、复制、缩放、全屏。
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      { label: "编辑", submenu: [{ role: "undo", label: "撤销" }, { role: "redo", label: "重做" }, { type: "separator" }, { role: "cut", label: "剪切" }, { role: "copy", label: "复制" }, { role: "paste", label: "粘贴" }, { role: "selectAll", label: "全选" }] },
      { label: "显示", submenu: [{ role: "zoomIn", label: "放大", accelerator: "CmdOrCtrl+=" }, { role: "zoomOut", label: "缩小" }, { role: "resetZoom", label: "实际大小" }, { type: "separator" }, { role: "togglefullscreen", label: "全屏" }, { role: "reload", label: "重新载入界面" }] }]));
    ipcMain.on("theme", (event, name) => { if (event.sender === win?.webContents && ["system", "light", "dark"].includes(name)) nativeTheme.themeSource = name; });
    open();
  });
  app.on("window-all-closed", () => app.quit());
}
