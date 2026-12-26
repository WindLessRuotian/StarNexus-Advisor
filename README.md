# 星枢 · 顾问版

> **这个版本已经并入主版本，这个仓库不再更新。**
>
> 从 0.7.4 起，[星枢](https://github.com/WindLessRuotian/StarNexus) 会自动判断：没有 Claude 订阅（没装或没登录）而 Gemini 能用时，就借 Gemini 自带的那份 Claude 额度，按这里说的顾问策略分工；也可以在它的“配置”里手动选。请到[主仓库的 Releases](https://github.com/WindLessRuotian/StarNexus/releases) 下载新版。
>
> 已经装了顾问版的：它还能照常用，但不会再收到更新。它的对话和设置在 `%LOCALAPPDATA%\StarNexus-Advisor`，主版本不读也不删，两边的数据不互通。
Gemini 做中枢，GPT 写代码，Claude 只在关键处当顾问（用反重力自带的 Claude 额度），DeepSeek 判断意图。策略参考 [TriBody-Agents](https://github.com/AFangTeam/TriBody-Agents)。

Claude、GPT、Gemini 分工做事，DeepSeek 判断意图，一共四家。

把 Claude、GPT、Gemini 放进同一个桌面窗口分工干活。用的是你已有的订阅，通过三家官方命令行调用，不需要 API key。

## 安装

到仓库的 Releases 页下载最新的 `StarNexus-Advisor-Setup-x.y.z.exe`，双击安装（Windows 10/11 64 位），可以自己选安装位置。安装包没有代码签名，Windows 可能提示“已保护你的电脑”，点“更多信息”再点“仍要运行”。

第一次打开会进配置向导，照着点按钮就行：

1. **Git、GPT、Gemini**（Claude 和 Gemini 共用反重力，登录一次就行）：没装的点“安装”，会运行各家的官方安装脚本；装好后点“去登录”，会打开对应的登录页。登录在官网完成，星枢看不到你的密码。
2. **DeepSeek**：可选，不填 key 也能用。

缺一两家也能用，任务会自动改派。以后可以从“模型与技能”再打开向导。

安装版的数据在 `%LOCALAPPDATA%\StarNexus-Advisor`，升级和卸载都不会删；没选文件夹时新建的项目放在“文档\星枢作品”。

有新版时左下角会出现提示（每 6 小时检查一次，可在设置里关）。点一下下载，核对校验值后再点一下，星枢会关闭、装好新版并自动重新打开。换版本后第一次启动会先把对话和设置备份到数据目录的 `backup`，保留最近 3 份。0.7.1 没有这个功能，要手动装一次新版。

## 从源码运行

双击 `start.cmd` 打开。想先看看流程，双击 `start-demo.cmd` 进演练模式，那里的回答都是预设的，不消耗额度。

需要 Windows 11、Python 3.10+（自带 `pyw`）和 Git。桌面外壳用 Electron，装在 `desktop/node_modules`（约 370 MB）；换电脑时重装：

```powershell
cd desktop; npm.cmd install; node node_modules/electron/install.js
```

没装 Electron 也能用，会退回 Edge 窗口，只是右侧栏打不开禁止嵌入的网站。`python -m tribody doctor` 可以在命令行里检查三家的状态。

### 打包和发布

推送到 `main` 后，GitHub Actions 会自动测试、打包，并发布一个新的 Release，版本号的第三位是构建号；只改 `.md` 文件不会触发。前两位在 `tribody/__init__.py` 里改。本机打包：

```powershell
powershell -ExecutionPolicy Bypass -File packaging/build.ps1
```

### 需要的账号

用你自己的订阅，次数受各家限额约束。思考强度默认中等，模型和分工都能在“设置”里改。请用本人的账号，并在各家支持的地区使用。Gemini 走 Antigravity CLI（`agy`），免费档按周限额，付费的 Google AI Pro 才有较高的限额。

可选：安装 [pandoc](https://pandoc.org) 后能排版显示 LaTeX、Markdown 和 Word；装了 WPS 或微软 Office 能看 PPT 和旧版 Office 文件。

PowerShell 默认禁止运行 `.ps1` 脚本，所以用 npm 装的命令要写成 `claude.cmd`、`codex.cmd`。

## 界面

左边是按项目分组的对话，中间聊天，底部输入。不用选模式，直接说想做什么。同一个对话里换了谁都能接上之前的内容。

| 位置 | 能做什么 |
|---|---|
| 新建、搜索 | `Ctrl+J`、`Ctrl+K` |
| 资料库 | 上传文档，哪个对话都能用；也能找到以前的改动、会审结论和附件 |
| 左下角的状态栏 | 剩余额度、用量、模型与技能（含 DeepSeek key）、设置 |
| 对话右侧的 `…` | 置顶、重命名、派生、导出、删除 |
| 输入框的 `+` | 本地文件、从资料库选、技能（也可以打 `/`）、检查命令 |
| 输入框下方 | 项目文件夹（默认不选）、模型（默认自动） |
| 右上角 | 导出、文件、内置浏览器、步骤与改动面板 |

左右侧栏的边线可以拖动调宽，双击恢复默认。

**截图审查**：改动涉及网页时，会用系统自带的 Edge 在后台截电脑和手机的画面，交给 Gemini 查排版、遮挡和文字溢出；返工后重新截。要靠开发服务器编译的项目（Vite、Next 等）截不了。可在设置里关掉。

**内置浏览器**可以直接看项目里的网页，改动没应用时看的是副本里的版本，更新后自动刷新。也能输入任何网址、直接搜索（用必应），或输入 `localhost:5173` 看你自己启动的开发服务器。网站的登录状态会保留在本机 `data/app`。外部网页与星枢隔开：拿不到对话和文件，也不给摄像头、麦克风和定位权限。

进行中也能继续发消息，会排队等这一轮结束；停在计划时发消息，就是让它按你的意见重做计划。语音输入用的是 Windows 自带的听写（等同 Win+H），声音由微软处理。

## DeepSeek（可选）

只负责判断你想做什么、该由谁来做。在“模型与技能”里填 API key 后点“对比并启用”，考题全对才会启用；出错、超时或没余额时自动换回 Claude。key 用 Windows DPAPI 加密存在 `data/deepseek.key`，只有当前 Windows 用户能解开。

## 省额规则

避免把某一家用到见底。看的是各家最紧的那个限额窗口，百分比都能在设置里改：

| 剩余额度 | 做法 |
|---|---|
| 低于 30% | 只出一版方案、跳过侦察、少一席审查；回答和综合换成省的型号；活优先派给额度多的一家 |
| 低于 15% | 协作开发和会审开始前、写代码前、返工前先停下来问你 |
| 低于保留线（Claude 5%，其他 10%） | 不再派活，换别家 |

另外，一个任务用掉某一家 40 个百分点时也会停下来问。省掉了什么会写在对话的“省额”步骤里。GPT 的额度要用过一次之后才查得到，查不到时按正常处理。

**按难度选型号**：判断意图时会顺便判断难度。简单的任务（翻译一句话、改个颜色、改文案）自动用轻量模型，只出一版方案；审查仍用强模型，审出严重问题时返工也换回强模型。拿不准就按普通任务处理。可在设置里关掉。

**自己选**：在输入框旁选了哪个模型，就一律用哪个，不会被上面的规则换掉。轻量型号在设置的“高级”里改，默认 Claude 用 Sonnet 5.6，GPT 用 GPT-6 Luna，Gemini 只降低思考强度。

## 顾问版

数据存在 `data-advisor/`。和主版本的区别：

| | 主版本 | 顾问版 |
|---|---|---|
| Claude 的来源 | 你自己的 Claude 订阅 | 反重力（Antigravity）自带的 Claude 额度 |
| Claude 做什么 | 主力，写代码 | 只当顾问：两版方案有分歧时定夺，返工后仍有争议时裁断。5 小时最多 3 次，只看 3000 字以内的简报 |
| 定方案、日常回答、审查 | Claude 为主 | Gemini |
| 写代码 | Claude | GPT |
| 判断意图 | DeepSeek | DeepSeek |

策略参考 TriBody-Agents。需要付费的 Google AI Pro 才有 Claude 额度。请用本人的账号，并在各家支持的地区使用。

> 下面写的是主版本的默认分工；本版本以上表为准。

## 它怎么决定做什么

每条消息先由 DeepSeek 判断（没填 key 或出错时由 Claude 判断）：

| 你想 | 它会 |
|---|---|
| 看网页 | 在右侧打开。“打开 github”这种一眼能懂的不问模型，立刻打开 |
| 提问、写文案、看文档 | 直答，并按特长选人：Claude 写作和代码，GPT 逻辑推理，Gemini 看图和长文档 |
| 做新东西 | 自动在 `作品/` 下新建项目文件夹，走协作开发 |
| 改已有项目 | 走协作开发；没选文件夹时会先问你是哪个 |
| 让几家一起讨论 | 三方会审 |

想固定用某一家，在输入框右下角点“自动选模型”来选。

## 看文件

右侧栏的“文件”页上面是文件树，下面是查看器。有还没应用的改动时，看的是副本里的版本，改过的文件标成绿色。附件、资料库里的文档、回答里提到的文件也能点开。

| 格式 | 怎么显示 |
|---|---|
| PDF、图片、音视频 | 浏览器内核直接显示 |
| 代码 | 上色、带行号，常见语言都支持 |
| Markdown、LaTeX、Word、ODT、EPUB、Jupyter | 用 pandoc 排版，公式和表格都在；可以切换到源码 |
| Excel、CSV | 表格，每个工作表最多显示 1000 行 |
| PPT、`.doc`、`.xls` 等 | 用 WPS 或微软 Office 在后台转成 PDF，第一次要几秒到十几秒，之后用缓存。Word 和 Excel 也可以点“原样”这样看 |

LaTeX 是排版预览，不是真正编译：自定义宏包、TikZ 图和 PDF 插图显示不了。文档里的脚本不会运行，也读不到所选文件夹以外的文件。没装 pandoc 时只显示源码，没装 WPS 或 Office 时看不了 PPT 和旧格式。

## 文档

PDF 和图片由模型直接看。Word、Excel、PPT 和 GBK 编码的文本会在上传时提出文字，旁边存一份文字版给模型读，其中图片、图表和公式不会包含。`.doc`、`.xls`、`.ppt` 会用 WPS 转成 PDF 给模型看。

三种做法的细节：

**协作开发**：侦察 → GPT 和 Claude 各出一版方案 → Claude 合并并标出分歧 → 你确认 → 动手 → 跑你填的检查命令 → 审查（GPT 查逻辑和边界，Gemini 查遗漏，同时进行）→ 有严重问题就返工一次，然后直接做最后审查 → 你拍板。拍板前可以接着提修改，或者就改动提问。

**三方会审**：三家互不知情地回答同一个问题，答案打乱匿名后由 Claude 综合，列出共识、分歧和不确定的地方。

**直答**：只问一家。

## 和 TriBody-Agents 的区别

分工、额度保护和“完成不等于通过”的思路来自 [TriBody-Agents](https://github.com/AFangTeam/TriBody-Agents)（MIT）。代码是重新写的，没有复制。

| | TriBody-Agents | 这里 |
|---|---|---|
| 主力 | Gemini 做中枢，GPT 执行 | Claude 规划、动手、综合 |
| Claude | 稀缺顾问，5 小时最多 3 次 | 主力，默认不限次数 |
| GPT | 执行 | 出方案、查逻辑，Claude 不可用时接手 |
| Gemini | 中枢 | 侦察和需求审查 |
| 定位 | 监工台，靠规则文件让 Agent 自己派单 | 直接调度，流程由程序控制 |
| 改动 | 直接写进工作区 | 先写进隔离副本，你同意才应用 |

另外借鉴了 [llm-council](https://github.com/karpathy/llm-council) 的匿名会审，以及 [Parallel Code](https://github.com/johannesjo/parallel-code) 和 [Agetor](https://github.com/alamops/agetor) 的 git worktree 隔离。

## 面板

左侧“面板”里有额度环、3D 星盘、正在做的事和派活记录，布局参考了 TriBody-Agents 的监工台。“每小时用掉”是这一段的平均速度，不是瞬时值。

这里也有三家的剩余额度、DeepSeek 余额、调用次数和 token。剩余额度来自各家自己的查询命令，不消耗额度；窗口开着时每 5 分钟更新一次，打开这一页也会更新。GPT 要用过一次才读得到。剩余额度低于设置里的保留线（Claude 5%，GPT 和 Gemini 10%）时会自动换人。

## 需要知道的

- **你的项目什么时候会变**：只有点“应用到项目”时。它只写文件，不提交 git。若你期间改过同一处，会整体拒绝，一个字节都不写。
- **未提交的改动**也会带进副本，不会漏掉。被 `.gitignore` 忽略的文件（如 `node_modules`、`.env`）不会带过去，需要依赖时在“准备命令”里填 `npm ci` 之类。
- **命令**：默认主笔只能改文件，检查命令由星枢代跑，而且只跑你自己填的。可以在设置里允许 Claude 自己运行命令。
- **审查标记**：“其他厂商审查过”只在真有另一家审过时才显示。只剩 Claude 自审会明确写出来。
- **API key**：默认不会把环境变量里的 key 传给三家 CLI，免得绕过订阅按量计费。
- **会审和直答**直接在你选的文件夹里只读运行，没有隔离副本：Claude 只给读取工具，Codex 用只读沙箱，Gemini 用拒绝写入和命令的规则。三家都实测过写不进去（2026-12-26）。
- **分工是按各家特点排的**，不是在你的项目上测出来的。对话里的“好／一般／差”会汇总到“用量”，可以据此在设置里调整。想更快更省，可以在设置里关掉“两家各出一版方案”。
- **Codex 的沙箱**：Windows 上不指定沙箱时，它会悄悄变成只读。星枢默认让它用 MXC 沙箱，已实测只能写隔离副本。
- `agy` 有[无界面模式卡住的报告](https://github.com/google-antigravity/antigravity-cli/issues/318)。星枢遇到 240 秒没动静就终止它并换人。
- 代码和问题会发给你启用的那几家。不想让某家看到的项目，先在设置里停用它。

## 开发

```powershell
python -m unittest discover -s tests
```

| 文件 | 职责 |
|---|---|
| `tribody/bodies.py` | 三个 CLI 的参数和事件解析 |
| `tribody/governor.py` | 状态、额度、冷却，决定派给谁 |
| `tribody/engine.py` | 对话、排队和三种模式的流程 |
| `tribody/router.py` | 用 DeepSeek 判断意图、保存 key、对比考题 |
| `tribody/intent.py` | 识别“打开某网页”这类直白的请求 |
| `tribody/models.py` | 可选模型和思考强度 |
| `tribody/skills.py` | 技能 |
| `tribody/documents.py` | 资料库、提取文档文字 |
| `tribody/viewer.py`、`convert.ps1` | 文件树、各种格式的显示和转换 |
| `tribody/gitops.py` | 快照、隔离副本、应用改动 |
| `tribody/process.py` | 进程运行、卡死检测、结束进程树 |
| `tribody/server.py` | 只对本机开放的接口 |
| `tribody/preview.py` | 内置浏览器的网页来源，与界面隔离 |
| `tribody/shots.py` | 网页截图 |
| `web/sky.js` | 面板上的 3D 星盘 |
| `desktop/main.js` | 桌面外壳：窗口、右侧栏浏览器和隔离规则 |
| `tribody/demo_cli.py` | 演练和测试用的替身 |

数据都在 `data/`：配置、对话、附件、技能、隔离副本和每次改动的补丁。
