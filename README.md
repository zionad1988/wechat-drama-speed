# 绿泡泡短剧助手

PC 微信小程序「绿泡泡短剧」（`wx404dde55fb12df78`）的播放倍速、后台保活、爆米花积分自动化监控与辅助控制工具。

> 当前桥接协议版本：`BRIDGE_VERSION = 25`（适配微信 `4.2.1.11` 新版启动器与「绿泡泡短剧」`2.6.1`，同时完整保留旧版本 `14315` / `26514` 与小程序 `2.5.3` 兼容性）。

## 目录

- [功能特性](#功能特性)
- [整体架构与脚本设计](#整体架构与脚本设计)
- [版本兼容性设计](#版本兼容性设计)
- [环境要求与安装](#环境要求与安装)
- [使用指南](#使用指南)
- [本地 HTTP API 与环境变量](#本地-http-api-与环境变量)
- [配置、数据与日志排查](#配置数据与日志排查)
- [常见问题](#常见问题)
- [目录结构](#目录结构)
- [更新日志](#更新日志)
- [第三方声明](#第三方声明)

## 功能特性

- **倍速控制**：预设 `0.01x / 0.0625x / 0.1x / 0.5x / 1x / 1.5x / 2x / 3x / 5x / 10x`（默认 `1x`），支持 `0.01 ~ 10`（最多 4 位小数）精确输入、`＋0.01 / －0.01` 微调与全局快捷键（`Ctrl+Alt+↑/↓` 步进 `0.1`、`Ctrl+Alt+0` 重置 `1x`）。
- **单集循环、静音与后台续播**：默认开启「单集循环」与「静音」；拦截 `wx-video` 后台暂停钩子并在窗口最小化时自动续播。针对后台卡死在 `playing=0` 的场景，启用 `30s` 日志聚合节流并在连续卡住 `45s` 后自动重载恢复（`120s` 冷却）。
- **视频原地重启与自动切集刷新**：控制条顶部「重启」按钮可原地重载当前 `<video>` 并保持倍速/循环/静音；每次直连上报成功后会自动触发重载，随后打开「选集」先切到第 `2` 集、再切回第 `1` 集并关闭弹窗。
- **爆米花进度、跨日自动恢复与直连上报**：
  - 实时读取「微信支付提现笔笔省」渠道爆米花积分，弹窗可见时优先以弹窗为准，并内置旧角标/旧弹窗基线抑制。
  - 默认 `5` 分钟周期（控制条「保活」输入框支持 `1 ~ 1440` 分钟热更新）执行微信会话保活（`wx.checkSession`，失败时自动 `wx.login`）与服务端同步：
    - 未达标播放且最近周期内无自然上报时，按真实经过秒数直连调用 `reportviewingduration` + `reportbbstaskstatus`（`earn` 模式）并同步服务端 `total_popcorn`（前台已有自然上报时自动跳过避免重复计时）。
    - 已达标暂停态以零时长探针（`probe` 模式，`watch_all_this_time=0`）调用 `reportbbstaskstatus`，跨日清零后立即恢复播放。
    - 直连调用失败或缺少上下文时自动回退至静默开合弹窗对比与 `syncPlayCheck`（短暂试播→暂停→必要时临时放开播放冲刷）兜底流程。
- **多窗口、运行时间与账号备注**：同时控制多个「绿泡泡短剧」窗口，在「积分进度」各窗口 `（播放中）/（已暂停）` 后显示连续运行时间（如 `1天22时59分`），自动缓存微信昵称/头像，也支持点击/右键窗口条目自定义备注与头像。
- **托盘驻留、进程隔离与自动提权**：最小化收起至系统托盘；微信以管理员权限运行时自动请求 UAC 提权并拉起独立普通权限托盘宿主；Frida 注入器运行在独立子进程中防止原生异常影响界面；桥接服务随主进程退出自动清理。

## 整体架构与脚本设计

项目分为四层协作：**桌面控制层**（Python/Tkinter）、**注入适配层**（Frida）、**桥接与状态机层**（Node.js）和**协议编解码层**（WeChat RemoteDebug Protobuf）。

```mermaid
flowchart LR
    U["用户（控制条 / 托盘 / 热键 / Web）"] --> GUI["app/main.py — Tkinter UI 与 BridgeServer"]
    GUI --> INJ["InjectorHost 子进程（Injector 与 Frida）"]
    INJ -->|"Hook (hook_nofilter.js)"| WX["WeChatAppEx.exe / flue.dll（绿泡泡短剧）"]
    WX <-->|"RemoteDebug WS :9421"| BR["server/bridge.cjs — 协议桥接与状态机"]
    GUI <-->|"HTTP API :62010"| BR
    DEV["进阶调试工具"] <-->|"CDP 转发 WS :62000"| BR
    BR -->|"WAServiceMainContext / operateWXData"| SRV["微信后台服务（webapi_wxahotdrama）"]
```

### 1. 桌面控制层：[app/main.py](app/main.py)

- **启动与环境治理**：通过 [启动.bat](启动.bat) / [启动-调试.bat](启动-调试.bat) 自动探测可用 Python 3.8+（优先 `.venv`、`venv`、`where python`、`py -3`、`py -0p` 及常见安装路径，尽量避开 WindowsApps 占位程序）；无控制台启动时可使用生成的 `绿泡泡短剧助手.exe` 显示独立图标与进程名。
- **权限与托盘宿主**：
  - `needs_elevation_for_wechat()` 检测非管理员态下是否存在拒绝注入访问的 `WeChatAppEx.exe` 主进程，必要时通过 `_relaunch_elevated()` 触发 UAC 提权。
  - 处于管理员权限时，Windows 会隔离跨权限托盘交互，因此通过 `_spawn_medium_process()`（优先 `explorer.exe` / 令牌降权）拉起独立 `_tray_host_main()` 托盘宿主进程，配合 `_allow_lower_privilege_messages()` 实现显示/退出通信。
- **Frida 进程隔离（`InjectorHost` / `_injector_process_main()`）**：
  - `Injector` 线程运行在独立子进程中，主进程通过管道与事件监控其存活状态；若发生原生崩溃不会拖垮 Tkinter 悬浮条。
  - 自动轮询 `Weixin.exe` / `WeChat.exe` 拉起的 `WeChatAppEx.exe` 主进程（过滤企业微信 `wxwork`），按 `ATTACH_GRACE` 与失败冷却时间进行附加与重试。
- **桥接生命周期（`BridgeServer`）**：
  - 启动前检查 `http://127.0.0.1:62010/api/health`，若检测到旧版本 `version != BRIDGE_VERSION` 则通过 `_stop_stale_bridge()` 清理旧进程并启动新 `server/bridge.cjs`（自动查找 Node.js 12+ 可执行文件）。
  - 传入 `GB_PARENT_PID` 与初始配置（`GB_INIT_RATE`、`GB_INIT_LOOP`、`GB_INIT_MUTE`、`GB_INIT_POPCORN_LIMIT`、`GB_INIT_SYNC_INTERVAL_MINUTES`）。
- **全局热键（`HotkeyThread`）**：注册系统级热键 `Ctrl+Alt+↑`（`+0.1x`）、`Ctrl+Alt+↓`（`-0.1x`）、`Ctrl+Alt+0`（重置 `1x`）。
- **UI 与配置持久化（`App`）**：
  - 顶部栏：`保活 [5] 分` 输入框、`重启`、`静音`、`单集循环` 按钮。
  - 状态与倍速区：脚本状态、窗口前/后台数量、重启提示、精确输入框、`－0.01 / ＋0.01`、`重置 1x`、10 档预设按钮。
  - 底部「积分进度」：点击/右键左侧标题设置目标分值（`1 ~ 100000000`）；每行 2 列展示各窗口头像/名称、当前分值、百分比、播放/暂停状态与连续运行时间（`format_uptime()`），点击/右键窗口条目可自定义备注与头像。
  - 持久化路径：`data/config.json`、`data/profiles.json`、`data/brand.json`、`data/avatars/`。

### 2. 注入适配层：[frida/](frida)

- **`hook_nofilter.js`**：按 `config.Version` 选择目标主模块（Windows 下 `version >= 13331` 附加 `flue.dll`，更早版本附加 `WeChatAppEx.exe`；Linux/macOS 分别对应 `WeChatAppEx` / `WeChatAppEx Framework`）。仅对目标小程序 `wx404dde55fb12df78` 放开调试并将回连地址指向 `ws://127.0.0.1:9421`。对于 WMPF `26514`，保留跳过易崩溃 CDP 过滤补丁的策略。
- **`autodetect_win32.js`**：遇到未缓存的新 WMPF 版本时自动扫描 `.pdata` 与字符串引用探测偏移（最长等待 `180s`），探测结果缓存至 `frida/addresses.<版本>.json`。
- **`addresses.14315.json` / `addresses.26514.json`**：内置已知 WMPF 版本的函数与结构体偏移缓存。

### 3. 桥接与状态机层：[server/bridge.cjs](server/bridge.cjs)

桥接服务同时监听三个仅绑定本机回环地址的端口：
- `ws://127.0.0.1:9421`：接收小程序 RemoteDebug 连接，经 `server/third-party/` 解包/封包为标准 CDP 消息。
- `ws://127.0.0.1:62000`：可选 CDP 广播转发端口，供进阶排查与脚本调试使用。
- `http://127.0.0.1:62010`：提供内置简易 Web 控制页与 REST HTTP API。

#### 3.1 视频播放代理（`agentExpression`）
每 `1200ms` 调度 `runTick()`，并在页面内维护 `800ms` 守护定时器：
- **极慢逐帧模式**（`0.01x ~ 0.0624x`）：低于 Chromium 原生最小倍速，改用定时推进 `currentTime` 实现慢放（无音频）；`>= 0.0625x` 切回原生有声播放。
- **高倍速阶梯升速**（`>= 6.0x`）：通过 `scheduleRamp()` 平滑升速（如 `1.0 -> 3.0 -> 6.0 -> target`），并监测 `currentTime` 停滞自动降速重爬。
- **循环与静音守护**：捕获 `ended` 事件重写循环播放，监听 `volumechange` / `play` / `loadstart` 强制保持静音。
- **后台保活与卡死自愈**：清空 `wx-video` 的 `_onAppHide` / `__onAppHide` 并禁用 `autoPauseIfOpenNative` / `autoPauseIfNavigate`；最小化下触发 `scheduleBgResume()` 自动续播。当 `!pausedByLimit` 且 `hidden === true` 却持续 `playing === 0` 时，按 `30s` 节流日志（带 `suppressed=N` 计数），持续满 `45s` 自动触发 `reloadToken += 1` 重载（`120s` 冷却）。
- **原地重载（`reloadVideo`）**：保留当前 `currentTime`，执行 `pause() -> load()`，待元数据就绪或 `800ms` 超时后恢复进度；未达上限时调用 `tryPlayElement()` 续播，达标暂停态（`forcePause = true`）下保持暂停。

#### 3.2 上下文识别、网络监听与直接上报流水线
- **服务上下文探测（`identifyServiceContexts`）**：自动识别 `mainCtx`（含 `isMainContext === true` 与 `WeixinJSBridge.invoke` 的 `WAServiceMainContext`）和 `appServiceCtx`（含 `wx.checkSession` 的 `AppService`），并拉取 `appVersion`、`deviceVersion` 与 `__wxConfig.appLaunchInfo.clickTimestamp`（用于窗口运行时间 `startedAt` / `uptimeSec`）。
- **无侵入网络监听（`installNetMonitorExpression` v2）**：包装 `WeixinJSBridge.invoke` 拦截 `webapi_wxahotdrama` 下的 `reportviewingduration` 与 `reportbbstaskstatus` 请求/响应，写入 `logs/bridge.log`（含 `bbs_auth_code` 前 12 位前缀、`duration`、`watchThis`、`watchDay`、`total_popcorn`、`now_date`、`errNo` 等），并缓存完整 `lastViewingPost` / `lastBbsPost` 请求模板（跳过自身通过 `origInv` 发出的直连请求，避免混淆自然上报时间）。

```mermaid
flowchart TD
    T["每 N 分钟周期到期（默认 5 分钟）"] --> KA["runKeepAlive: wx.checkSession（失败则 wx.login）"]
    KA --> CHK{"判定 isPausedCheck（已达标暂停且当日未知低于上限）"}
    CHK -->|"是（probe 模式）"| PR["直连 reportbbstaskstatus（watch-probe，watch_all_this_time=0）"]
    CHK -->|"否（earn 模式）"| NAT{"最近 intervalMs - 15s 内有自然上报？"}
    NAT -->|"是"| SKIP["跳过直连上报与自动重启（避免重复计时）"]
    NAT -->|"否"| ER["顺序直连 reportviewingduration 与 reportbbstaskstatus（watch-gb）"]
    PR --> RES{"直连调用成功？"}
    ER --> RES
    RES -->|"成功"| UPD["更新 serverPopcorn 与 pausedByLimit，触发 auto-reload，1s 后选集 2 → 1"]
    RES -->|"失败 / 无上下文"| FB["兜底回退：静默开合弹窗对比 与 syncPlayCheck 短播探包/冲刷"]
```

- **避免隔天探针死循环**：计算 `isPausedCheck` 时，只要 `staleTagBaseline / dialogAtStaleBaseline` 或当日 `serverPopcorn.score` 已知低于 `popcornLimit`，即使后台旧 DOM 角标仍停在昨日高分（如 `40012`），也会正确进入 `earn` 上报模式。
- **跨日与冻结 UI 积分同步（`updatePopcornState`）**：
  - 优先采用弹窗或直连服务端返回值（`serverPopcorn`），在 `tag` 冻结于 `0` 或滞留在昨日高分时，通过 `staleTagBaseline` / `staleUnderLimitTag` 维持正确进度与暂停状态，防止误暂停或界面分数回跳。
  - 若 `direct-report` 成功，立即执行 `auto-reload`（等价于 `POST /api/reload`），等待 `1000ms` 后执行 `cycleEpisodesTwoThenOne()`（打开「选集」→ 点第 `2` 集 → 必要时再开「选集」→ 点第 `1` 集 → 确保弹窗关闭），最后重新对活动上下文下发倍速/循环/静音及播放或暂停指令。
- **兜底机制（`syncPlayCheck`）**：仅当直连上报失败或缺少 `mainCtx` 时启用。若处于达标暂停态，会先执行短暂试播（`2.5s ~ 5s`）→ 暂停（等待 `4s`）尝试触发上报；收到回包则跳过长期临时播放，否则临时放开播放并在 `65s` 主动暂停冲刷（最长 `90s` 超时恢复暂停）。

#### 3.3 协议编解码层：`server/third-party/`
包含 `RemoteDebugCodex.js`、`RemoteDebugConstants.js`、`RemoteDebugUtils.js` 与 `WARemoteDebugProtobuf.js`，负责微信私有 RemoteDebug 帧与标准 JSON CDP 消息之间的双向编解码。

## 版本兼容性设计

### 1. 微信客户端启动器兼容（`app/main.py`）
微信 **`4.2.1.11`** 改为直接启动无版本号的外层入口 `...\RadiumWMPF\WeChatAppEx.exe`，并通过 `--flue-runtime-dir=...\RadiumWMPF\26514\extracted\runtime` 传入运行时目录。`Injector` 采用三层顺序识别，不移除旧版本逻辑：
1. **路径识别（`_version_from_path`）**：继续兼容 `RadiumWMPF\14315\...`、`RadiumWMPF\26514\...`、`RadiumWMPF\win\14315\...` 及不含 `RadiumWMPF` 的自定义历史路径；外层无版本号入口返回 `0` 进入下一层。
2. **命令行识别（`_version_from_cmdline`）**：优先解析 `--flue-runtime-dir`（兼容 `=` 与空格分隔、带/不带引号），其次检查含 `RadiumWMPF` 的参数，并忽略 `--client_version` 与 `WMPFDrm` 等干扰数字。
3. **Frida 模块兜底（`_detect_version_from_session`）**：若前两层均未解析出版本号，附加后轮询进程内已加载模块（优先 `flue.dll`，跳过尚未加载完运行时的外层 `WeChatAppEx.exe`），从真实模块路径提取版本号。

### 2. 「绿泡泡短剧」小程序 `2.5.3` / `2.6.1` 双兼容（`server/bridge.cjs`）
`2.6.1` 启用了压缩类名前缀（如 `BS--*` / `BW--*` / `BD--*` / `BN--*`）且 `body.__wxElement.data`、`wx-third-biz-dialog.__wxElement.data` 变为空对象 `{}`。脚本通过以下策略同时兼容旧版、新版与未来随机前缀：

| 模块 | 旧版 `2.5.3` | 新版 `2.6.1` | 通用兼容方式 |
| --- | --- | --- | --- |
| 底部爆米花角标 | `.biz-tag--ellipsis` / `.biz-tag--number` / `.biz-tag--tag-cnt` | `.BS--ellipsis` / `.BS--number` / `.BS--tag-cnt` | `queryFirst`/`queryAllFirst` 优先旧类名，回退 `[class*="--ellipsis"]`、`[class*="--number"]`（排除 `--number-cnt`）、`[class*="--tag-cnt"]` 及 `已得\s*(\d+)` 正则 |
| 爆米花弹窗 | `.biz-dialog--label` / `.biz-dialog--number` / `.screen--mask` / `data.showDetailDialog` | `.BW--label` / `.BW--number` / `.BD--mask` / `data = {}` | 通用 `[class*="--label"]`、`[class*="--number"]`、`[class*="--third-biz-detail-panel"]`、`[class*="--mask"]`、`[class*="--header"]`、`[class*="--fade-out"], [class*="--slide-down"]`；`data` 为空时按实际子节点判断开关状态 |
| 选集弹窗与集数 | `.drama-dialog--serial-item` / `body.__wxElement.data.serialNo` | `.BN--serial-item` / `data = {}` | 匹配 `--serial-item` 并排除 `--serial-item-inner`；`serialNo` 缺失时从 `.playlet-drama-ext .current-serialno` 解析 `第N集` |
| 上报请求字段 | `is_logged_in: true`，`visited_id: src_drama_ts` | `is_logged_in: false`，`visited_id: appid_src_drama_ts_uuid` | 自动从捕获的自然请求 `lastBbsPost` / `lastViewingPost` 继承 `appversion`、`device_version`、`is_logged_in` 与匹配当前剧目的 `visited_id` |

## 环境要求与安装

- **操作系统**：Windows 10 / 11（支持新版 `Weixin.exe` 与经典版 `WeChat.exe`）
- **Python**：3.8+（建议 3.10+，已验证 3.12 / 3.14），需包含 `tkinter`
- **Node.js**：12+（已验证 v22 / v24）
- **依赖**：
  - Python：`frida>=17.0.0`、`psutil>=5.9.0`、`pywin32>=306`
  - Node.js：`ws`、`protobufjs`（项目已自带 `node_modules`）

如换机器或依赖缺失，在项目根目录执行：

```bat
pip install -r requirements.txt
npm install
```

## 使用指南

### 开箱即跑（推荐：便携版）
1. 前往 GitHub Releases 下载最新便携包（`wechat-drama-speed-v1.25.0-win-x64-portable.zip`），已内置便携 `Python`（含 `tkinter`、`frida`、`psutil`、`pywin32`）、`Node.js` 与 `node_modules`，**无需自行安装 Python 或 Node.js**。
2. 解压到任意英文或中文路径（避免放进受保护的 `Program Files`），确保 PC 微信已登录。
3. 双击 **[启动.bat](启动.bat)**（日常无控制台）或 **[启动-调试.bat](启动-调试.bat)**（保留控制台输出）即可运行；如需自行打包便携版，可执行 `powershell -ExecutionPolicy Bypass -File scripts/build_portable.ps1`。

### 源码启动步骤
1. 登录 PC 微信。
2. 双击 **[启动.bat](启动.bat)**（日常使用，无控制台窗口）或 **[启动-调试.bat](启动-调试.bat)**（带控制台输出，便于排查）。
   - 若微信以管理员权限运行，会弹出 UAC 提权确认框，点击「允许」。
   - 若插件有新版本（`BRIDGE_VERSION` 变更），重启助手会自动终止并替换旧后台桥接进程。
3. 在微信中打开「绿泡泡短剧」（如需多开账号，分别打开对应短剧窗口即可）。
   - 若短剧窗口在启动插件之前就已打开，且状态栏提示 **「重启短剧：需要，请关闭后重开」**，请先关闭该短剧窗口再重新打开一次以接入调试通道。

### 控制条操作速查

| 控件 / 操作 | 说明 |
| --- | --- |
| **倍速输入框 / 预设档位 / `＋0.01` `－0.01` / `重置 1x`** | 设置 `0.01x ~ 10x` 任意倍速（回车或失焦应用）；`0.01x ~ 0.0624x` 为无声逐帧慢放 |
| **全局快捷键** | `Ctrl+Alt+↑` 加速 `0.1`、`Ctrl+Alt+↓` 减速 `0.1`、`Ctrl+Alt+0` 重置 `1x` |
| **保活 `[5]` 分** | 控制会话保活、直连上报/探针与弹窗对比周期（`1 ~ 1440` 分钟，默认 `5`，回车或失焦生效并持久化） |
| **重启** | 向所有已接入的目标短剧窗口发送 `POST /api/reload`，原地重载活动 `<video>` |
| **静音 / 单集循环** | 默认均开启，切集或播放器重建后自动保持 |
| **积分进度（`38000分`）标题** | 左键点击或右键点击，自定义目标积分上限（`1 ~ 100000000`），达到后自动暂停 |
| **窗口条目（`窗口1：…（播放中） 1天22时59分`）** | 显示账号/窗口名、积分、百分比、播放/暂停状态与连续运行时间；点击或右键可自定义备注/绑定头像 |
| **最小化 / 关闭** | 最小化收起至系统托盘（单击/双击或右键「显示」恢复）；关闭窗口或托盘右键「退出」彻底退出 |

### 多窗口与跨日挂机说明
- **多账号识别**：多开时按接入顺序编号 `窗口1 / 窗口2 / ...`，若页面评论区能读取到自身昵称/头像则自动缓存到 `data/avatars/`，也可手动重命名方便区分。
- **跨日无人值守**：建议保留「保活」周期在 `5` 分钟左右，达标后脚本保持暂停并每隔 `5` 分钟零时长探针查询一次服务端；跨日 `00:00` 后服务端清零即自动恢复播放，并在后台冻结时通过直连 `earn` 持续涨分直到再次达标暂停。
- **界面数字与服务端不一致时**：直连上报绕过小程序前端 JS 回调，偶尔会出现小程序界面停留在旧值（或重开/切换后前端本地从 `0` 重计），但脚本显示的 `serverPopcorn` 与暂停判断均以微信服务端返回的真实 `total_popcorn` 与 `now_date` 为准；重开一次短剧窗口或等待一次自然同步即可让界面对齐。

## 本地 HTTP API 与环境变量

后台桥接默认监听 `http://127.0.0.1:62010`（浏览器直接打开即可使用内置简易控制页）。

| 方法与路径 | 参数 / JSON Body | 说明 |
| --- | --- | --- |
| `GET /` 或 `/index.html` | 无 | 内置简易 Web 倍速与积分控制页 |
| `GET /api/health` | 无 | 返回 `{ ok, version, parentPid }` |
| `GET /api/status` | 无 | 返回全局配置与 `windows[]`（含 `id, slot, videos, playing, popcorn, popcornSource, tagPopcorn, dialogPopcorn, lastCompareAt, startedAt, uptimeSec, pausedByLimit, syncChecking, userNickname, userAvatarUrl`） |
| `GET /api/popcorn` | 无 | 返回 `{ ok, popcornLimit, windows }` |
| `POST /api/speed` | `rate`（`0.01 ~ 10`） | 设置播放倍速并立即下发 |
| `POST /api/adjust` | `delta` | 在当前倍速上增减并立即下发 |
| `POST /api/loop` | `loop`（布尔 / `0` / `1`） | 开关单集循环 |
| `POST /api/mute` | `mute`（布尔 / `0` / `1`） | 开关静音 |
| `POST /api/popcorn_limit` | `limit`（`1 ~ 100000000`） | 更新目标积分上限（降低/提高后立即重新评估暂停态） |
| `POST /api/sync_interval` | `minutes` 或 `syncIntervalMinutes`（`1 ~ 1440`） | 热更新保活与上报周期（分钟） |
| `POST /api/reload` | 可选 `id`（指定窗口 ID） | 原地重载全部或指定目标窗口视频，返回 `{ ..., targets, reloaded }` |

`server/bridge.cjs` 支持的环境变量：
- 端口与宿主：`GB_DEBUG_PORT`（默认 `9421`）、`GB_CDP_PORT`（默认 `62000`）、`GB_HTTP_PORT`（默认 `62010`）、`GB_PARENT_PID`（默认 `0`）。
- 初始值：`GB_INIT_RATE`、`GB_INIT_LOOP`、`GB_INIT_MUTE`、`GB_INIT_POPCORN_LIMIT`（兼容 `GB_POPCORN_LIMIT`）、`GB_INIT_SYNC_INTERVAL_MINUTES`。

## 配置、数据与日志排查

运行时生成目录均已在 `.gitignore` 中忽略：
- **`data/config.json`**：保存倍速（`rate`）、循环（`loop`）、静音（`mute`）、目标分值（`popcorn_limit`）、保活周期（`sync_interval_minutes`）、窗口坐标（`position`）。
- **`data/profiles.json` & `data/avatars/`**：保存窗口自定义备注与缓存头像。
- **`data/brand.json`**：记录 `绿泡泡短剧助手.exe` 启动器品牌戳记。
- **`logs/app.log`**：GUI、提权、托盘、Frida 注入与 WMPF 版本适配日志（超过 `2 MB` 自动轮转为 `.1`）。
- **`logs/bridge.log`**：RemoteDebug 连接、视频播放状态、爆米花对比、保活与接口上报日志（超过 `2 MB` 自动轮转为 `.1`）。

常见关键日志速查：

| 日志关键字 | 含义 |
| --- | --- |
| `attached pid= ... wmpf= 26514` | Frida 成功注入目标微信进程并识别出 WMPF 版本 |
| `resolved wmpf version from module flue.dll` | 前两层未取到版本时，成功由 Frida 模块路径兜底识别 |
| `keepalive checkSession ok` / `relogin ok` | 微信登录态校验正常 / 过期后已自动 `wx.login` 续期 |
| `5m direct-report (earn, ...) ok ... total=... date=...` | 后台直连上报观看时长成功并同步当日服务端积分 |
| `5m direct-report (probe, duration=0s, ...) ok` | 达标暂停态零时长探针查询成功（不增加观看秒数） |
| `5m direct-report skipped (recent natural report ...s ago)` | 前台近期已有自然上报，跳过直连上报与自动重启 |
| `5m direct-report auto-reload (token=...)` | 直连上报成功后自动触发视频重载 |
| `5m auto-reload episode cycle 2->1 ok/failed` | 自动重载后执行 `2 -> 1` 选集刷新的结果（`no-ep-2` 表示当前状态未找到第 `2` 集按钮，不影响积分暂停逻辑） |
| `bg-resume (... playing=0/2, hidden=true, suppressed=N)` | 后台尝试续播但视频仍暂停，已按 `30s` 节流聚合日志 |
| `stuck playing=0/... auto-reloading` | 后台未暂停却持续卡在 `playing=0` 超过 `45s`，已自动重载恢复 |
| `raw={"base_resp":{"ret":268580706,"err_msg":""}}` | 小程序自身跨日未刷新导致本地 `watchDay` 小于服务端已记值时被拒绝；脚本仍可通过直连探针读到真实服务端积分，重开窗口可清缓存 |

## 常见问题

**1. 控制条提示「重启短剧：需要，请关闭后重开」**
调试通道必须在短剧窗口启动时接入。如果在运行插件前就已经打开了「绿泡泡短剧」，请关闭该短剧窗口再重新打开一次。

**2. 提示「后台服务启动失败」**
确认已安装 Node.js 12+ 且项目目录存在 `node_modules`。双击 [启动-调试.bat](启动-调试.bat) 查看控制台输出，并检查 `logs/app.log` 与 `logs/bridge.log`。

**3. 提示「缺少依赖」**
执行 `pip install -r requirements.txt`。

**4. 微信升级后首次接入变慢或提示「无法识别 WMPF 版本」**
- 新版微信若更改启动器结构，`app/main.py` 会依次尝试路径、命令行 `--flue-runtime-dir` 与 Frida 已加载模块（`flue.dll`）路径识别。
- 若是全新 WMPF 版本号，首次注入会运行 `frida/autodetect_win32.js` 自动扫描适配（可能需要 15~30 秒），结果缓存至 `frida/addresses.<版本>.json`。

**5. 杀毒软件误报拦截**
插件会在内存中向微信小程序进程注入 Frida 调试脚本（不修改微信安装目录任何文件）。如遇安全软件拦截，请将项目目录或 `python.exe` 加入白名单。

## 目录结构

```text
启动.bat                        日常启动（无控制台窗口，多环境探测 Python）
启动-调试.bat                   调试启动（保留控制台输出）
绿泡泡短剧助手.exe              无控制台品牌启动器（运行时生成，已忽略）
app/main.py                     Tkinter 悬浮控制条、提权与托盘宿主、BridgeServer、Frida 注入器
assets/                         应用图标（app.ico / app.png）
server/bridge.cjs               RemoteDebug ⇄ CDP 桥接、视频/爆米花状态机、直连上报与 HTTP API
server/third-party/             微信 RemoteDebug 协议编解码实现（来自微信开发者工具）
frida/hook_nofilter.js          WMPF 调试钩子（兼容新旧版本）
frida/autodetect_win32.js       新版本 WMPF 偏移自动探测脚本
frida/addresses.*.json          各 WMPF 版本偏移缓存（如 14315 / 26514）
scripts/build_portable.ps1    绿色便携包构建脚本（内置 Python + Node.js 并自动冒烟校验）
licenses/                       第三方开源许可证（WMPFDebugger GPLv2）
data/                           用户配置与账号头像缓存（运行时生成，已忽略）
logs/                           运行日志（app.log / bridge.log，运行时生成，已忽略）
```

## 更新日志

- **2026-12-24**：
  - 新增绿色便携版方案：`启动.bat` / `启动-调试.bat` 与 `app/main.py` 优先使用内置 `runtime/python` 与 `runtime/node/node.exe`（便携模式下跳过品牌 exe 拷贝），新增 `scripts/build_portable.ps1` 构建脚本并发布至 GitHub Releases
  - 完善项目文档：新增整体架构图、脚本设计说明、新旧版本兼容性对比、完整使用指南、HTTP API/环境变量表与日志排查速查
  - 兼容「绿泡泡短剧」小程序 **`2.6.1`** 新版压缩类名前缀（如 `BS--*`、`BW--*`、`BD--*`、`BN--*`）与空 `__wxElement.data`（补齐 `.playlet-drama-ext .current-serialno` 集数回退与 `is_logged_in` / `visited_id` 继承），保留旧版 `2.5.3` 兼容（`BRIDGE_VERSION = 25`）
  - 兼容微信 **`4.2.1.11`** 新版外层启动器 `RadiumWMPF\WeChatAppEx.exe`（新增 `--flue-runtime-dir` 命令行解析与 Frida `flue.dll` 模块路径兜底识别），完整保留旧版本兼容
- **2026-12-23**：
  - 「积分进度」模块各窗口的 `（播放中）` / `（已暂停）` 状态后新增窗口连续运行时间显示（基于 `clickTimestamp`，缺失时回退连接时间，如 `1天22时59分`，`BRIDGE_VERSION = 24`）
- **2026-12-21**：
  - 修复隔天探针清零后因后台旧角标滞留高分导致 `isPausedCheck` 误判、每 5 分钟死循环 `probe` 而不进入 `earn` 上报的问题（`BRIDGE_VERSION = 23`）
  - 修复后台持续 `playing=0` 时 `bg-resume` 日志高频刷屏问题（`30s` 聚合节流），并新增持续 `45s` 卡死自动重载恢复（`120s` 冷却）
  - 自动触发界面“重启”（直连上报后的 `auto-reload`）完成后，自动打开「选集」先切到第 `2` 集、再切回第 `1` 集并关闭弹窗（`BRIDGE_VERSION = 22`）
- **2026-12-17**：
  - 默认 `保活` 周期由 `30` 分钟调整为 `5` 分钟，新增 `WAServiceMainContext` 直连 `reportviewingduration` / `reportbbstaskstatus` 上报与零时长探针，并在直连上报成功后自动触发“重启”（`BRIDGE_VERSION = 21`）
- **2026-12-16**：
  - 控制条顶部新增 `保活 [ ] 分` 输入框（`1 ~ 1440` 分钟，支持 `POST /api/sync_interval` 热更新）
  - 新增 `wx.checkSession` / `wx.login` 会话保活与 `reportviewingduration` / `reportbbstaskstatus` 无侵入调试日志
  - 周期核验新增先短播→暂停探包逻辑，无回包时才临时播放直至完成上报或 `65s` 主动暂停冲刷
- **2026-12-15**：
  - 修复隔天角标仍显示昨日数值时弹窗重置为 `0` 后仍强制暂停的问题，新增弹窗优先读取与过期角标基线抑制
  - 新增周期性角标与弹窗积分对比（差值大于 `1000` 且未达上限时自动恢复播放）
- **2026-12-14**：
  - 顶部新增「重启」按钮与 `POST /api/reload` 接口，原地重载活动视频
  - 增强最小化与后台切出自动续播稳定性；使用独立子进程隔离 Frida 注入器
- **2026-12-11**：
  - 优化 Windows 多环境启动与兼容（Python 3.8+、Node.js 12+、`.venv`/`py` 及 `nvm`/`fnm`/`volta`/`scoop` 等）

## 第三方声明

调试通道实现基于 [WMPFDebugger](https://github.com/evi0s/WMPFDebugger) 与
[wmpf-sign-helper](https://github.com/philoKeeper/wmpf-sign-helper)，均使用 GPLv2。
详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 和 [licenses/WMPFDebugger-LICENSE.txt](licenses/WMPFDebugger-LICENSE.txt)。
