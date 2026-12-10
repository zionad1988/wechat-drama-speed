# 绿泡泡短剧倍速

PC 微信小程序「绿泡泡短剧」的视频播放倍速控制插件。

## 功能

- 悬浮控制条：0.01x / 0.0625x / 0.1x / 0.5x / 1x / 1.5x / 2x / 3x / 5x / 10x 一键切换
- 精确输入框：可直接输入 `0.01` ~ `10` 之间的任意倍速（支持 4 位小数），回车生效
- `＋ / －` 按 0.01 步进，范围 0.01x ~ 10x
- 默认倍速 `0.0625x`；新打开的短剧窗口会自动应用默认倍速
- 全局快捷键：`Ctrl+Alt+↑` 加速、`Ctrl+Alt+↓` 减速（每次 0.1）、`Ctrl+Alt+0` 重置 1x
- 自动保持：切换剧集、自动连播、重新加载视频后继续应用当前倍速
- 极慢模式：`0.01x ~ 0.0624x` 低于 Chromium 原生最小倍速，插件自动切换为逐帧慢放（无音频）；`0.0625x` 起为原生有声播放
- 支持同时打开多个「绿泡泡短剧」窗口（多个微信账号时分别生效）
- 记住上次使用的倍速和窗口位置

## 启动

1. 确保微信已登录。
2. 双击桌面快捷方式「绿泡泡短剧倍速」或本目录的 `启动.bat`，会出现一个深色悬浮控制条。
3. 在微信里打开「绿泡泡短剧」。
   - 如果短剧窗口在启动插件之前就已经打开，请先关闭该窗口，再从微信搜索“绿泡泡短剧”重新打开一次，让插件接上调试通道。
4. 点击控制条上的倍速按钮即可。之后切换剧集会自动保持。

关闭控制条窗口即可退出插件。

## 环境要求

- Windows 10/11 x64
- Python 3.10+（当前机器为 3.14）
- Node.js 20+
- Python 依赖：`frida`、`psutil`、`pywin32`
- 项目已自带 `node_modules`（`ws`、`protobufjs`）

如换机器或依赖丢失，在项目目录执行：

```bat
pip install -r requirements.txt
npm install
```

## 原理

PC 微信的小程序运行在 `WeChatAppEx.exe`（WMPF，Chromium + V8）中。插件通过 Frida 在微信小程序主进程里加载 WMPF 调试钩子，使小程序以调试模式连接本地 `ws://127.0.0.1:9421`，再把私有 RemoteDebug 协议转换成标准 CDP。随后在页面执行上下文中找到 `<video>` 并设置：

```js
video.playbackRate = 2.0;
```

同时注入一个轻量定时器持续保持倍速，因此切集或播放器重建后仍然生效。插件不修改微信安装目录里的任何文件，注入只发生在内存中。

## 常见问题

**控制条显示“等待短剧窗口…”**

在微信里打开「绿泡泡短剧」。如果已经打开着，请关闭短剧窗口后重新打开一次（插件需要在窗口启动时接入调试通道）。

**显示“后台服务启动失败”**

确认已安装 Node.js，并且项目目录下存在 `node_modules`。可双击 `启动-调试.bat` 查看控制台报错，日志在 `logs\` 下。

**显示“缺少依赖”**

执行 `pip install -r requirements.txt`。

**微信升级后第一次使用会慢十几秒**

WMPF 版本变化后，插件会自动扫描并适配新的函数偏移，第一次注入可能需要 15~30 秒。适配结果会缓存到 `frida\addresses.<版本>.json`。

**杀毒软件提示风险**

插件会向微信小程序进程注入 Frida 代码，部分安全软件会拦截。需要将本目录或 `python.exe` 加入白名单。

## 目录说明

```
启动.bat                 普通启动（无控制台窗口）
启动-调试.bat            带控制台启动，便于排查
app/main.py              悬浮控制条 + Frida 注入器
server/bridge.cjs        WMPF RemoteDebug ⇄ CDP 桥接、本地 HTTP API
server/third-party/      微信 RemoteDebug 协议实现（来自微信开发者工具）
frida/hook_nofilter.js   WMPF 调试钩子
frida/autodetect_win32.js 新版本偏移自动探测
frida/addresses.26514.json 当前 WMPF 版本偏移缓存
logs/                    运行日志
```

## 第三方声明

调试通道实现基于 [WMPFDebugger](https://github.com/evi0s/WMPFDebugger) 与
[wmpf-sign-helper](https://github.com/philoKeeper/wmpf-sign-helper)，均使用 GPLv2。
详见 `THIRD_PARTY_NOTICES.md` 和 `licenses/WMPFDebugger-LICENSE.txt`。
