const getPlatform = () => {
    // retval: "windows" | "linux" | "darwin"
    return Process.platform;
}

const getMainModule = (version) => {
    const osPlatform = getPlatform();
    if (osPlatform === 'windows') {
        if (version >= 13331) {
            return Process.findModuleByName("flue.dll");
        }
        return Process.findModuleByName("WeChatAppEx.exe");
    } else if (osPlatform === 'linux') {
        return Process.findModuleByName("WeChatAppEx");
    } else if (osPlatform === 'darwin') {
        return Process.findModuleByName("WeChatAppEx Framework");
    }
};

const patchCDPFilter = (base, config) => {
    // xref: SendToClientFilter OR devtools_message_filter_applet_webview.cc
    // xref: CastToJson
    if (config.CastToJsonHookOffset) {
        // credit: @Redbeanw44602, pr #262
        const osPlatform = getPlatform();
        if (osPlatform === "windows" || osPlatform === "darwin") {
            // TODO: this was not tested on darwin
            const castToJsonFunc = new NativeFunction(
                base.add(config.CastToJsonHookOffset),
                "pointer",
                ["pointer", "pointer"]
            );
            const callback = new NativeCallback(function(thiz, jsonOut, cborInput) {
                castToJsonFunc(jsonOut, cborInput);
                return jsonOut;
            }, "pointer", ["pointer", "pointer", "pointer"]);
            globalThis.__gbCdpCallback = callback;
            Interceptor.replace(base.add(config.CDPFilterHookOffset), callback);
        }
        if (osPlatform === "linux") {
            const castToJsonFunc = new NativeFunction(
                base.add(config.CastToJsonHookOffset),
                "pointer",
                ["pointer", "pointer", "pointer"]
            );
            const callback = new NativeCallback(function (jsonOut, thiz, cborInput, cborLen) {
                castToJsonFunc(jsonOut, cborInput, cborLen)
                return jsonOut
            }, "pointer", ["pointer", "pointer", "pointer", "pointer"]);
            globalThis.__gbCdpCallback = callback;
            Interceptor.replace(base.add(config.CDPFilterHookOffset), callback);
        }
        return;
    }

    // legacy flue fallback
    const offset = config.CDPFilterHookOffset;
    Interceptor.attach(base.add(offset), {
        onLeave(retval_) {
            // see https://github.com/evi0s/WMPFDebugger/pull/262
            const retval = getPlatform() == 'windows'
                ? retval_.readPointer()
                : retval_;
            if (retval.isNull()) return;
            try {
                const val = retval.add(8).readU32();
                send(`[patch] CDP filter on leave, retval+8 = ${val}`);
                if (val === 6) {
                    retval.add(8).writeU32(0x0);
                    send("[patch] CDP filter patched");
                }
            } catch (e) {
                send(`[patch] CDP filter error: ${e}`);
            }
        }
    });
};

const handleOnLoadStart = (a1, config) => {
    let miniappLaunchConfigPtr;
    let remoteDebugConfigPtr;
    let miniappScenePtr;

    const structOffsets = config.MiniAppConfigStructOffsets
        ? config.MiniAppConfigStructOffsets
        : config.SceneOffsets;

    // legacy scene config
    if (config.SceneOffsets) {
        miniappLaunchConfigPtr = a1
            .add(structOffsets[0])
            .readPointer()
            .add(structOffsets[1])
            .readPointer()
            .add(structOffsets[2])
            .readPointer();
        remoteDebugConfigPtr = miniappLaunchConfigPtr
            .add(structOffsets[3])
            .readPointer()
            .add(structOffsets[4])
            .readPointer();

        miniappScenePtr = remoteDebugConfigPtr.add(structOffsets[5]);
    } else {
        // later wmpf builds (win32)
        const launchConfigOffsets = structOffsets.LaunchConfigOffsets;
        const remoteDebugConfigOffsets = structOffsets.RemoteDebugConfigOffsets;
        miniappLaunchConfigPtr = a1
            .add(launchConfigOffsets[0])
            .readPointer()
            .add(launchConfigOffsets[1])
            .readPointer()
            .add(launchConfigOffsets[2])
            .readPointer();
        remoteDebugConfigPtr = miniappLaunchConfigPtr
            .add(remoteDebugConfigOffsets[0])
            .readPointer()
            .add(remoteDebugConfigOffsets[1])
            .readPointer();

        miniappScenePtr = remoteDebugConfigPtr.add(structOffsets.SceneOffset);
    }

    // 1000: from issue #83 <-- will crash the process
    // 1007: from issue #80
    // 1008: from issue #53
    // 1011: scan QR code
    // 1012: recognize QR code from long-pressed image (issue #128)
    // 1027: from issue #78
    // 1035: from issue #78
    // 1037: opened from another mini program
    // 1053: from issue #25
    // 1074: from issue #32
    // 1145: from search
    // 1178: from phone (issue #117)
    // 1256: from recent
    // 1260: from frequently used
    // 1302: from services
    // 1308: minigame?
    const sceneNumberArray = [
        1005, 1007, 1008, 1011, 1012, 1027, 1035, 1037, 1053, 1074, 1145, 1178,
        1256, 1260, 1302, 1308,
    ];
    let sceneValue = -1;
    try {
        sceneValue = miniappScenePtr.readInt();
    } catch (e) {
        send(`[hook] scene read error: ${e}`);
    }
    send(`[hook] scene: ${sceneValue}`);
    // 1000 是已知会崩掉进程的值（上游注释 "from issue #83 <-- will crash the process"），
    // 无条件改写会得到"小程序窗口打不开/白屏"，必须跳过。
    if (sceneValue === 1000) {
        send("[hook] scene 1000 is known-crash, skip");
        return false;
    }
    if (sceneNumberArray.includes(sceneValue)) {
        send("[hook] scene in allow-list");
    } else {
        send("[hook] scene NOT in allow-list, forcing anyway");
    }
    try {
        miniappScenePtr.writeInt(1101);
        send("[hook] hook scene condition -> 1101");
    } catch (e) {
        send(`[hook] scene write error: ${e}`);
    }

    if (config.SceneOffsets) {
        // legacy path, we are done here
        return true;
    }

    // setup the websocket back connection URL for new flue builds
    // it's now adjustable as well :)
    const websocketUrl = "ws://127.0.0.1:9421";
    const websocketUrlStringPtr = miniappLaunchConfigPtr
            .add(structOffsets.WebSocketURLStringOffset);
    const stringMarker = websocketUrlStringPtr.add(23).readS8();
    if (stringMarker < 0) {
        // long representation: { data pointer, length, capacity | high bit }.
        websocketUrlStringPtr.readPointer().writeUtf8String(websocketUrl);
        websocketUrlStringPtr.add(8).writeU64(websocketUrl.length);
    } else {
        // short representation: 23 inline bytes followed by a one-byte length.
        if (websocketUrl.length > 22) {
            throw new Error(`websocketUrl too long for inline SSO: ${websocketUrl.length}`);
        }
        websocketUrlStringPtr.writeUtf8String(websocketUrl);
        websocketUrlStringPtr.add(23).writeU8(websocketUrl.length);
    }
    send(`[hook] websocket url -> ${websocketUrl}`);

    const remoteDebugModePtr = remoteDebugConfigPtr
            .add(structOffsets.RemoteDebugModeOffset);
    send(`[hook] remote debug mode: ${remoteDebugModePtr.readInt()} -> 1`);
    remoteDebugModePtr.writeInt(1);
    return true;
};

const patchClassicDevtools = (base, config) => {
    // WMPF 14315 already targets ws://localhost:9421. OnLoadStart only calls the
    // devtools starter when its bool argument is 1, and that starter returns
    // immediately unless the object flag at +0x29 is 1. Force both. Do not rewrite
    // the scene struct; that path crashes this version.
    const flagOffset = config.ClassicDebugFlagOffset || 0x29;
    Interceptor.attach(base.add(config.LoadStartHookOffset), {
        onEnter(args) {
            const enabled = args[1].and(0xff).toInt32() === 1;
            send(`[hook] classic OnLoadStart this=${args[0]} flag=${enabled ? 1 : 0}`);
            if (!enabled) {
                args[1] = args[1].and(ptr("0xffffffffffffff00")).or(1);
            }
        },
    });
    Interceptor.attach(base.add(config.ClassicDevtoolsOffset), {
        onEnter(args) {
            try {
                if (!args[0].isNull()) {
                    args[0].add(flagOffset).writeU8(1);
                    send("[hook] classic devtools enabled");
                }
            } catch (e) {
                send(`[hook] classic debug flag error: ${e}`);
            }
        },
    });
};

const patchOnLoadStart = (base, config) => {
    // xref: AppletIndexContainer::OnLoadStart
    Interceptor.attach(base.add(config.LoadStartHookOffset), {
        onEnter(args) {
            send(
                `[inteceptor] AppletIndexContainer::OnLoadStart onEnter, ` +
                `indexContainer.this: ${args[0]}`,
            );
            // Skip known-crash scene 1000 before mutating debug_flag.
            if (!handleOnLoadStart(args[0], config)) {
                return;
            }
            // write debug_flag to 0x1
            if (args[1].and(0xff).toInt32() !== 1) {
                args[1] = args[1].and(ptr("0xffffffffffffff00")).or(1);
            }
        },
        onLeave(retval) {
            // do nothing
        },
    });
};

const parseConfig = () => {
    const rawConfig = `@@CONFIG@@`;
    if (rawConfig.includes("@@")) {
        // test addresses
        return {
            Version: 18955,
            LoadStartHookOffset: "0x25B52C0",
            CDPFilterHookOffset: "0x30248B0",
            SceneOffsets: [1408, 1344, 488],
        };
    }
    return JSON.parse(rawConfig);
};

const main = () => {
    const config = parseConfig();
    const deadline = Date.now() + 10000;

    const tryInstall = () => {
        const mainModule = getMainModule(config.Version);
        if (!mainModule) {
            if (Date.now() < deadline) {
                setTimeout(tryInstall, 100);
                return;
            }
            send({ type: "hook-error", error: "target module not loaded within 10s" });
            return;
        }
        try {
            if (config.ClassicDevtoolsOffset) {
                patchClassicDevtools(mainModule.base, config);
            } else {
                patchOnLoadStart(mainModule.base, config);
            }
            // The CDP filter patch crashes on WMPF 26514; Runtime.evaluate works without it.
            send({ type: "hook-ready" });
        } catch (e) {
            send({ type: "hook-error", error: e && e.stack ? e.stack : String(e) });
        }
    };

    tryInstall();
};

main();
