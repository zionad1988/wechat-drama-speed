'use strict';

const http = require('http');
const { WebSocketServer, WebSocket } = require('ws');
const codex = require('./third-party/RemoteDebugCodex.js');
const proto = require('./third-party/WARemoteDebugProtobuf.js');

const DEBUG_PORT = Number(process.env.GB_DEBUG_PORT || 9421);
const CDP_PORT = Number(process.env.GB_CDP_PORT || 62000);
const HTTP_PORT = Number(process.env.GB_HTTP_PORT || 62010);
const BRIDGE_VERSION = 25;
const PARENT_PID = Number(process.env.GB_PARENT_PID || 0);
const TARGET_APPID = 'wx404dde55fb12df78'; // 绿泡泡短剧
const MIN_RATE = 0.01;
const MAX_RATE = 10.0;
const DEFAULT_RATE = 1.0;
const DEFAULT_LOOP = true;
const DEFAULT_MUTE = true;
const DEFAULT_POPCORN_LIMIT = 38000;
const RESET_CONFIRM_TICKS = 2;
const DEFAULT_SYNC_INTERVAL_MINUTES = 5;
const SYNC_INTERVAL_MIN = 1;
const SYNC_INTERVAL_MAX = 1440;
const POPCORN_COMPARE_INTERVAL_MS = DEFAULT_SYNC_INTERVAL_MINUTES * 60 * 1000;
const POPCORN_COMPARE_DIFF_THRESHOLD = 1000;
const KEEPALIVE_INTERVAL_MS = 10 * 60 * 1000;
const DIRECT_REPORT_RECENT_GRACE_MS = 15 * 1000;
const BG_ZERO_LOG_INTERVAL_MS = 30 * 1000;
const STUCK_BG_RELOAD_AFTER_MS = 45 * 1000;
const STUCK_BG_RELOAD_COOLDOWN_MS = 120 * 1000;
const SYNC_PULSE_PLAY_MS = 2500;
const SYNC_PULSE_PLAY_MAX_MS = 5000;
const SYNC_PULSE_WAIT_MS = 4000;
const SYNC_PLAY_FLUSH_MS = 65 * 1000;
const SYNC_PLAY_TIMEOUT_MS = 90 * 1000;
const SYNC_PLAY_SETTLE_MS = 1200;

function firstDefined() {
  for (let i = 0; i < arguments.length; i++) {
    if (arguments[i] !== null && arguments[i] !== undefined) return arguments[i];
  }
  return undefined;
}

function clampPopcornLimit(raw) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return null;
  const v = Math.floor(n);
  if (v < 1 || v > 100000000) return null;
  return v;
}

function clampSyncInterval(raw) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return null;
  const v = Math.floor(n);
  if (v < SYNC_INTERVAL_MIN || v > SYNC_INTERVAL_MAX) return null;
  return v;
}

let desiredRate = Number.isFinite(Number(process.env.GB_INIT_RATE))
  ? Math.round(Math.min(MAX_RATE, Math.max(MIN_RATE, Number(process.env.GB_INIT_RATE))) * 10000) / 10000
  : DEFAULT_RATE;
let desiredLoop = firstDefined(parseBoolFlag(process.env.GB_INIT_LOOP), DEFAULT_LOOP);
let desiredMute = firstDefined(parseBoolFlag(process.env.GB_INIT_MUTE), DEFAULT_MUTE);
let popcornLimit = firstDefined(
  clampPopcornLimit(firstDefined(process.env.GB_INIT_POPCORN_LIMIT, process.env.GB_POPCORN_LIMIT)),
  DEFAULT_POPCORN_LIMIT,
);
let syncIntervalMinutes = firstDefined(
  clampSyncInterval(process.env.GB_INIT_SYNC_INTERVAL_MINUTES),
  DEFAULT_SYNC_INTERVAL_MINUTES,
);
function syncIntervalMs() {
  return syncIntervalMinutes * 60 * 1000;
}
let outerSeq = 0;
let cdpIdSeq = 100000;
let connSeq = 0;

const miniapps = new Set();
const externalCdpClients = new Set();

const log = (...args) => {
  const ts = new Date().toISOString().slice(11, 19);
  console.log(ts, ...args);
};

function encodeCdp(text) {
  const wrapped = codex.wrapDebugMessageData(
    { jscontext_id: '', op_id: Math.round(100 * Math.random()), payload: text },
    'chromeDevtools',
    0,
  );
  return proto.mmbizwxadevremote.WARemoteDebug_DebugMessage.encode({
    seq: ++outerSeq,
    category: 'chromeDevtools',
    data: wrapped.buffer,
    compressAlgo: 0,
    originalSize: wrapped.originalSize,
  }).finish();
}

function safeParse(text) {
  try { return JSON.parse(text); } catch { return null; }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function cstDateString(ms = Date.now()) {
  return new Date(ms + 8 * 3600 * 1000).toISOString().slice(0, 10).replace(/-/g, '');
}

function bumpResumeToken(conn) {
  const nowToken = Date.now();
  conn.resumeToken = nowToken > conn.resumeToken ? nowToken : conn.resumeToken + 1;
  return conn.resumeToken;
}

class MiniappConnection {
  constructor(ws) {
    this.ws = ws;
    this.id = Math.random().toString(16).slice(2, 8);
    this.connSeq = ++connSeq;
    this.slot = null;
    this.pending = new Map();
    this.videoCtx = new Set();
    this.popcornCtx = new Set();
    this.knownCtx = new Set();
    this.maxContextId = 12;
    this.appid = null;
    this.appidCheckedAt = 0;
    this.appVersion = '';
    this.deviceVersion = '';
    this.appInfoCheckedAt = 0;
    this.connectedAt = Date.now();
    this.launchAt = 0;
    this.launchAtCheckedAt = 0;
    this.mainCtx = null;
    this.appServiceCtx = null;
    this.serviceCtxCheckedAt = 0;
    this.netHookInstalled = false;
    this.netEventSeq = 0;
    this.lastKeepAliveAt = 0;
    this.lastKeepAliveOk = null;
    this.lastPeriodicReportAt = 0;
    this.lastViewingReportAt = 0;
    this.lastReportActivityAt = 0;
    this.serverPopcorn = null;
    this.syncPlayCheck = null;
    this.pendingBbsReport = null;
    this.videoCount = 0;
    this.playingCount = 0;
    this.popcornScore = null;
    this.popcornSource = null;
    this.popcornUpdatedAt = 0;
    this.tagPopcornScore = null;
    this.dialogPopcornScore = null;
    this.lastDialogCompareScore = null;
    this.lastDialogCompareAt = 0;
    this.staleTagBaseline = null;
    this.dialogAtStaleBaseline = null;
    this.staleUnderLimitTag = null;
    this.userNickname = null;
    this.userAvatarUrl = null;
    this.pausedByLimit = false;
    this.belowLimitStreak = 0;
    this.resumeToken = 0;
    this.reloadToken = 0;
    this.lastFullScan = 0;
    this.lastSeen = Date.now();
    this.ready = false;
    this.lastLoggedPlaying = null;
    this.stuckBgZeroSince = 0;
    this.lastBgZeroLogAt = 0;
    this.bgZeroSuppressedCount = 0;
    this.lastStuckReloadAt = 0;
  }

  sendCdp(method, params, timeoutMs = 2500) {
    return new Promise((resolve) => {
      if (this.ws.readyState !== WebSocket.OPEN) {
        resolve({ ok: false, error: 'not-connected' });
        return;
      }
      const id = ++cdpIdSeq;
      const timer = setTimeout(() => {
        this.pending.delete(id);
        resolve({ ok: false, error: 'timeout' });
      }, timeoutMs);
      this.pending.set(id, (msg) => {
        clearTimeout(timer);
        if (msg.error) {
          resolve({ ok: false, error: msg.error.message || String(msg.error) });
          return;
        }
        resolve({ ok: true, result: msg.result || {} });
      });
      try {
        this.ws.send(encodeCdp(JSON.stringify({ id, method, params })), { binary: true });
      } catch (e) {
        clearTimeout(timer);
        this.pending.delete(id);
        resolve({ ok: false, error: String(e) });
      }
    });
  }

  async evaluate(expression, contextId, timeoutMs = 2500) {
    const r = await this.sendCdp('Runtime.evaluate', {
      expression,
      contextId,
      returnByValue: true,
      awaitPromise: true,
    }, timeoutMs);
    if (!r.ok) return r;
    const result = r.result || {};
    if (result.exceptionDetails) {
      const desc = result.exceptionDetails.exception && result.exceptionDetails.exception.description;
      return { ok: false, error: desc || 'javascript-exception' };
    }
    return { ok: true, value: result.result ? result.result.value : undefined };
  }
}

function onMiniappMessage(conn, data) {
  conn.lastSeen = Date.now();
  let decoded;
  try {
    decoded = proto.mmbizwxadevremote.WARemoteDebug_DebugMessage.decode(data);
  } catch (e) {
    log('[miniapp] decode error', e.message);
    return;
  }
  let unwrapped;
  try {
    unwrapped = codex.unwrapDebugMessageData(decoded);
  } catch (e) {
    log('[miniapp] unwrap error', e.message);
    return;
  }
  if (!unwrapped) return;
  if (unwrapped.category === 'chromeDevtoolsResult') {
    const payload = String(unwrapped.data.payload);
    const msg = safeParse(payload);
    if (msg && typeof msg.id === 'number' && conn.pending.has(msg.id)) {
      const fn = conn.pending.get(msg.id);
      conn.pending.delete(msg.id);
      fn(msg);
    } else if (msg && msg.method === 'Runtime.executionContextCreated' && msg.params && msg.params.context) {
      const cid = Number(msg.params.context.id);
      if (Number.isInteger(cid) && cid > 0) {
        conn.knownCtx.add(cid);
        if (cid > conn.maxContextId) conn.maxContextId = Math.min(128, cid);
        conn.lastFullScan = 0;
      }
    } else if (msg && msg.method === 'Runtime.executionContextDestroyed' && msg.params) {
      const cid = Number(msg.params.executionContextId);
      conn.knownCtx.delete(cid);
      conn.videoCtx.delete(cid);
      conn.popcornCtx.delete(cid);
      if (cid === conn.mainCtx) {
        conn.mainCtx = null;
        conn.netHookInstalled = false;
      }
      if (cid === conn.appServiceCtx) {
        conn.appServiceCtx = null;
      }
    }
    for (const client of externalCdpClients) {
      if (client.readyState === WebSocket.OPEN) client.send(payload);
    }
    return;
  }
  if (unwrapped.category === 'setupContext') {
    conn.ready = true;
    log(`[miniapp:${conn.id}] setupContext`);
  }
}

let debugWss = null;
let cdpWss = null;

function startServers() {
  debugWss = new WebSocketServer({ host: '127.0.0.1', port: DEBUG_PORT });
  debugWss.on('error', (e) => {
    log(`[debug] server error: ${e.message}`);
    process.exit(1);
  });
  debugWss.on('connection', (ws) => {
    const conn = new MiniappConnection(ws);
    miniapps.add(conn);
    log(`[miniapp:${conn.id}] connected (total=${miniapps.size})`);
    ws.on('message', (data) => onMiniappMessage(conn, data));
    ws.on('error', (e) => log(`[miniapp:${conn.id}] error`, e.message));
    ws.on('close', () => {
      miniapps.delete(conn);
      for (const fn of conn.pending.values()) {
        try { fn({ error: { message: 'closed' } }); } catch {}
      }
      conn.pending.clear();
      log(`[miniapp:${conn.id}] disconnected (total=${miniapps.size})`);
    });
  });
  log(`[debug] ws://127.0.0.1:${DEBUG_PORT}`);

  // Optional CDP proxy for advanced users / devtools
  cdpWss = new WebSocketServer({ host: '127.0.0.1', port: CDP_PORT });
  cdpWss.on('error', (e) => {
    log(`[cdp] server error (disabled): ${e.message}`);
  });
  cdpWss.on('connection', (ws) => {
    externalCdpClients.add(ws);
    ws.on('error', (e) => log('[cdp] client error', e.message));
    ws.on('message', (data) => {
      const text = data.toString();
      let encoded;
      try {
        encoded = encodeCdp(text);
      } catch (e) {
        log('[cdp] encode error', e.message);
        return;
      }
      for (const conn of miniapps) {
        if (conn.ws.readyState === WebSocket.OPEN) {
          try {
            conn.ws.send(encoded, { binary: true });
          } catch (e) {
            log(`[miniapp:${conn.id}] cdp forward error`, e.message);
          }
        }
      }
    });
    ws.on('close', () => externalCdpClients.delete(ws));
  });
  log(`[cdp] ws://127.0.0.1:${CDP_PORT}`);
}

const POPCORN_READERS_JS = `
    function parseDigits(text) {
      var s = String(text || '').replace(/\\s+/g, '');
      if (!/^\\d+$/.test(s)) return null;
      var n = Number(s);
      return Number.isFinite(n) && n >= 0 ? Math.floor(n) : null;
    }
    function queryFirst(root, sels) {
      if (!root || !root.querySelector) return null;
      for (var i = 0; i < sels.length; i++) {
        var el = root.querySelector(sels[i]);
        if (el) return el;
      }
      return null;
    }
    function queryAllFirst(root, sels) {
      if (!root || !root.querySelectorAll) return [];
      for (var i = 0; i < sels.length; i++) {
        var els = root.querySelectorAll(sels[i]);
        if (els && els.length > 0) return els;
      }
      return [];
    }
    function readTagPopcorn() {
      if (typeof document === 'undefined') return null;
      var tags = document.querySelectorAll('wx-third-biz-tag');
      for (var i = 0; i < tags.length; i++) {
        var tag = tags[i];
        var labelEl = queryFirst(tag, ['.biz-tag--ellipsis', '[class*="--ellipsis"]']);
        var labelTxt = labelEl ? (labelEl.textContent || '') : (tag.textContent || '');
        if (labelTxt.indexOf('爆米花') === -1 && labelTxt.indexOf('已得') === -1) continue;
        var numEls = queryAllFirst(tag, ['.biz-tag--number', '[class*="--number"]']);
        if (numEls && numEls.length > 0) {
          var buf = '';
          for (var j = 0; j < numEls.length; j++) {
            var nCls = typeof numEls[j].className === 'string' ? numEls[j].className : '';
            if (nCls.indexOf('--number-cnt') !== -1) continue;
            buf += (numEls[j].textContent || '').trim();
          }
          var parsed = parseDigits(buf);
          if (parsed !== null) return parsed;
        }
        var w = tag.__wxElement;
        if (w && w.data && typeof w.data.count === 'number' && Number.isFinite(w.data.count) && w.data.count >= 0) {
          return Math.floor(w.data.count);
        }
        var tagMatch = String(tag.textContent || '').match(/已得\\s*(\\d+)/);
        if (tagMatch) {
          var tp = parseDigits(tagMatch[1]);
          if (tp !== null) return tp;
        }
      }
      return null;
    }
    function isDialogHidden(dlg) {
      var dw = dlg && dlg.__wxElement;
      if (dw && dw.data && dw.data.showDetailDialog === false) return true;
      if (queryFirst(dlg, ['.screen--fade-out, .screen--slide-down', '[class*="--fade-out"], [class*="--slide-down"]'])) return true;
      return false;
    }
    function readDialogPopcorn() {
      if (typeof document === 'undefined') return null;
      var dlgs = document.querySelectorAll('wx-third-biz-dialog');
      for (var k = 0; k < dlgs.length; k++) {
        var dlg = dlgs[k];
        if (isDialogHidden(dlg)) continue;
        var dLabel = queryFirst(dlg, ['.biz-dialog--label', '[class*="--label"]']);
        var dLabelTxt = dLabel ? (dLabel.textContent || '') : '';
        if (dLabelTxt.indexOf('爆米花') !== -1) {
          var dNum = queryFirst(dlg, ['.biz-dialog--number', '[class*="--number"]']);
          if (dNum) {
            var dp = parseDigits(dNum.textContent || '');
            if (dp !== null) return dp;
          }
          if (dLabel && dLabel.nextElementSibling) {
            var dsp = parseDigits(dLabel.nextElementSibling.textContent || '');
            if (dsp !== null) return dsp;
          }
        }
        var dw = dlg.__wxElement;
        if (dw && dw.data && dw.data.showDetailDialog !== false &&
            typeof dw.data.count === 'number' && Number.isFinite(dw.data.count) && dw.data.count >= 0) {
          return Math.floor(dw.data.count);
        }
        var dlgText = dlg.innerText || dlg.textContent || '';
        var dm = dlgText.match(/今日获得爆米花\\s*(\\d+)/);
        if (dm) {
          var dmp = parseDigits(dm[1]);
          if (dmp !== null) return dmp;
        }
      }
      var panels = queryAllFirst(document, [
        '.biz-dialog--third-biz-detail-panel, .biz-dialog--label',
        '[class*="--third-biz-detail-panel"], [class*="--label"]'
      ]);
      for (var m = 0; m < panels.length; m++) {
        var panel = panels[m];
        var ownerDlg = panel.closest ? panel.closest('wx-third-biz-dialog') : null;
        if (ownerDlg && isDialogHidden(ownerDlg)) continue;
        var pt = (panel.innerText || panel.textContent || '');
        var match = pt.match(/今日获得爆米花\\s*(\\d+)/);
        if (match) {
          var mp = parseDigits(match[1]);
          if (mp !== null) return mp;
        }
        var isLabelEl = (panel.classList && panel.classList.contains('biz-dialog--label')) ||
          (typeof panel.className === 'string' && panel.className.indexOf('--label') !== -1);
        if (isLabelEl && pt.indexOf('今日获得爆米花') !== -1 && panel.nextElementSibling) {
          var sp = parseDigits(panel.nextElementSibling.textContent || '');
          if (sp !== null) return sp;
        }
      }
      return null;
    }
    function readPopcorn() {
      var tagScore = readTagPopcorn();
      var dialogScore = readDialogPopcorn();
      if (tagScore === null && dialogScore === null) return null;
      return {
        score: dialogScore !== null ? dialogScore : tagScore,
        source: dialogScore !== null ? 'dialog' : 'tag',
        tagScore: tagScore,
        dialogScore: dialogScore
      };
    }
`;

const DISPATCH_TAP_JS = `
    function dispatchTap(el, yRatio) {
      if (!el) return false;
      var r = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
      var cx = r && r.width > 0 ? (r.left + r.width / 2) : 20;
      var cy = r && r.height > 0
        ? (r.top + (typeof yRatio === 'number' ? Math.max(10, Math.min(50, r.height * yRatio)) : r.height / 2))
        : 20;
      ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(type) {
        var ev;
        if (type.indexOf('pointer') === 0 && typeof PointerEvent === 'function') {
          ev = new PointerEvent(type, {
            bubbles: true, cancelable: true, view: window,
            clientX: cx, clientY: cy, pointerId: 1, isPrimary: true,
            button: 0, buttons: type.indexOf('down') !== -1 ? 1 : 0
          });
        } else {
          ev = new MouseEvent(type, {
            bubbles: true, cancelable: true, view: window,
            clientX: cx, clientY: cy,
            button: 0, buttons: type === 'mousedown' ? 1 : 0
          });
        }
        el.dispatchEvent(ev);
      });
      return true;
    }
`;

function readPopcornOnlyExpression() {
  return `(function(){
    ${POPCORN_READERS_JS}
    return readPopcorn();
  })()`;
}

function openPopcornDialogExpression() {
  return `(function(){
    if (typeof document === 'undefined') return { ok: false, reason: 'no-document' };
    ${POPCORN_READERS_JS}
    ${DISPATCH_TAP_JS}
    if (readDialogPopcorn() !== null) return { ok: true, alreadyOpen: true };
    var tags = document.querySelectorAll('wx-third-biz-tag');
    var target = null;
    for (var i = 0; i < tags.length; i++) {
      var tag = tags[i];
      var labelEl = queryFirst(tag, ['.biz-tag--ellipsis', '[class*="--ellipsis"]']);
      var labelTxt = labelEl ? (labelEl.textContent || '') : (tag.textContent || '');
      if (labelTxt.indexOf('爆米花') === -1 && labelTxt.indexOf('已得') === -1) continue;
      target = queryFirst(tag, ['.biz-tag--tag-cnt', '[class*="--tag-cnt"]']) || tag;
      break;
    }
    if (!target) return { ok: false, reason: 'no-tag' };
    var rect = target.getBoundingClientRect ? target.getBoundingClientRect() : null;
    if (!rect || rect.width <= 0 || rect.height <= 0) return { ok: false, reason: 'no-visible-tag' };
    dispatchTap(target);
    return { ok: true, alreadyOpen: false };
  })()`;
}

function closePopcornDialogExpression() {
  return `(function(){
    if (typeof document === 'undefined') return { stillOpen: false };
    ${DISPATCH_TAP_JS}
    function qFirst(root, sels) {
      if (!root || !root.querySelector) return null;
      for (var j = 0; j < sels.length; j++) {
        var el = root.querySelector(sels[j]);
        if (el) return el;
      }
      return null;
    }
    var dlgs = document.querySelectorAll('wx-third-biz-dialog');
    var openDlg = null;
    for (var i = 0; i < dlgs.length; i++) {
      var d = dlgs[i];
      var dw = d.__wxElement;
      if (dw && dw.data && dw.data.showDetailDialog === false && !dw.data.showRuleDialog) continue;
      var hasFlagOpen = !!(dw && dw.data && (dw.data.showDetailDialog === true || dw.data.showRuleDialog));
      if (!hasFlagOpen && !qFirst(d, ['.screen--mask', '[class*="--mask"]', '.screen--header', '[class*="--header"]', '[class*="--third-biz-detail-panel"]'])) continue;
      openDlg = d;
      break;
    }
    if (!openDlg) return { stillOpen: false };
    if (qFirst(openDlg, ['.screen--fade-out, .screen--slide-down', '[class*="--fade-out"], [class*="--slide-down"]'])) return { stillOpen: false };
    var mask = qFirst(openDlg, ['.screen--mask', '[class*="--mask"]', '.screen--header', '[class*="--header"]']);
    if (!mask) return { stillOpen: true };
    dispatchTap(mask, 0.1);
    return { stillOpen: true };
  })()`;
}

function cycleEpisodesExpression(firstSerial = 2, secondSerial = 1) {
  const firstStr = JSON.stringify(String(firstSerial));
  const secondStr = JSON.stringify(String(secondSerial));
  const firstNum = Math.floor(Number(firstSerial)) || 0;
  const secondNum = Math.floor(Number(secondSerial)) || 0;
  return `(function(){
    if (typeof document === 'undefined' || !document.body) {
      return Promise.resolve({ ok: false, reason: 'no-document' });
    }
    ${DISPATCH_TAP_JS}
    function wait(ms) {
      return new Promise(function(resolve) { setTimeout(resolve, ms); });
    }
    function waitFor(fn, maxMs, stepMs) {
      var start = Date.now();
      return new Promise(function(resolve) {
        function check() {
          var val = null;
          try { val = fn(); } catch (e) {}
          if (val || Date.now() - start >= maxMs) {
            resolve(val);
            return;
          }
          setTimeout(check, stepMs);
        }
        check();
      });
    }
    function getBodyData() {
      return document.body && document.body.__wxElement && document.body.__wxElement.data ? document.body.__wxElement.data : null;
    }
    function readSerialNo() {
      var bd = getBodyData();
      if (bd && typeof bd.serialNo === 'number' && isFinite(bd.serialNo)) return Math.floor(bd.serialNo);
      var extCur = document.querySelector('.playlet-drama-ext .current-serialno') || document.querySelector('.playlet-drama-ext');
      if (extCur) {
        var m = String(extCur.textContent || '').match(/第\\s*(\\d+)\\s*集/);
        if (m) return Math.floor(Number(m[1]));
      }
      return null;
    }
    function findSerialItem(targetStr) {
      var dlg = document.querySelector('wx-select-drama-dialog');
      if (!dlg) return null;
      var items = dlg.querySelectorAll('wx-view');
      for (var i = 0; i < items.length; i++) {
        var el = items[i];
        var cls = typeof el.className === 'string' ? el.className : '';
        if (cls.indexOf('--serial-item') === -1) continue;
        if (cls.indexOf('--serial-item-inner') !== -1) continue;
        if ((el.textContent || '').trim() === targetStr) return el;
      }
      return null;
    }
    function isEpDialogOpen() {
      var bd = getBodyData();
      if (bd && typeof bd.showSelectDramaDialog === 'boolean') return bd.showSelectDramaDialog;
      return !!findSerialItem(${firstStr}) || !!findSerialItem(${secondStr});
    }
    function closeIfOpen() {
      if (!isEpDialogOpen()) return Promise.resolve(false);
      var dlg = document.querySelector('wx-select-drama-dialog');
      var mask = dlg && (dlg.querySelector('[class*="mask"]') || dlg.querySelector('[class*="close"]'));
      if (mask) dispatchTap(mask);
      return waitFor(function(){ return !isEpDialogOpen(); }, 600, 120).then(function(closed){ return !!closed; });
    }
    function openAndFind(targetStr) {
      var found = isEpDialogOpen() ? findSerialItem(targetStr) : null;
      if (found) return Promise.resolve(found);
      var ext = document.querySelector('.playlet-drama-ext');
      if (!ext) return Promise.resolve(null);
      if (!isEpDialogOpen()) dispatchTap(ext);
      return waitFor(function(){ return findSerialItem(targetStr); }, 1200, 120);
    }
    function selectOne(targetStr, targetNum, settleMs) {
      return openAndFind(targetStr).then(function(item) {
        if (!item) return { tapped: false, serialNo: readSerialNo() };
        dispatchTap(item);
        return waitFor(function(){ return readSerialNo() === targetNum; }, 1500, 120).then(function() {
          return wait(settleMs);
        }).then(function() {
          return { tapped: true, serialNo: readSerialNo() };
        });
      });
    }

    var extEntry = document.querySelector('.playlet-drama-ext');
    if (!extEntry && !isEpDialogOpen()) {
      return Promise.resolve({ ok: false, reason: 'no-ep-entry' });
    }
    var initialSerial = readSerialNo();
    var firstRes = null;
    var secondRes = null;
    return selectOne(${firstStr}, ${firstNum}, 350).then(function(r1) {
      firstRes = r1;
      if (!r1.tapped) {
        return closeIfOpen().then(function() {
          return { ok: false, reason: 'no-ep-' + ${firstStr}, initialSerial: initialSerial, afterFirst: r1.serialNo, afterSecond: null, dialogOpen: isEpDialogOpen() };
        });
      }
      return selectOne(${secondStr}, ${secondNum}, 250).then(function(r2) {
        secondRes = r2;
        return closeIfOpen().then(function() {
          var serialOk = (firstRes.serialNo === null && secondRes.serialNo === null) ||
            (firstRes.serialNo === ${firstNum} && secondRes.serialNo === ${secondNum});
          return {
            ok: !!(r2.tapped && serialOk),
            reason: !r2.tapped ? ('no-ep-' + ${secondStr}) : (serialOk ? 'ok' : 'serial-mismatch'),
            initialSerial: initialSerial,
            afterFirst: firstRes.serialNo,
            afterSecond: secondRes.serialNo,
            dialogOpen: isEpDialogOpen()
          };
        });
      });
    });
  })()`;
}

async function cycleEpisodesTwoThenOne(conn, primaryCid) {
  const candidates = [];
  if (primaryCid !== null && primaryCid !== undefined) candidates.push(primaryCid);
  for (const cid of [...conn.videoCtx, ...conn.popcornCtx]) {
    if (!candidates.includes(cid)) candidates.push(cid);
  }
  if (candidates.length === 0) return { ok: false, reason: 'no-ctx' };
  const expr = cycleEpisodesExpression(2, 1);
  let lastFail = null;
  for (const cid of candidates) {
    const r = await conn.evaluate(expr, cid, 7500);
    if (!r.ok) {
      lastFail = { ok: false, reason: r.error || 'eval-failed' };
      continue;
    }
    const val = r.value;
    if (!val || typeof val !== 'object') {
      lastFail = { ok: false, reason: 'empty-result' };
      continue;
    }
    if (val.reason === 'no-ep-entry' || val.reason === 'no-document') {
      lastFail = val;
      continue;
    }
    return val;
  }
  return lastFail || { ok: false, reason: 'no-ep-entry' };
}

function agentExpression(rate, loop, mute, forcePause = false, resumeToken = 0, reloadToken = 0) {
  const r = Number(rate);
  const l = Boolean(loop);
  const m = Boolean(mute);
  const fp = Boolean(forcePause);
  const rt = Number(resumeToken) || 0;
  const rlt = Number(reloadToken) || 0;
  return `(function(){
    var R = ${r};
    var L = ${l};
    var M = ${m};
    var FP = ${fp};
    var RT = ${rt};
    var RLT = ${rlt};
    var NATIVE_MIN = 0.0625;
    var S = globalThis.__GB_SPEED__ || (globalThis.__GB_SPEED__ = {
      rate: R, loop: L, mute: M, forcePause: FP, lastResumeToken: 0, lastReloadToken: 0,
      hiddenAt: 0, onVisChange: null, timer: null, vids: new WeakMap(),
      bgResumeEvents: 0, bgPlayingSession: false
    });
    S.rate = R;
    S.loop = L;
    S.mute = M;
    S.forcePause = FP;
    if (!S.vids) S.vids = new WeakMap();
    if (S.ver !== 12) {
      if (S.timer) clearInterval(S.timer);
      S.timer = null;
      if (S.onVisChange && typeof document !== 'undefined') {
        try { document.removeEventListener('visibilitychange', S.onVisChange); } catch (e) {}
      }
      S.onVisChange = null;
      S.lastResumeToken = 0;
      S.lastReloadToken = 0;
      S.bgResumeEvents = 0;
      S.ver = 12;
    }
    if (!S.onVisChange && typeof document !== 'undefined') {
      S.hiddenAt = document.hidden ? Date.now() : 0;
      S.onVisChange = function () {
        if (document.hidden) {
          S.hiddenAt = Date.now();
          var list = document.querySelectorAll('video');
          var active = findActiveVideo(list);
          if (active) {
            var ast = S.vids.get(active);
            if (ast && !S.forcePause && !ast.slowActive && (!active.ended || S.loop)) {
              if (!active.paused && !active.ended) {
                ast.userPaused = false;
                ast.shouldPlay = true;
                ast.bgAutoResumes = 0;
                S.bgPlayingSession = true;
              } else if (ast.lastPauseAt && (S.hiddenAt - ast.lastPauseAt) <= 600) {
                ast.userPaused = false;
                ast.shouldPlay = true;
                ast.bgAutoResumes = 0;
                S.bgPlayingSession = true;
                scheduleBgResume(active, ast, !!S.loop);
              }
            }
          }
        } else {
          S.hiddenAt = 0;
        }
      };
      document.addEventListener('visibilitychange', S.onVisChange);
    }
    function getWxVideo(v) {
      try {
        var wxv = v && v.closest ? v.closest('wx-video') : null;
        return wxv && wxv.__wxElement ? wxv.__wxElement : null;
      } catch (e) {
        return null;
      }
    }
    function pauseVideoElement(v) {
      var wxv = getWxVideo(v);
      if (wxv && typeof wxv.pause === 'function') {
        try { wxv.pause(); } catch (e) {}
      }
      try { if (!v.paused) v.pause(); } catch (e) {}
    }
    function patchBackgroundPlay(v) {
      var wxv = getWxVideo(v);
      if (!wxv || wxv.__gbBgPatched === 10) return;
      wxv.__gbBgPatched = 10;
      try { wxv.autoPauseIfOpenNative = false; } catch (e) {}
      try { wxv.autoPauseIfNavigate = false; } catch (e) {}
      if (typeof wx !== 'undefined' && typeof wx.offAppEnterBackground === 'function') {
        if (wxv._onAppHide) {
          try { wx.offAppEnterBackground(wxv._onAppHide); } catch (e) {}
        }
        if (wxv.__onAppHide) {
          try { wx.offAppEnterBackground(wxv.__onAppHide); } catch (e) {}
        }
      }
      try { wxv.__onAppHide = function () {}; } catch (e) {}
      try { wxv._onAppHide = function () {}; } catch (e) {}
    }
    function tryPlayElement(v) {
      var wxv = getWxVideo(v);
      if (wxv && typeof wxv.play === 'function') {
        try { wxv.play(); } catch (e) {}
      }
      if (v.paused) {
        try {
          var p = v.play();
          if (p && p.catch) p.catch(function(){});
        } catch (e) {}
      }
    }
    function scheduleBgResume(v, st, allowEnded) {
      if (!v || !st || S.forcePause || st.slowActive || st.userPaused) return;
      if (v.ended) {
        if (!allowEnded && !S.loop) return;
        try { v.currentTime = 0; } catch (e) {}
      }
      var active = findActiveVideo(document.querySelectorAll('video'));
      if (active && active !== v && !active.paused && !active.ended) return;
      if (st.bgResumeTimer) return;
      var now = Date.now();
      if ((st.bgAutoResumes || 0) >= 5) {
        if (now - (st.lastBgRetryAt || 0) < 1200) return;
      } else {
        st.bgAutoResumes = (st.bgAutoResumes || 0) + 1;
      }
      st.lastBgRetryAt = now;
      S.bgResumeEvents = (S.bgResumeEvents || 0) + 1;
      tryPlayElement(v);
      st.bgResumeTimer = setTimeout(function () {
        st.bgResumeTimer = null;
        if (S.forcePause || st.slowActive || st.userPaused) return;
        if (v.ended) {
          if (!allowEnded && !S.loop) return;
          try { v.currentTime = 0; } catch (e) {}
        }
        if (v.paused) {
          st.lastBgRetryAt = Date.now();
          tryPlayElement(v);
        }
      }, 150);
    }
    function stopSlow(v, st) {
      var wasActive = !!st.slowActive;
      if (st.timer) { clearInterval(st.timer); st.timer = null; }
      if (st.onSeeking) {
        v.removeEventListener('seeking', st.onSeeking);
        v.removeEventListener('seeked', st.onSeeking);
        st.onSeeking = null;
      }
      if (st.onPlay) { v.removeEventListener('play', st.onPlay); st.onPlay = null; }
      if (st.onPause) { v.removeEventListener('pause', st.onPause); st.onPause = null; }
      if (st.onLoadStart) { v.removeEventListener('loadstart', st.onLoadStart); st.onLoadStart = null; }
      if (st.onEnded) { v.removeEventListener('ended', st.onEnded); st.onEnded = null; }
      st.slowActive = false;
      st.finishingEnded = false;
      st.ignorePause = 0;
      var resume = wasActive && !!st.wasPlaying && !v.ended && !S.forcePause;
      st.wasPlaying = false;
      if (resume) resumeVideo(v, st);
    }
    function pauseNative(v, st) {
      if (!v.paused) {
        st.ignorePause = (st.ignorePause || 0) + 1;
        try { v.pause(); } catch (e) {}
      }
    }
    function startSlow(v, st) {
      st.slowActive = true;
      if (st.timer) {
        if (S.forcePause) {
          st.wasPlaying = false;
          pauseNative(v, st);
        }
        return;
      }
      st.wasPlaying = !S.forcePause && !v.paused && !v.ended;
      st.last = Date.now();
      st.ignorePause = 0;
      st.finishingEnded = false;
      st.onSeeking = function () { st.last = Date.now(); };
      v.addEventListener('seeking', st.onSeeking);
      v.addEventListener('seeked', st.onSeeking);
      st.onPlay = function () {
        if (st.finishingEnded) return;
        if (S.forcePause) {
          st.wasPlaying = false;
          pauseNative(v, st);
          return;
        }
        st.wasPlaying = true;
        st.last = Date.now();
        pauseNative(v, st);
      };
      v.addEventListener('play', st.onPlay);
      st.onPause = function () {
        if (st.ignorePause > 0) {
          st.ignorePause--;
          return;
        }
        if (!st.finishingEnded) st.wasPlaying = false;
      };
      v.addEventListener('pause', st.onPause);
      st.onLoadStart = function () {
        st.finishingEnded = false;
        st.last = Date.now();
      };
      v.addEventListener('loadstart', st.onLoadStart);
      st.onEnded = function () {
        if (S.loop && !S.forcePause) {
          st.finishingEnded = false;
          st.wasPlaying = true;
          st.last = Date.now();
          try { v.currentTime = 0; } catch (e) {}
          pauseNative(v, st);
          try { v.playbackRate = NATIVE_MIN; } catch (e) {}
          return;
        }
        st.finishingEnded = false;
        st.wasPlaying = false;
        try { v.playbackRate = NATIVE_MIN; } catch (e) {}
      };
      v.addEventListener('ended', st.onEnded);
      pauseNative(v, st);
      try { v.playbackRate = NATIVE_MIN; } catch (e) {}
      st.timer = setInterval(function () {
        var now = Date.now();
        var dt = (now - st.last) / 1000;
        st.last = now;
        if (dt <= 0 || !st.wasPlaying || st.finishingEnded || S.forcePause) return;
        if (dt > 0.5) dt = 0.5;
        if (v.seeking || v.readyState < 2) return;
        var t = v.currentTime + dt * st.target;
        var d = v.duration;
        if (d && isFinite(d) && t >= d) {
          if (S.loop || v.loop) {
            try { v.currentTime = 0; } catch (e) {}
            return;
          }
          st.wasPlaying = false;
          st.finishingEnded = true;
          try {
            v.currentTime = d;
            v.playbackRate = 1;
            var p = v.play();
            if (p && p.catch) p.catch(function(){ st.finishingEnded = false; });
          } catch (e) {
            st.finishingEnded = false;
          }
          setTimeout(function () { st.finishingEnded = false; }, 500);
          return;
        }
        try { v.currentTime = t; } catch (e) {}
      }, 100);
    }
    function applyLoop(v, st, loopOn) {
      if (!st.onEndedCapture) {
        st.onEndedCapture = function (ev) {
          if (!S.loop || st.slowActive || S.forcePause) return;
          if (ev && ev.stopImmediatePropagation) ev.stopImmediatePropagation();
          if (ev && ev.stopPropagation) ev.stopPropagation();
          try {
            v.loop = true;
            v.currentTime = 0;
            if (typeof document !== 'undefined' && document.hidden) {
              st.bgAutoResumes = 0;
              scheduleBgResume(v, st, true);
            } else {
              tryPlayElement(v);
            }
          } catch (e) {}
        };
        v.addEventListener('ended', st.onEndedCapture, true);
      }
      try {
        if (loopOn) {
          if (!v.loop) v.loop = true;
          st.loopManaged = true;
        } else if (st.loopManaged) {
          if (v.loop) v.loop = false;
          st.loopManaged = false;
        }
      } catch (e) {}
    }
    function applyMute(v, st, muteOn) {
      if (!st.onMuteGuard) {
        st.onMuteGuard = function () {
          if (S.mute && !v.muted) {
            try { v.muted = true; } catch (e) {}
          }
        };
        v.addEventListener('volumechange', st.onMuteGuard);
        v.addEventListener('play', st.onMuteGuard);
        v.addEventListener('loadstart', st.onMuteGuard);
      }
      try {
        if (muteOn) {
          if (!v.muted) v.muted = true;
          st.muteManaged = true;
        } else if (st.muteManaged) {
          if (v.muted) v.muted = false;
          st.muteManaged = false;
        }
      } catch (e) {}
    }
    function applyPauseGuard(v, st) {
      if (!st.onPauseGuard) {
        st.onPauseGuard = function () {
          if (S.forcePause) {
            if (st.slowActive) st.wasPlaying = false;
            if (st.bgResumeTimer) {
              clearTimeout(st.bgResumeTimer);
              st.bgResumeTimer = null;
            }
            pauseVideoElement(v);
          }
        };
        v.addEventListener('play', st.onPauseGuard);
      }
      if (!st.onBgPauseGuard) {
        st.onBgPauseGuard = function () {
          if (st.slowActive || st.ignorePause > 0 || st.reloading) return;
          st.lastPauseAt = Date.now();
          if (S.forcePause) return;
          if (v.ended) {
            if (!S.loop) st.shouldPlay = false;
            return;
          }
          var isHidden = typeof document !== 'undefined' && !!document.hidden;
          if (isHidden) {
            st.userPaused = false;
            if (st.shouldPlay) scheduleBgResume(v, st, false);
          } else {
            st.userPaused = true;
            st.shouldPlay = false;
            S.bgPlayingSession = false;
          }
        };
        st.onBgPlayReset = function () {
          st.lastPauseAt = 0;
          st.lastPlayStartedAt = Date.now();
          st.userPaused = false;
          st.shouldPlay = true;
          S.bgPlayingSession = true;
          if (typeof document === 'undefined' || !document.hidden) st.bgAutoResumes = 0;
        };
        v.addEventListener('pause', st.onBgPauseGuard);
        v.addEventListener('play', st.onBgPlayReset);
      }
    }
    function clearRamp(st) {
      if (st.rampTimer) {
        clearTimeout(st.rampTimer);
        st.rampTimer = null;
      }
      st.rampTarget = null;
    }
    function setNativeRate(v, rate) {
      try {
        if (Math.abs(v.playbackRate - rate) > 0.001) v.playbackRate = rate;
        var defRate = rate > 4.0 ? 1.0 : rate;
        if (Math.abs(v.defaultPlaybackRate - defRate) > 0.001) v.defaultPlaybackRate = defRate;
      } catch (e) {}
    }
    function scheduleRamp(v, st, target) {
      if (st.rampTimer && st.rampTarget === target) return;
      clearRamp(st);
      var cur = v.playbackRate || 1;
      var steps = [];
      if (cur <= 0.25) steps.push(1.0);
      if (cur < 3.0 && target > 3.0) steps.push(3.0);
      if (cur < 6.0 && target > 6.0) steps.push(6.0);
      steps.push(target);
      st.rampTarget = target;
      var idx = 0;
      function nextStep() {
        if (st.slowActive || st.target !== target || S.forcePause) {
          clearRamp(st);
          return;
        }
        var r = steps[idx++];
        setNativeRate(v, r);
        if (idx < steps.length) {
          st.rampTimer = setTimeout(nextStep, 80);
        } else {
          clearRamp(st);
          st.lastPlayTime = v.currentTime;
          st.lastPlayWall = Date.now();
        }
      }
      nextStep();
    }
    function applyVideo(v, target, loopOn, muteOn, pauseOn) {
      var st = S.vids.get(v);
      var prevWasPlaying = false;
      if (st && st.ver !== 12) {
        prevWasPlaying = !!(st.slowActive && st.wasPlaying);
        clearRamp(st);
        if (st.bgResumeTimer) { clearTimeout(st.bgResumeTimer); st.bgResumeTimer = null; }
        if (st.reloadTimer) { clearTimeout(st.reloadTimer); st.reloadTimer = null; }
        if (st.onReloadMeta) {
          v.removeEventListener('loadedmetadata', st.onReloadMeta);
          v.removeEventListener('canplay', st.onReloadMeta);
        }
        if (st.timer) { clearInterval(st.timer); st.timer = null; }
        if (st.onSeeking) { v.removeEventListener('seeking', st.onSeeking); v.removeEventListener('seeked', st.onSeeking); }
        if (st.onPlay) v.removeEventListener('play', st.onPlay);
        if (st.onPause) v.removeEventListener('pause', st.onPause);
        if (st.onLoadStart) v.removeEventListener('loadstart', st.onLoadStart);
        if (st.onEnded) v.removeEventListener('ended', st.onEnded);
        if (st.onEndedCapture) v.removeEventListener('ended', st.onEndedCapture, true);
        if (st.onMuteGuard) {
          v.removeEventListener('volumechange', st.onMuteGuard);
          v.removeEventListener('play', st.onMuteGuard);
          v.removeEventListener('loadstart', st.onMuteGuard);
        }
        if (st.onPauseGuard) v.removeEventListener('play', st.onPauseGuard);
        if (st.onBgPauseGuard) v.removeEventListener('pause', st.onBgPauseGuard);
        if (st.onBgPlayReset) v.removeEventListener('play', st.onBgPlayReset);
        st = null;
      }
      if (!st) {
        var initPlaying = (!v.paused && !v.ended) || prevWasPlaying;
        var initHiddenPlaying = typeof document !== 'undefined' && !!document.hidden && !v.ended &&
          (v.currentTime > 0 || !!S.bgPlayingSession);
        if (initPlaying) S.bgPlayingSession = true;
        st = {
          ver: 12, timer: null, slowActive: false, wasPlaying: false, finishingEnded: false,
          ignorePause: 0, last: 0, onSeeking: null, onPlay: null, onPause: null,
          onLoadStart: null, onEnded: null, onEndedCapture: null, loopManaged: false,
          onMuteGuard: null, muteManaged: false, onPauseGuard: null,
          onBgPauseGuard: null, onBgPlayReset: null, lastPauseAt: 0,
          lastPlayStartedAt: initPlaying ? Date.now() : 0, lastBgRetryAt: 0,
          shouldPlay: initPlaying || initHiddenPlaying, userPaused: false,
          reloading: false, reloadTimer: null, onReloadMeta: null,
          bgAutoResumes: 0, bgResumeTimer: null, rampTimer: null,
          rampTarget: null, lastPlayTime: 0, lastPlayWall: 0, lastRecoverWall: 0, target: target
        };
        S.vids.set(v, st);
      }
      st.target = target;
      if (!v.paused && !v.ended) {
        st.userPaused = false;
        st.shouldPlay = true;
        S.bgPlayingSession = true;
        if (!st.lastPlayStartedAt) st.lastPlayStartedAt = Date.now();
        if (Date.now() - st.lastPlayStartedAt >= 2000) st.bgAutoResumes = 0;
      }
      patchBackgroundPlay(v);
      applyLoop(v, st, loopOn);
      applyMute(v, st, muteOn);
      applyPauseGuard(v, st);
      if (st.reloading) return;
      if (target < NATIVE_MIN - 1e-9) {
        clearRamp(st);
        st.lastPlayWall = 0;
        startSlow(v, st);
      } else {
        if (st.slowActive || st.timer) stopSlow(v, st);
        if (pauseOn) {
          clearRamp(st);
          if (st.bgResumeTimer) {
            clearTimeout(st.bgResumeTimer);
            st.bgResumeTimer = null;
          }
          st.lastPlayWall = 0;
          setNativeRate(v, target >= 6.0 && v.readyState < 2 ? 1.0 : target);
          pauseVideoElement(v);
          return;
        }
        if (st.rampTimer && st.rampTarget === target) return;
        if (target >= 6.0 && v.readyState < 2) {
          clearRamp(st);
          st.lastPlayWall = 0;
          setNativeRate(v, 1.0);
          return;
        }
        var cur = v.playbackRate || 1;
        if (target >= 6.0 && cur > 0 && (target / cur > 4.0) && Math.abs(cur - target) > 0.001) {
          scheduleRamp(v, st, target);
          return;
        }
        clearRamp(st);
        setNativeRate(v, target);
        if (target >= 6.0 && !v.paused && !v.ended && !v.seeking && v.readyState >= 2) {
          var now = Date.now();
          var ct = v.currentTime;
          if (st.lastPlayWall && Math.abs(ct - st.lastPlayTime) < 1e-4) {
            if (now - st.lastPlayWall >= 1400 && (!st.lastRecoverWall || now - st.lastRecoverWall >= 3000)) {
              st.lastRecoverWall = now;
              st.lastPlayWall = now;
              setNativeRate(v, 1.0);
              try {
                if (!v.duration || !isFinite(v.duration) || ct + 0.002 < v.duration) {
                  v.currentTime = ct + 0.001;
                }
              } catch (e) {}
              scheduleRamp(v, st, target);
              return;
            }
          } else {
            st.lastPlayTime = ct;
            st.lastPlayWall = now;
          }
        } else {
          st.lastPlayTime = v.currentTime;
          st.lastPlayWall = 0;
        }
      }
    }
    function findActiveVideo(list) {
      if (!list || list.length === 0) return null;
      if (list.length === 1) return list[0];
      var vw = (typeof window !== 'undefined' && window.innerWidth) || document.documentElement.clientWidth || 0;
      var vh = (typeof window !== 'undefined' && window.innerHeight) || document.documentElement.clientHeight || 0;
      var best = null;
      var bestArea = -1;
      for (var i = 0; i < list.length; i++) {
        var v = list[i];
        var r = v.getBoundingClientRect ? v.getBoundingClientRect() : null;
        if (!r || r.width <= 0 || r.height <= 0) continue;
        var ix = Math.max(0, Math.min(r.right, vw || r.right) - Math.max(r.left, 0));
        var iy = Math.max(0, Math.min(r.bottom, vh || r.bottom) - Math.max(r.top, 0));
        var area = ix * iy;
        if (area > bestArea) {
          bestArea = area;
          best = v;
        }
      }
      if (best && bestArea > 0) return best;
      for (var j = 0; j < list.length; j++) {
        if (!list[j].paused && !list[j].ended) return list[j];
      }
      for (var k = 0; k < list.length; k++) {
        if (list[k].currentTime > 0 && !list[k].ended) return list[k];
      }
      for (var m = 0; m < list.length; m++) {
        var mst = S.vids.get(list[m]);
        if (mst && mst.shouldPlay && !mst.userPaused) return list[m];
      }
      return list[0];
    }
    function resumeVideo(v, st) {
      if (!v) return;
      S.bgPlayingSession = true;
      if (st) {
        st.userPaused = false;
        st.shouldPlay = true;
        st.bgAutoResumes = 0;
      }
      if (st && st.slowActive) {
        st.wasPlaying = true;
        st.last = Date.now();
        return;
      }
      var wasEnded = !!v.ended;
      try { if (wasEnded) v.currentTime = 0; } catch (e) {}
      if (st && typeof document !== 'undefined' && document.hidden) {
        scheduleBgResume(v, st, wasEnded);
        return;
      }
      tryPlayElement(v);
    }
    function reloadVideo(v, st) {
      if (!v) return;
      var wxv = getWxVideo(v);
      if (st) {
        clearRamp(st);
        if (st.bgResumeTimer) { clearTimeout(st.bgResumeTimer); st.bgResumeTimer = null; }
        if (st.reloadTimer) { clearTimeout(st.reloadTimer); st.reloadTimer = null; }
        if (st.onReloadMeta) {
          v.removeEventListener('loadedmetadata', st.onReloadMeta);
          v.removeEventListener('canplay', st.onReloadMeta);
          st.onReloadMeta = null;
        }
        if (st.slowActive || st.timer) {
          st.wasPlaying = false;
          stopSlow(v, st);
        }
        st.lastPlayWall = 0;
        st.lastRecoverWall = 0;
        st.lastBgRetryAt = 0;
        st.bgAutoResumes = 0;
        if (!S.forcePause) {
          st.userPaused = false;
          st.shouldPlay = true;
        }
      }
      if (!S.forcePause) S.bgPlayingSession = true;
      var prevTime = 0;
      try {
        if (v.currentTime && isFinite(v.currentTime) && !v.ended) {
          prevTime = v.currentTime;
        }
      } catch (e) {}
      var src = '';
      try { src = String(v.currentSrc || v.src || (wxv && wxv.src) || ''); } catch (e) {}
      var isBlob = src.indexOf('blob:') === 0;
      if (!isBlob && typeof v.load === 'function') {
        try {
          if (!v.getAttribute('src') && !v.src && src) {
            v.src = src;
          }
        } catch (e) {}
        if (st) st.reloading = true;
        var restored = false;
        var finishReload = function () {
          if (restored) return;
          restored = true;
          if (st) {
            st.reloading = false;
            if (st.reloadTimer) { clearTimeout(st.reloadTimer); st.reloadTimer = null; }
            if (st.onReloadMeta) {
              v.removeEventListener('loadedmetadata', st.onReloadMeta);
              v.removeEventListener('canplay', st.onReloadMeta);
              st.onReloadMeta = null;
            }
          }
          try {
            if (prevTime > 0.5 && (!v.duration || !isFinite(v.duration) || prevTime < v.duration - 0.5)) {
              v.currentTime = prevTime;
            }
          } catch (e) {}
          if (S.forcePause) {
            pauseVideoElement(v);
            return;
          }
          applyVideo(v, S.rate, S.loop, S.mute, false);
          if (!st || !st.slowActive) {
            tryPlayElement(v);
          } else if (st) {
            st.wasPlaying = true;
            st.last = Date.now();
          }
        };
        if (st) {
          st.onReloadMeta = finishReload;
          v.addEventListener('loadedmetadata', finishReload);
          v.addEventListener('canplay', finishReload);
          st.reloadTimer = setTimeout(finishReload, 800);
        }
        try { if (!v.paused) v.pause(); } catch (e) {}
        try { v.load(); } catch (e) { finishReload(); return; }
        if (!st) finishReload();
        return;
      }
      try {
        if (st) st.reloading = true;
        if (!v.paused) v.pause();
      } catch (e) {}
      if (st) st.reloading = false;
      try {
        if (v.ended) v.currentTime = 0;
        else if (prevTime > 0) v.currentTime = prevTime;
      } catch (e) {}
      if (!S.forcePause) {
        if (st && st.slowActive) {
          st.wasPlaying = true;
          st.last = Date.now();
        } else {
          tryPlayElement(v);
        }
      }
    }
${POPCORN_READERS_JS}
    function pickSelfProfile(items) {
      if (!Array.isArray(items)) return null;
      for (var i = 0; i < items.length; i++) {
        var it = items[i];
        if (!it || it.isSelf !== true) continue;
        var nick = String(it.showUsername || it.username || '').trim();
        var avatar = String(it.showUserAvatarUrl || it.userAvatarUrl || '').trim();
        if (nick || avatar) return { nickname: nick, avatarUrl: avatar };
      }
      return null;
    }
    function readUserProfile() {
      if (typeof document === 'undefined') return null;
      var dlgs = document.querySelectorAll('wx-comment-dialog');
      for (var i = 0; i < dlgs.length; i++) {
        var w = dlgs[i].__wxElement;
        var d = w && w.data;
        if (!d) continue;
        var found = pickSelfProfile(d.list);
        if (found) return found;
        if (d.replyListMap && typeof d.replyListMap === 'object') {
          var keys = Object.keys(d.replyListMap);
          for (var j = 0; j < keys.length; j++) {
            found = pickSelfProfile(d.replyListMap[keys[j]]);
            if (found) return found;
          }
        }
      }
      return null;
    }
    function apply(target, loopOn, muteOn, pauseOn, resumeToken, fromTimer, reloadToken) {
      if (typeof document === 'undefined') return { videos: -1, playing: 0, popcorn: null, profile: null, hidden: null, bgResumed: 0 };
      S.forcePause = !!pauseOn;
      var doReload = (reloadToken > 0 && S.lastReloadToken !== reloadToken);
      if (doReload) S.lastReloadToken = reloadToken;
      var doResume = (!S.forcePause && resumeToken > 0 && S.lastResumeToken !== resumeToken);
      if (doResume) S.lastResumeToken = resumeToken;
      var list = document.querySelectorAll('video');
      for (var i = 0; i < list.length; i++) applyVideo(list[i], target, loopOn, muteOn, S.forcePause);
      var active = findActiveVideo(list);
      if (doReload) {
        if (active) reloadVideo(active, S.vids.get(active));
      } else if (doResume) {
        if (active) resumeVideo(active, S.vids.get(active));
      } else if (!S.forcePause && document.hidden && active) {
        var ast = S.vids.get(active);
        if (ast && !ast.slowActive && !ast.userPaused && ast.shouldPlay && !ast.reloading) {
          if (active.paused || (active.ended && S.loop)) {
            if (Date.now() - (ast.lastBgRetryAt || 0) >= 1000) {
              scheduleBgResume(active, ast, !!S.loop);
            }
          }
        }
      }
      var playingCount = 0;
      for (var k = 0; k < list.length; k++) {
        var v = list[k];
        var st = S.vids.get(v);
        if (st && st.slowActive) {
          if (st.wasPlaying && !S.forcePause) playingCount++;
        } else if (!v.paused && !v.ended) {
          playingCount++;
        }
      }
      var bgResumed = 0;
      if (!fromTimer) {
        bgResumed = S.bgResumeEvents || 0;
        S.bgResumeEvents = 0;
      }
      return {
        videos: list.length,
        playing: playingCount,
        popcorn: readPopcorn(),
        profile: readUserProfile(),
        hidden: !!document.hidden,
        bgResumed: bgResumed
      };
    }
    if (!S.timer) {
      S.timer = setInterval(function () { apply(S.rate, S.loop, S.mute, S.forcePause, 0, true, 0); }, 800);
    }
    return apply(R, L, M, FP, RT, false, RLT);
  })()`;
}

async function identifyAppid(conn) {
  if (conn.appid) return conn.appid;
  const now = Date.now();
  if (now - conn.appidCheckedAt < 1000) return null;
  conn.appidCheckedAt = now;
  const candidates = new Set([4, 3, 2, 1, 5, 6, ...conn.knownCtx]);
  const results = await Promise.all(Array.from(candidates).map(async (cid) => {
    const r = await conn.evaluate(
      "(function(){try{return typeof wx!=='undefined'&&wx.getAccountInfoSync?wx.getAccountInfoSync().miniProgram.appId:''}catch(e){return ''}})()",
      cid,
      1200,
    );
    return { cid, r };
  }));
  for (const { cid, r } of results) {
    if (r.ok) conn.knownCtx.add(cid);
    if (r.ok && typeof r.value === 'string' && r.value) {
      conn.appid = r.value;
      log(`[miniapp:${conn.id}] appid=${conn.appid}`);
      return conn.appid;
    }
  }
  return null;
}

function serviceContextProbeExpression() {
  return `(function(){
    if (typeof document !== 'undefined') return null;
    return {
      isMain: typeof isMainContext !== 'undefined' && isMainContext === true &&
        typeof WeixinJSBridge !== 'undefined' && typeof WeixinJSBridge.invoke === 'function',
      isApp: typeof wx !== 'undefined' && typeof wx.checkSession === 'function'
    };
  })()`;
}

function installNetMonitorExpression() {
  return `(function(){
    if (typeof WeixinJSBridge === 'undefined' || typeof WeixinJSBridge.invoke !== 'function') {
      return { ok: false, reason: 'no-bridge' };
    }
    var S = globalThis.__GB_NET_MON__;
    if (S && S.ver === 2 && S.hooked) {
      return { ok: true, already: true };
    }
    var origInv = (S && S.origInv) || WeixinJSBridge.invoke;
    var prevEvents = (S && Array.isArray(S.events)) ? S.events : [];
    S = globalThis.__GB_NET_MON__ = {
      ver: 2,
      hooked: true,
      origInv: origInv,
      seq: (S && S.seq) || 0,
      events: prevEvents,
      lastViewingPost: (S && S.lastViewingPost) || null,
      lastBbsPost: (S && S.lastBbsPost) || null,
      lastAppVersion: (S && S.lastAppVersion) || '',
      lastDeviceVersion: (S && S.lastDeviceVersion) || '',
      lastNaturalReqAt: (S && S.lastNaturalReqAt) || 0,
      earnDayDate: (S && S.earnDayDate) || '',
      earnDayWatchSec: (S && S.earnDayWatchSec) || 0,
      syntheticLaunchMs: (S && S.syntheticLaunchMs) || 0
    };
    function tryJson(raw) {
      if (!raw) return null;
      if (typeof raw === 'object') return raw;
      try { return JSON.parse(String(raw)); } catch (e) { return null; }
    }
    function clonePlain(obj) {
      if (!obj || typeof obj !== 'object') return null;
      try { return JSON.parse(JSON.stringify(obj)); } catch (e) { return null; }
    }
    function pushEv(item) {
      item.seq = ++S.seq;
      S.events.push(item);
      if (S.events.length > 60) S.events.splice(0, S.events.length - 60);
    }
    WeixinJSBridge.invoke = function(api, params, cb, extra) {
      var kind = null;
      var reqSummary = null;
      if (api === 'operateWXData' && params && params.data && params.data.api_name === 'webapi_wxahotdrama' &&
          params.data.data && typeof params.data.data.query_string === 'string') {
        var qs = params.data.data.query_string;
        if (qs.indexOf('action=reportviewingduration') !== -1) kind = 'reportviewingduration';
        else if (qs.indexOf('action=reportbbstaskstatus') !== -1) kind = 'reportbbstaskstatus';
        if (kind) {
          var pd = tryJson(params.data.data.post_data) || {};
          var pdCopy = clonePlain(pd);
          S.lastNaturalReqAt = Date.now();
          if (pdCopy && pdCopy.appversion) S.lastAppVersion = String(pdCopy.appversion);
          if (pdCopy && pdCopy.device_version) S.lastDeviceVersion = String(pdCopy.device_version);
          if (kind === 'reportviewingduration') {
            if (pdCopy) S.lastViewingPost = pdCopy;
            reqSummary = {
              dramaId: pd.drama_id || null,
              duration: pd.duration !== undefined ? pd.duration : null,
              hotLaunch: pd.hot_launch_duration !== undefined ? pd.hot_launch_duration : null,
              ts: pd.now_timestamp || null
            };
          } else {
            if (pdCopy) S.lastBbsPost = pdCopy;
            var code = pd.bbs_auth_code ? String(pd.bbs_auth_code) : '';
            reqSummary = {
              dramaId: pd.drama_id || null,
              showPopcorn: pd.show_total_popcorn !== undefined ? pd.show_total_popcorn : null,
              watchThis: pd.watch_all_this_time !== undefined ? pd.watch_all_this_time : null,
              watchDay: pd.watch_all_day_time !== undefined ? pd.watch_all_day_time : null,
              ts: pd.now_timestamp || null,
              hasAuth: code.length > 0,
              authPrefix: code ? code.slice(0, 12) : ''
            };
          }
          pushEv({ phase: 'req', kind: kind, at: Date.now(), req: reqSummary });
        }
      }
      var wrappedCb = cb;
      if (kind && typeof cb === 'function') {
        wrappedCb = function(res) {
          try {
            var resObj = res || {};
            var outer = resObj.data || {};
            var inner = tryJson(outer.data);
            var resSummary = {
              errMsg: resObj.errMsg || null,
              errno: resObj.errno !== undefined ? resObj.errno : null,
              errNo: outer.err_no !== undefined ? outer.err_no : null
            };
            if (kind === 'reportbbstaskstatus') {
              var rules = inner && inner.popcorn_rules;
              resSummary.errorMessage = inner && inner.error_message !== undefined ? inner.error_message : null;
              resSummary.ret = inner && inner.ret !== undefined ? inner.ret : null;
              resSummary.errcode = inner && inner.errcode !== undefined ? inner.errcode : null;
              resSummary.totalPopcorn = (inner && typeof inner.total_popcorn === 'number') ? Math.floor(inner.total_popcorn) : null;
              resSummary.watchAllTime = (inner && typeof inner.watch_all_time === 'number') ? Math.floor(inner.watch_all_time) : null;
              resSummary.nowDate = rules && rules.now_date ? String(rules.now_date) : null;
              resSummary.rulesLen = (rules && Array.isArray(rules.total_popcorn_second)) ? rules.total_popcorn_second.length : null;
              if (!inner || resSummary.errorMessage !== 'OK' || resSummary.errNo !== 0) {
                resSummary.raw = outer && outer.data ? String(outer.data).slice(0, 300) : String(resObj.errMsg || '');
              }
            } else {
              resSummary.raw = outer && outer.data !== undefined ? String(outer.data).slice(0, 200) : null;
            }
            pushEv({ phase: 'res', kind: kind, at: Date.now(), res: resSummary });
          } catch (e) {}
          return cb.apply(this, arguments);
        };
      }
      return origInv.call(this, api, params, wrappedCb, extra);
    };
    return { ok: true, already: false };
  })()`;
}

function readDramaInfoExpression() {
  return `(function(){
    try {
      if (typeof document === 'undefined' || !document.body) return null;
      var d = document.body.__wxElement && document.body.__wxElement.data;
      var dramaId = (d && d.dramaId !== undefined && d.dramaId !== null) ? String(d.dramaId) : '';
      var srcAppid = (d && d.srcAppid !== undefined && d.srcAppid !== null) ? String(d.srcAppid) : '';
      var serialNo = (d && typeof d.serialNo === 'number' && Number.isFinite(d.serialNo)) ? Math.floor(d.serialNo) : null;
      if (serialNo === null) {
        var extCur = document.querySelector('.playlet-drama-ext .current-serialno') || document.querySelector('.playlet-drama-ext');
        if (extCur) {
          var m = String(extCur.textContent || '').match(/第\\s*(\\d+)\\s*集/);
          if (m) serialNo = Math.floor(Number(m[1]));
        }
      }
      if (!dramaId && !srcAppid && serialNo === null) return null;
      return { dramaId: dramaId, srcAppid: srcAppid, serialNo: serialNo };
    } catch (e) { return null; }
  })()`;
}

function directReportPopcornExpression(opts = {}) {
  const cfgJson = JSON.stringify({
    mode: opts.mode === 'earn' ? 'earn' : 'probe',
    durationSec: typeof opts.durationSec === 'number' && Number.isFinite(opts.durationSec) ? Math.max(0, Math.floor(opts.durationSec)) : 0,
    showPopcorn: typeof opts.showPopcorn === 'number' && Number.isFinite(opts.showPopcorn) ? Math.max(0, Math.floor(opts.showPopcorn)) : 0,
    dramaId: opts.dramaId ? String(opts.dramaId) : '',
    srcAppid: opts.srcAppid ? String(opts.srcAppid) : '',
    serialNo: typeof opts.serialNo === 'number' && Number.isFinite(opts.serialNo) ? Math.floor(opts.serialNo) : null,
    appVersion: opts.appVersion ? String(opts.appVersion) : '',
    deviceVersion: opts.deviceVersion ? String(opts.deviceVersion) : '',
    cstDate: opts.cstDate ? String(opts.cstDate) : '',
  });
  return `(function(){
    var cfg = ${cfgJson};
    if (typeof WeixinJSBridge === 'undefined' || typeof WeixinJSBridge.invoke !== 'function') {
      return Promise.resolve({ ok: false, reason: 'no-bridge' });
    }
    var S = globalThis.__GB_NET_MON__ || null;
    var inv = (S && typeof S.origInv === 'function') ? S.origInv : WeixinJSBridge.invoke;
    var lastView = (S && S.lastViewingPost) || null;
    var lastBbs = (S && S.lastBbsPost) || null;
    var launch = (typeof __wxConfig !== 'undefined' && __wxConfig && __wxConfig.appLaunchInfo) ? __wxConfig.appLaunchInfo : {};
    var launchQ = launch.query || {};
    var acct = (typeof __wxConfig !== 'undefined' && __wxConfig && __wxConfig.accountInfo) ? __wxConfig.accountInfo : {};
    var nowMs = Date.now();
    var nowSec = Math.floor(nowMs / 1000);
    var cstDate = cfg.cstDate || new Date(nowMs + 8 * 3600 * 1000).toISOString().slice(0, 10).replace(/-/g, '');

    var appid = (lastBbs && lastBbs.appid) || (lastView && lastView.appid) || acct.appId || 'wx404dde55fb12df78';
    var appversion = (lastBbs && lastBbs.appversion) || (S && S.lastAppVersion) || cfg.appVersion || '2.5.3';
    var weappVersion = (lastBbs && lastBbs.weapp_version) || appversion;
    var device = (lastBbs && typeof lastBbs.device === 'number') ? lastBbs.device : 2;
    var deviceVersion = (lastBbs && lastBbs.device_version) || (S && S.lastDeviceVersion) || cfg.deviceVersion || 'Windows 11 x64';
    var officialMode = (lastBbs && typeof lastBbs.official_wxa_mode === 'number') ? lastBbs.official_wxa_mode : 0;
    var isLoggedIn = (lastBbs && typeof lastBbs.is_logged_in === 'boolean') ? lastBbs.is_logged_in :
      ((lastView && typeof lastView.is_logged_in === 'boolean') ? lastView.is_logged_in : true);
    var srcAppid = cfg.srcAppid || (lastBbs && lastBbs.src_appid) || (lastView && lastView.src_appid) || (launchQ.srcAppid ? String(launchQ.srcAppid) : '');
    var dramaId = cfg.dramaId || (lastBbs && lastBbs.drama_id) || (lastView && lastView.drama_id) || (launchQ.dramaId ? String(launchQ.dramaId) : '');
    var serialNo = (typeof cfg.serialNo === 'number') ? cfg.serialNo : ((lastBbs && typeof lastBbs.serial_no === 'number') ? lastBbs.serial_no : 1);
    var bbsAuthCode = (lastBbs && lastBbs.bbs_auth_code ? String(lastBbs.bbs_auth_code) : '') ||
      (lastView && lastView.ext_info ? String(lastView.ext_info) : '') ||
      (launchQ._bbsAuthCode ? String(launchQ._bbsAuthCode) : '');
    var extInfo = (lastBbs && lastBbs.ext_info ? String(lastBbs.ext_info) : '') ||
      (lastView && lastView.ext_info ? String(lastView.ext_info) : '') ||
      bbsAuthCode;
    var sessionId = (lastView && lastView.session_id ? String(lastView.session_id) : '') ||
      String(launch.sessionid || launch.sessionId || '');
    var scene = (lastView && typeof lastView.scene === 'number') ? lastView.scene : Number(launch.scene || 1037);
    var sceneNote = (lastView && lastView.scene_note ? String(lastView.scene_note) : '') ||
      String(launch.scene_note || '');
    var launchMs = Number(launch.clickTimestamp) || (S && S.syntheticLaunchMs) || nowMs;
    if (S && !S.syntheticLaunchMs) S.syntheticLaunchMs = launchMs;
    var launchSec = Math.floor(launchMs / 1000);

    if (!bbsAuthCode) {
      return Promise.resolve({ ok: false, reason: 'missing-auth' });
    }
    if (!dramaId || !srcAppid) {
      return Promise.resolve({ ok: false, reason: 'missing-drama' });
    }

    function tryJson(raw) {
      if (!raw) return null;
      if (typeof raw === 'object') return raw;
      try { return JSON.parse(String(raw)); } catch (e) { return null; }
    }
    function invokeHot(qs, postObj) {
      return new Promise(function(resolve) {
        var settled = false;
        setTimeout(function(){ if (!settled) { settled = true; resolve({ timeout: true }); } }, 4500);
        try {
          inv.call(WeixinJSBridge, 'operateWXData', {
            data: {
              api_name: 'webapi_wxahotdrama',
              data: {
                query_string: qs,
                post_data: JSON.stringify(postObj)
              },
              operate_directly: true,
              env: 1
            },
            timeout: 60000,
            requestInQueue: false,
            isImportant: false,
            keepAlive: true,
            useQuic: false
          }, function(res) {
            if (!settled) { settled = true; resolve(res || {}); }
          });
        } catch (e) {
          if (!settled) { settled = true; resolve({ invokeError: String(e) }); }
        }
      });
    }

    var isEarn = cfg.mode === 'earn' && cfg.durationSec > 0;
    var nextEarnSec = 0;
    if (isEarn) {
      var prevSec = (S && S.earnDayDate === cstDate && typeof S.earnDayWatchSec === 'number') ? S.earnDayWatchSec : 0;
      nextEarnSec = prevSec + cfg.durationSec;
    }

    function callBbsStatus(viewingOk, viewingErr) {
      var watchId = isEarn ? ('watch-gb-' + launchMs + '-' + cstDate) : ('watch-probe-' + launchMs);
      var bbsPayload = {
        f: 'json',
        action: 'reportbbstaskstatus',
        appid: appid,
        appversion: appversion,
        weapp_version: weappVersion,
        device: device,
        device_version: deviceVersion,
        official_wxa_mode: officialMode,
        is_logged_in: isLoggedIn,
        src_appid: srcAppid,
        drama_id: dramaId,
        bbs_auth_code: bbsAuthCode,
        watch_id: watchId,
        watch_begin_this_time: launchSec,
        watch_all_this_time: nextEarnSec,
        watch_all_day_time: nextEarnSec,
        show_total_popcorn: cfg.showPopcorn,
        now_timestamp: nowSec,
        source_type: 0,
        ext_info: extInfo,
        serial_no: serialNo
      };
      return invokeHot('action=reportbbstaskstatus', bbsPayload).then(function(r2) {
        if (r2 && r2.timeout) {
          return { ok: false, reason: 'bbs-timeout', mode: isEarn ? 'earn' : 'probe', durationSec: isEarn ? cfg.durationSec : 0, dramaId: dramaId, viewingOk: viewingOk, viewingErr: viewingErr };
        }
        if (r2 && r2.invokeError) {
          return { ok: false, reason: 'bbs-invoke-error', err: r2.invokeError, mode: isEarn ? 'earn' : 'probe', durationSec: isEarn ? cfg.durationSec : 0, dramaId: dramaId, viewingOk: viewingOk, viewingErr: viewingErr };
        }
        var outer2 = (r2 && r2.data) || {};
        var inner2 = tryJson(outer2.data);
        var rules = inner2 && inner2.popcorn_rules;
        var errNo = outer2.err_no !== undefined ? outer2.err_no : null;
        var errMsg = (r2 && r2.errMsg) || null;
        var errorMessage = inner2 && inner2.error_message !== undefined ? inner2.error_message : null;
        var totalPopcorn = (inner2 && typeof inner2.total_popcorn === 'number') ? Math.floor(inner2.total_popcorn) : null;
        var watchAllTime = (inner2 && typeof inner2.watch_all_time === 'number') ? Math.floor(inner2.watch_all_time) : null;
        var nowDate = (rules && rules.now_date) ? String(rules.now_date) : cstDate;
        if (errNo !== 0 || errorMessage !== 'OK' || totalPopcorn === null) {
          return {
            ok: false,
            reason: 'bbs-failed',
            mode: isEarn ? 'earn' : 'probe',
            durationSec: isEarn ? cfg.durationSec : 0,
            dramaId: dramaId,
            viewingOk: viewingOk,
            viewingErr: viewingErr,
            errNo: errNo,
            errMsg: errMsg,
            errorMessage: errorMessage,
            raw: outer2.data !== undefined ? String(outer2.data).slice(0, 260) : (errMsg || '')
          };
        }
        if (S && isEarn) {
          S.earnDayDate = cstDate;
          S.earnDayWatchSec = nextEarnSec;
        }
        return {
          ok: true,
          mode: isEarn ? 'earn' : 'probe',
          durationSec: isEarn ? cfg.durationSec : 0,
          dramaId: dramaId,
          viewingOk: viewingOk,
          viewingErr: viewingErr,
          errNo: errNo,
          errorMessage: errorMessage,
          totalPopcorn: totalPopcorn,
          watchAllTime: watchAllTime,
          nowDate: nowDate
        };
      });
    }

    if (!isEarn) {
      return callBbsStatus(null, null);
    }

    var viewPayload = {
      f: 'json',
      action: 'reportviewingduration',
      appid: appid,
      appversion: appversion,
      weapp_version: weappVersion,
      device: device,
      device_version: deviceVersion,
      official_wxa_mode: officialMode,
      is_logged_in: isLoggedIn,
      src_appid: srcAppid,
      drama_id: dramaId,
      source: 10,
      visited_id: (lastView && lastView.visited_id && lastView.drama_id === dramaId && lastView.src_appid === srcAppid)
        ? String(lastView.visited_id)
        : (srcAppid + '_' + dramaId + '_' + launchMs),
      duration: cfg.durationSec,
      session_id: sessionId,
      scene: scene,
      scene_note: sceneNote,
      hot_launch_duration: nextEarnSec,
      now_timestamp: nowSec,
      ext_info: extInfo
    };
    return invokeHot('action=reportviewingduration', viewPayload).then(function(r1) {
      var viewingOk = false;
      var viewingErr = null;
      if (r1 && r1.timeout) {
        viewingErr = 'timeout';
      } else if (r1 && r1.invokeError) {
        viewingErr = r1.invokeError;
      } else {
        var outer1 = (r1 && r1.data) || {};
        var inner1 = tryJson(outer1.data);
        var baseResp = inner1 && inner1.base_resp;
        if (outer1.err_no === 0 && (!baseResp || baseResp.ret === 0)) {
          viewingOk = true;
        } else {
          viewingErr = outer1.data !== undefined ? String(outer1.data).slice(0, 160) : ((r1 && r1.errMsg) || 'err');
        }
      }
      return callBbsStatus(viewingOk, viewingErr);
    });
  })()`;
}

function drainNetEventsExpression(afterSeq = 0) {
  const s = Number(afterSeq) || 0;
  return `(function(){
    var S = globalThis.__GB_NET_MON__;
    if (!S || !Array.isArray(S.events)) return { hooked: false, events: [] };
    var out = [];
    for (var i = 0; i < S.events.length; i++) {
      if (S.events[i].seq > ${s}) out.push(S.events[i]);
    }
    S.events = [];
    return { hooked: !!S.hooked, events: out };
  })()`;
}

function keepAliveExpression() {
  return `(function(){
    return new Promise(function(resolve){
      if (typeof wx === 'undefined' || typeof wx.checkSession !== 'function') {
        resolve({ ok: false, action: 'none', reason: 'no-wx' });
        return;
      }
      var settled = false;
      var finish = function(out) {
        if (!settled) { settled = true; resolve(out); }
      };
      setTimeout(function(){ finish({ ok: false, action: 'checkSession', err: 'timeout' }); }, 2000);
      try {
        wx.checkSession({
          success: function(res) {
            finish({ ok: true, action: 'checkSession', errMsg: (res && res.errMsg) || 'checkSession:ok' });
          },
          fail: function(err) {
            var checkErr = (err && err.errMsg) || String(err || 'fail');
            if (typeof wx.login !== 'function') {
              finish({ ok: false, action: 'checkSession', err: checkErr });
              return;
            }
            wx.login({
              success: function(lres) {
                finish({
                  ok: true,
                  action: 'relogin',
                  checkErr: checkErr,
                  hasCode: !!(lres && lres.code),
                  errMsg: (lres && lres.errMsg) || 'login:ok'
                });
              },
              fail: function(lerr) {
                finish({
                  ok: false,
                  action: 'relogin',
                  checkErr: checkErr,
                  err: (lerr && lerr.errMsg) || String(lerr || 'fail')
                });
              }
            });
          }
        });
      } catch (e) {
        finish({ ok: false, action: 'checkSession', err: String(e) });
      }
    });
  })()`;
}

async function identifyServiceContexts(conn) {
  if (conn.mainCtx !== null && conn.appServiceCtx !== null) {
    await ensureAppRuntimeInfo(conn);
    await ensureLaunchTimestamp(conn);
    return;
  }
  const now = Date.now();
  if (now - conn.serviceCtxCheckedAt < 3000) return;
  conn.serviceCtxCheckedAt = now;
  const candidates = new Set([3, 4, 2, 1, 5, 6, 7, 8, ...conn.knownCtx]);
  const probeExpr = serviceContextProbeExpression();
  const results = await Promise.all(Array.from(candidates).map(async (cid) => {
    const r = await conn.evaluate(probeExpr, cid, 900);
    return { cid, r };
  }));
  for (const { cid, r } of results) {
    if (!r.ok) continue;
    conn.knownCtx.add(cid);
    if (!r.value || typeof r.value !== 'object') continue;
    if (r.value.isMain && conn.mainCtx === null) {
      conn.mainCtx = cid;
    }
    if (r.value.isApp && conn.appServiceCtx === null) {
      conn.appServiceCtx = cid;
    }
  }
  await ensureAppRuntimeInfo(conn);
  await ensureLaunchTimestamp(conn);
}

async function ensureLaunchTimestamp(conn) {
  if (conn.mainCtx === null || conn.launchAt > 0) return;
  const now = Date.now();
  if (now - conn.launchAtCheckedAt < 10000) return;
  conn.launchAtCheckedAt = now;
  const expr = "(function(){try{var l=typeof __wxConfig!=='undefined'&&__wxConfig&&__wxConfig.appLaunchInfo;var ts=l&&Number(l.clickTimestamp);return (ts&&isFinite(ts)&&ts>0)?Math.floor(ts):0;}catch(e){return 0;}})()";
  const r = await conn.evaluate(expr, conn.mainCtx, 1000);
  if (!r.ok) {
    if (r.error && r.error.includes('Cannot find context')) {
      conn.mainCtx = null;
      conn.netHookInstalled = false;
    }
    return;
  }
  if (typeof r.value === 'number' && Number.isFinite(r.value) && r.value > 0) {
    conn.launchAt = Math.floor(r.value);
  }
}

async function ensureAppRuntimeInfo(conn) {
  if (conn.appServiceCtx === null || (conn.appVersion && conn.deviceVersion)) return;
  const now = Date.now();
  if (now - conn.appInfoCheckedAt < 10000) return;
  conn.appInfoCheckedAt = now;
  const expr = "(function(){try{var a=typeof wx!=='undefined'&&wx.getAccountInfoSync?wx.getAccountInfoSync():null;var s=typeof wx!=='undefined'&&wx.getSystemInfoSync?wx.getSystemInfoSync():null;return{appVersion:(a&&a.miniProgram&&a.miniProgram.version)||'',deviceVersion:(s&&s.system)||''};}catch(e){return null;}})()";
  const r = await conn.evaluate(expr, conn.appServiceCtx, 1200);
  if (!r.ok || !r.value || typeof r.value !== 'object') return;
  if (typeof r.value.appVersion === 'string' && r.value.appVersion) conn.appVersion = r.value.appVersion;
  if (typeof r.value.deviceVersion === 'string' && r.value.deviceVersion) conn.deviceVersion = r.value.deviceVersion;
}

async function readDramaInfoAcrossContexts(conn, primaryCid) {
  const candidates = [];
  if (primaryCid !== null && primaryCid !== undefined) candidates.push(primaryCid);
  for (const cid of [...conn.videoCtx, ...conn.popcornCtx]) {
    if (!candidates.includes(cid)) candidates.push(cid);
  }
  if (candidates.length === 0) return null;
  const expr = readDramaInfoExpression();
  const resList = await Promise.all(candidates.map((cid) => conn.evaluate(expr, cid, 900)));
  for (const r of resList) {
    if (r.ok && r.value && typeof r.value === 'object' && (r.value.dramaId || r.value.srcAppid)) {
      return r.value;
    }
  }
  return null;
}

async function runDirectReport(conn, mode, durationSec, showPopcorn, domInfo) {
  if (!conn || conn.mainCtx === null) {
    return { ok: false, reason: 'no-main-ctx' };
  }
  const info = domInfo || {};
  const expr = directReportPopcornExpression({
    mode,
    durationSec,
    showPopcorn,
    dramaId: info.dramaId || '',
    srcAppid: info.srcAppid || '',
    serialNo: typeof info.serialNo === 'number' ? info.serialNo : null,
    appVersion: conn.appVersion || '',
    deviceVersion: conn.deviceVersion || '',
    cstDate: cstDateString(),
  });
  const r = await conn.evaluate(expr, conn.mainCtx, 6500);
  if (!r.ok) {
    if (r.error && r.error.includes('Cannot find context')) {
      conn.mainCtx = null;
      conn.netHookInstalled = false;
    }
    return { ok: false, reason: r.error || 'eval-failed' };
  }
  if (!r.value || typeof r.value !== 'object') {
    return { ok: false, reason: 'empty-result' };
  }
  return r.value;
}

async function ensureNetMonitor(conn) {
  if (conn.mainCtx === null || conn.netHookInstalled) return conn.netHookInstalled;
  const r = await conn.evaluate(installNetMonitorExpression(), conn.mainCtx, 1200);
  if (r.ok && r.value && r.value.ok) {
    conn.netHookInstalled = true;
    if (!r.value.already) {
      log(`[miniapp:${conn.id}] slot=${conn.slot} net monitor installed (ctx=${conn.mainCtx})`);
    }
  } else if (r.error && r.error.includes('Cannot find context')) {
    conn.mainCtx = null;
    conn.netHookInstalled = false;
  }
  return conn.netHookInstalled;
}

function logNetEvent(conn, ev) {
  if (!ev || !ev.kind) return;
  if (ev.kind === 'reportviewingduration') {
    if (ev.phase === 'req') {
      const q = ev.req || {};
      log(`[miniapp:${conn.id}] slot=${conn.slot} net reportviewingduration req drama=${q.dramaId || '-'} duration=${q.duration} hotLaunch=${q.hotLaunch}`);
    } else if (ev.phase === 'res') {
      const rs = ev.res || {};
      log(`[miniapp:${conn.id}] slot=${conn.slot} net reportviewingduration res errNo=${rs.errNo} errMsg=${rs.errMsg || '-'} body=${rs.raw || '-'}`);
    }
    return;
  }
  if (ev.kind === 'reportbbstaskstatus') {
    if (ev.phase === 'req') {
      const q = ev.req || {};
      log(`[miniapp:${conn.id}] slot=${conn.slot} net reportbbstaskstatus req drama=${q.dramaId || '-'} show=${q.showPopcorn} watchThis=${q.watchThis} watchDay=${q.watchDay} auth=${q.hasAuth ? q.authPrefix : 'none'}`);
    } else if (ev.phase === 'res') {
      const rs = ev.res || {};
      const errExtra = rs.raw ? ` raw=${rs.raw}` : '';
      log(`[miniapp:${conn.id}] slot=${conn.slot} net reportbbstaskstatus res errNo=${rs.errNo} errMsg=${rs.errMsg || '-'} msg=${rs.errorMessage || '-'} total=${rs.totalPopcorn} watchAll=${rs.watchAllTime} date=${rs.nowDate || '-'} rules=${rs.rulesLen}${errExtra}`);
    }
  }
}

async function drainAndLogNetEvents(conn) {
  if (conn.mainCtx === null || !conn.netHookInstalled) return;
  const r = await conn.evaluate(drainNetEventsExpression(conn.netEventSeq), conn.mainCtx, 1200);
  if (!r.ok) {
    if (r.error && r.error.includes('Cannot find context')) {
      conn.mainCtx = null;
      conn.netHookInstalled = false;
    }
    return;
  }
  if (!r.value || !r.value.hooked) {
    conn.netHookInstalled = false;
    return;
  }
  const events = Array.isArray(r.value.events) ? r.value.events : [];
  for (const ev of events) {
    if (typeof ev.seq === 'number' && ev.seq > conn.netEventSeq) {
      conn.netEventSeq = ev.seq;
    }
    logNetEvent(conn, ev);
    if (ev.kind === 'reportviewingduration' || ev.kind === 'reportbbstaskstatus') {
      const evAt = typeof ev.at === 'number' ? ev.at : Date.now();
      if (evAt > conn.lastReportActivityAt) conn.lastReportActivityAt = evAt;
      if (ev.kind === 'reportviewingduration' && evAt > conn.lastViewingReportAt) {
        conn.lastViewingReportAt = evAt;
      }
    }
    if (ev.kind === 'reportbbstaskstatus' && ev.phase === 'res' && ev.res) {
      const bbsOk = ev.res.errNo === 0 && ev.res.errorMessage === 'OK';
      if (bbsOk && typeof ev.res.totalPopcorn === 'number') {
        conn.pendingBbsReport = {
          totalPopcorn: ev.res.totalPopcorn,
          watchAllTime: typeof ev.res.watchAllTime === 'number' ? ev.res.watchAllTime : null,
          nowDate: ev.res.nowDate || null,
          ok: true,
          at: ev.at || Date.now(),
        };
      }
    }
    const sc = conn.syncPlayCheck;
    if (sc && typeof ev.at === 'number' && ev.at >= sc.startedAt) {
      if (ev.kind === 'reportviewingduration') {
        if (ev.phase === 'req') { sc.sawViewingReq = true; sc.lastReqAt = Date.now(); }
        if (ev.phase === 'res') sc.sawViewingRes = true;
      } else if (ev.kind === 'reportbbstaskstatus') {
        if (ev.phase === 'req') { sc.sawBbsReq = true; sc.lastReqAt = Date.now(); }
        if (ev.phase === 'res') {
          sc.sawBbsRes = true;
          if (!sc.bbsResAt) sc.bbsResAt = Date.now();
          if (ev.res) {
            if (typeof ev.res.totalPopcorn === 'number') sc.bbsTotalPopcorn = ev.res.totalPopcorn;
            if (ev.res.nowDate) sc.bbsNowDate = ev.res.nowDate;
            sc.bbsOk = ev.res.errNo === 0 && ev.res.errorMessage === 'OK';
          }
        }
      }
      if (!sc.readyAt && sc.sawViewingRes && sc.sawBbsRes) {
        sc.readyAt = Date.now();
      }
    }
  }
}

async function runKeepAlive(conn, forceLog = false) {
  if (conn.appServiceCtx === null) return null;
  conn.lastKeepAliveAt = Date.now();
  const r = await conn.evaluate(keepAliveExpression(), conn.appServiceCtx, 2500);
  if (!r.ok) {
    if (r.error && r.error.includes('Cannot find context')) {
      conn.appServiceCtx = null;
    }
    return null;
  }
  const val = r.value || {};
  const ok = !!val.ok;
  const changed = conn.lastKeepAliveOk === null || conn.lastKeepAliveOk !== ok || val.action === 'relogin';
  conn.lastKeepAliveOk = ok;
  if (forceLog || changed || !ok) {
    if (ok) {
      const extra = val.action === 'relogin' ? ` checkErr=${val.checkErr} hasCode=${val.hasCode}` : '';
      log(`[miniapp:${conn.id}] slot=${conn.slot} keepalive ${val.action} ok (${val.errMsg || '-'})${extra}`);
    } else {
      log(`[miniapp:${conn.id}] slot=${conn.slot} keepalive ${val.action || 'checkSession'} failed (${val.err || val.reason || 'unknown'})`);
    }
  }
  return val;
}

function isTarget(conn) {
  return conn.appid === TARGET_APPID;
}

function assignTargetSlot(conn) {
  if (conn.slot !== null) return conn.slot;
  const used = new Set();
  for (const c of miniapps) {
    if (c !== conn && isTarget(c) && c.slot !== null) used.add(c.slot);
  }
  let slot = 1;
  while (used.has(slot)) slot++;
  conn.slot = slot;
  return slot;
}

function applyThresholdTransition(conn, score, limit, confirmTicks, label = '') {
  const tagNote = label ? ` (${label})` : '';
  if (score >= limit) {
    conn.belowLimitStreak = 0;
    if (!conn.pausedByLimit) {
      conn.pausedByLimit = true;
      log(`[miniapp:${conn.id}] slot=${conn.slot} popcorn=${score}${tagNote} >= ${limit}, pausing`);
      return true;
    }
    return false;
  }
  if (conn.pausedByLimit) {
    conn.belowLimitStreak += 1;
    if (conn.belowLimitStreak >= confirmTicks) {
      conn.pausedByLimit = false;
      conn.belowLimitStreak = 0;
      bumpResumeToken(conn);
      log(`[miniapp:${conn.id}] slot=${conn.slot} popcorn=${score}${tagNote} < ${limit}, auto-resuming (token=${conn.resumeToken})`);
      return true;
    }
  }
  return false;
}

function updatePopcornState(
  conn,
  bestPopcorn,
  needFullScan,
  limit = popcornLimit,
  confirmTicks = RESET_CONFIRM_TICKS,
  options = {},
) {
  const parsed = parsePopcornEvalResult(bestPopcorn);
  if (parsed === null) {
    if (needFullScan) {
      conn.popcornScore = null;
      conn.popcornSource = null;
      conn.tagPopcornScore = null;
      conn.dialogPopcornScore = null;
    }
    return false;
  }

  const { tagScore, dialogScore } = parsed;
  conn.tagPopcornScore = tagScore;
  conn.dialogPopcornScore = dialogScore;
  conn.popcornUpdatedAt = Date.now();

  if (dialogScore !== null) {
    conn.lastDialogCompareScore = dialogScore;
    const diff = tagScore !== null ? Math.abs(tagScore - dialogScore) : 0;
    const compareMismatch = tagScore !== null && diff > POPCORN_COMPARE_DIFF_THRESHOLD;
    const tagOverWhileDialogUnder = tagScore !== null && tagScore >= limit && dialogScore < limit;
    const tagUnderWhileDialogOver = tagScore !== null && dialogScore >= limit && tagScore < limit;

    if (tagOverWhileDialogUnder || (tagScore !== null && tagScore - dialogScore > POPCORN_COMPARE_DIFF_THRESHOLD)) {
      conn.staleTagBaseline = tagScore;
      conn.dialogAtStaleBaseline = dialogScore;
      conn.staleUnderLimitTag = null;
    } else if (tagUnderWhileDialogOver) {
      conn.staleTagBaseline = null;
      conn.dialogAtStaleBaseline = null;
      conn.staleUnderLimitTag = tagScore;
    } else {
      conn.staleTagBaseline = null;
      conn.dialogAtStaleBaseline = null;
      conn.staleUnderLimitTag = null;
    }

    conn.popcornScore = dialogScore;
    conn.popcornSource = 'dialog';

    const fastConfirm = Boolean(options.confirmedDialog || compareMismatch || tagOverWhileDialogUnder);
    const requiredTicks = fastConfirm ? 1 : confirmTicks;
    const label = compareMismatch
      ? `dialog, diff=${diff} > ${POPCORN_COMPARE_DIFF_THRESHOLD}`
      : 'dialog';
    const changed = applyThresholdTransition(conn, dialogScore, limit, requiredTicks, label);
    if (!changed && dialogScore < limit && !conn.pausedByLimit && compareMismatch && options.confirmedDialog && options.playingCount === 0) {
      bumpResumeToken(conn);
      log(`[miniapp:${conn.id}] slot=${conn.slot} popcorn compare diff=${diff} > ${POPCORN_COMPARE_DIFF_THRESHOLD} (tag=${tagScore}, dialog=${dialogScore}), resuming playback (token=${conn.resumeToken})`);
      return true;
    }
    return changed;
  }

  if (conn.staleTagBaseline !== null) {
    const tagRefreshed = tagScore < limit && (
      tagScore <= conn.staleTagBaseline - POPCORN_COMPARE_DIFF_THRESHOLD ||
      (conn.staleTagBaseline >= limit && tagScore < conn.staleTagBaseline)
    );
    if (tagRefreshed) {
      conn.staleTagBaseline = null;
      conn.dialogAtStaleBaseline = null;
      log(`[miniapp:${conn.id}] slot=${conn.slot} stale tag refreshed (tag=${tagScore} < ${limit})`);
    } else {
      const baseDialog = conn.dialogAtStaleBaseline !== null ? conn.dialogAtStaleBaseline : 0;
      const estimatedScore = baseDialog + Math.max(0, tagScore - conn.staleTagBaseline);
      conn.popcornScore = estimatedScore;
      conn.popcornSource = 'dialog';
      return applyThresholdTransition(conn, estimatedScore, limit, confirmTicks, 'estimated');
    }
  }

  if (conn.staleUnderLimitTag !== null) {
    const dialogStillOver = conn.lastDialogCompareScore === null || conn.lastDialogCompareScore >= limit;
    if (tagScore === conn.staleUnderLimitTag && dialogStillOver) {
      if (conn.lastDialogCompareScore !== null) {
        conn.popcornScore = conn.lastDialogCompareScore;
        conn.popcornSource = 'dialog';
      }
      conn.belowLimitStreak = 0;
      if (!conn.pausedByLimit) {
        conn.pausedByLimit = true;
        return true;
      }
      return false;
    }
    conn.staleUnderLimitTag = null;
  }

  conn.popcornScore = tagScore;
  conn.popcornSource = 'tag';
  return applyThresholdTransition(conn, tagScore, limit, confirmTicks);
}

function parsePopcornEvalResult(value) {
  if (!value || typeof value !== 'object') return null;
  const rawScore = (typeof value.score === 'number' && Number.isFinite(value.score)) ? Math.floor(value.score) : null;
  const tagScore = (typeof value.tagScore === 'number' && Number.isFinite(value.tagScore))
    ? Math.floor(value.tagScore)
    : (value.source === 'tag' ? rawScore : null);
  const dialogScore = (typeof value.dialogScore === 'number' && Number.isFinite(value.dialogScore))
    ? Math.floor(value.dialogScore)
    : (value.source === 'dialog' ? rawScore : null);
  if (tagScore === null && dialogScore === null) return null;
  return {
    score: dialogScore !== null ? dialogScore : tagScore,
    source: value.source || (dialogScore !== null ? 'dialog' : 'tag'),
    tagScore,
    dialogScore,
  };
}

async function readPopcornAcrossContexts(conn, primaryCid) {
  const expr = readPopcornOnlyExpression();
  const primary = await conn.evaluate(expr, primaryCid, 1500);
  let tagScore = null;
  let dialogScore = null;
  if (primary.ok) {
    const parsed = parsePopcornEvalResult(primary.value);
    if (parsed) {
      tagScore = parsed.tagScore;
      dialogScore = parsed.dialogScore;
    }
  }
  if (dialogScore === null) {
    const extras = Array.from(new Set([...conn.popcornCtx, ...conn.videoCtx, ...conn.knownCtx]))
      .filter((cid) => cid !== primaryCid);
    if (extras.length > 0) {
      const resList = await Promise.all(extras.map((cid) => conn.evaluate(expr, cid, 1200)));
      for (const r of resList) {
        if (!r.ok) continue;
        const parsed = parsePopcornEvalResult(r.value);
        if (!parsed) continue;
        if (tagScore === null && parsed.tagScore !== null) tagScore = parsed.tagScore;
        if (parsed.dialogScore !== null) {
          dialogScore = parsed.dialogScore;
          break;
        }
      }
    }
  }
  if (tagScore === null && dialogScore === null) return null;
  return { tagScore, dialogScore };
}

async function probePopcornDialog(conn, tagCid) {
  if (!conn || conn.ws.readyState !== WebSocket.OPEN || tagCid === null || tagCid === undefined) {
    return null;
  }
  const openRes = await conn.evaluate(openPopcornDialogExpression(), tagCid, 1800);
  if (!openRes.ok || !openRes.value || !openRes.value.ok) {
    return null;
  }
  const openedByProbe = !openRes.value.alreadyOpen;
  let sampled = null;
  try {
    if (!openedByProbe) {
      sampled = await readPopcornAcrossContexts(conn, tagCid);
    } else {
      await sleep(1000);
      let prevDialog = null;
      for (let attempt = 0; attempt < 5; attempt++) {
        const snap = await readPopcornAcrossContexts(conn, tagCid);
        if (snap && snap.dialogScore !== null) {
          sampled = snap;
          if (prevDialog !== null && prevDialog === snap.dialogScore) {
            break;
          }
          prevDialog = snap.dialogScore;
        }
        await sleep(350);
      }
    }
  } finally {
    if (openedByProbe) {
      for (let closeTry = 0; closeTry < 2; closeTry++) {
        const closeRes = await conn.evaluate(closePopcornDialogExpression(), tagCid, 1500);
        if (!closeRes.ok || !closeRes.value || !closeRes.value.stillOpen) break;
        await sleep(400);
      }
    }
  }
  return sampled;
}

async function evaluateAgent(conn, contextId, timeoutMs = 1800) {
  const forcePause = Boolean(conn.pausedByLimit && (!conn.syncPlayCheck || conn.syncPlayCheck.flushing));
  const r = await conn.evaluate(
    agentExpression(desiredRate, desiredLoop, desiredMute, forcePause, conn.resumeToken, conn.reloadToken),
    contextId,
    timeoutMs,
  );
  if (!r.ok) {
    if (r.error && r.error.includes('Cannot find context')) {
      conn.videoCtx.delete(contextId);
      conn.popcornCtx.delete(contextId);
      conn.knownCtx.delete(contextId);
      return { ok: false, missing: true, count: 0, playing: 0, popcorn: null, profile: null, hidden: null, bgResumed: 0 };
    }
    return { ok: false, missing: false, count: 0, playing: 0, popcorn: null, profile: null, hidden: null, bgResumed: 0 };
  }
  conn.knownCtx.add(contextId);
  let count = 0;
  let playing = 0;
  let popcorn = null;
  let profile = null;
  let hidden = null;
  let bgResumed = 0;
  if (typeof r.value === 'number') {
    count = r.value;
  } else if (r.value && typeof r.value === 'object') {
    count = typeof r.value.videos === 'number' ? r.value.videos : 0;
    playing = typeof r.value.playing === 'number' ? r.value.playing : 0;
    if (typeof r.value.hidden === 'boolean') hidden = r.value.hidden;
    if (typeof r.value.bgResumed === 'number' && Number.isFinite(r.value.bgResumed)) {
      bgResumed = Math.max(0, Math.floor(r.value.bgResumed));
    }
    popcorn = parsePopcornEvalResult(r.value.popcorn);
    if (r.value.profile && typeof r.value.profile === 'object') {
      const nickname = typeof r.value.profile.nickname === 'string' ? r.value.profile.nickname.trim() : '';
      const avatarUrl = typeof r.value.profile.avatarUrl === 'string' ? r.value.profile.avatarUrl.trim() : '';
      if (nickname || avatarUrl) profile = { nickname, avatarUrl };
    }
  }
  if (count > 0) conn.videoCtx.add(contextId);
  if (popcorn !== null) conn.popcornCtx.add(contextId);
  else conn.popcornCtx.delete(contextId);
  return { ok: true, missing: false, count, playing, popcorn, profile, hidden, bgResumed };
}

let activeTick = null;
let queuedTick = null;
let queuedForce = false;

function resetNonTargetState(conn) {
  conn.videoCount = 0;
  conn.playingCount = 0;
  conn.popcornScore = null;
  conn.popcornSource = null;
  conn.tagPopcornScore = null;
  conn.dialogPopcornScore = null;
}

async function runTick(force = false) {
  for (const conn of miniapps) {
    if (conn.appid && !isTarget(conn)) {
      resetNonTargetState(conn);
      continue;
    }
    if (!conn.appid) {
      await identifyAppid(conn);
      if (!isTarget(conn)) {
        resetNonTargetState(conn);
        continue;
      }
    }
    assignTargetSlot(conn);

    const now = Date.now();
    await identifyServiceContexts(conn);
    await ensureNetMonitor(conn);
    await drainAndLogNetEvents(conn);

    let contexts = Array.from(new Set([...conn.videoCtx, ...conn.popcornCtx]));
    const needFullScan = force || contexts.length === 0 || now - conn.lastFullScan > 8000;
    if (needFullScan) {
      const scanMax = Math.max(12, conn.maxContextId);
      const set = new Set(conn.knownCtx);
      for (let i = 1; i <= scanMax; i++) set.add(i);
      contexts = Array.from(set).sort((a, b) => a - b);
      conn.lastFullScan = now;
    }

    let total = 0;
    let totalPlaying = 0;
    let maxAlive = 0;
    let bestTag = null;
    let bestTagHasVideo = false;
    let bestTagCid = null;
    let bestDialog = null;
    let bestDialogHasVideo = false;
    let foundProfile = null;
    let videoHidden = null;
    let bgResumedTotal = 0;
    const absorbPopcorn = (r) => {
      if (!r || !r.ok) return;
      if (r.profile && !foundProfile) foundProfile = r.profile;
      if (r.count > 0 && r.hidden !== null) videoHidden = r.hidden;
      if (r.bgResumed > 0) bgResumedTotal += r.bgResumed;
      if (r.popcorn === null) return;
      const hasVideo = r.count > 0;
      const parsed = parsePopcornEvalResult(r.popcorn);
      if (!parsed) return;
      if (parsed.tagScore !== null && (bestTag === null || (hasVideo && !bestTagHasVideo))) {
        bestTag = parsed.tagScore;
        bestTagHasVideo = hasVideo;
        bestTagCid = r.cid;
      }
      if (parsed.dialogScore !== null && (bestDialog === null || (hasVideo && !bestDialogHasVideo))) {
        bestDialog = parsed.dialogScore;
        bestDialogHasVideo = hasVideo;
      }
    };
    const results = await Promise.all(contexts.map(async (cid) => {
      const r = await evaluateAgent(conn, cid);
      return { cid, ...r };
    }));
    for (const r of results) {
      if (r.ok) {
        if (r.cid > maxAlive) maxAlive = r.cid;
        if (r.count > 0) total += r.count;
        if (r.playing > 0) totalPlaying += r.playing;
        absorbPopcorn(r);
      }
    }
    // Expand upper context bound dynamically when active IDs approach the ceiling or no video was found yet.
    if (needFullScan && (maxAlive >= conn.maxContextId - 2 || total === 0) && conn.maxContextId < 64) {
      const prevMax = conn.maxContextId;
      let misses = 0;
      const probeLimit = Math.min(64, prevMax + 16);
      for (let baseCid = prevMax + 1; baseCid <= probeLimit; baseCid += 4) {
        const batch = [];
        for (let cid = baseCid; cid < baseCid + 4 && cid <= probeLimit; cid++) batch.push(cid);
        const extras = await Promise.all(batch.map(async (cid) => ({ cid, ...(await evaluateAgent(conn, cid, 700)) })));
        let aborted = false;
        for (const extra of extras) {
          if (extra.ok) {
            misses = 0;
            if (extra.cid > conn.maxContextId) conn.maxContextId = Math.min(64, extra.cid + 4);
            if (extra.count > 0) total += extra.count;
            if (extra.playing > 0) totalPlaying += extra.playing;
            absorbPopcorn(extra);
          } else if (extra.missing) {
            misses++;
          } else {
            aborted = true;
          }
        }
        if (aborted || misses >= 6) break;
      }
    }
    conn.videoCount = total;
    conn.playingCount = totalPlaying;
    if (foundProfile) {
      const changed = (foundProfile.nickname && foundProfile.nickname !== conn.userNickname) ||
        (foundProfile.avatarUrl && foundProfile.avatarUrl !== conn.userAvatarUrl);
      if (foundProfile.nickname) conn.userNickname = foundProfile.nickname;
      if (foundProfile.avatarUrl) conn.userAvatarUrl = foundProfile.avatarUrl;
      if (changed) {
        log(`[miniapp:${conn.id}] profile nickname=${conn.userNickname || '-'} avatar=${conn.userAvatarUrl ? 'yes' : 'no'}`);
      }
    }

    const intervalMs = syncIntervalMs();
    const keepAliveMs = Math.min(KEEPALIVE_INTERVAL_MS, intervalMs);
    let confirmedDialog = false;
    let ranPeriodicCompare = false;
    let directHandled = false;
    let directReloadTriggered = false;
    let keepAliveRanThisTick = false;
    const todayCst = cstDateString(now);

    const pendingBbs = conn.pendingBbsReport;
    conn.pendingBbsReport = null;
    if (pendingBbs && pendingBbs.ok) {
      conn.serverPopcorn = {
        score: pendingBbs.totalPopcorn,
        date: pendingBbs.nowDate || todayCst,
        watchAll: pendingBbs.watchAllTime,
        tagAtFetch: bestTag,
        fetchedAt: pendingBbs.at || now,
      };
    }

    if (total > 0 && conn.lastPeriodicReportAt === 0 && !conn.pausedByLimit && (bestTag === null || bestTag < popcornLimit)) {
      conn.lastPeriodicReportAt = now;
      if (!conn.lastViewingReportAt) conn.lastViewingReportAt = now;
      if (conn.lastKeepAliveAt === 0) {
        await runKeepAlive(conn, false);
        keepAliveRanThisTick = true;
      }
    }

    const duePeriodicReport = total > 0 && !conn.syncPlayCheck && (
      conn.lastPeriodicReportAt === 0
        ? (conn.pausedByLimit || (bestTag !== null && bestTag >= popcornLimit))
        : (now - conn.lastPeriodicReportAt >= intervalMs)
    );

    if (duePeriodicReport) {
      await runKeepAlive(conn, true);
      keepAliveRanThisTick = true;
      const knownUnderLimitToday = (conn.staleTagBaseline !== null && conn.dialogAtStaleBaseline !== null && conn.dialogAtStaleBaseline < popcornLimit) ||
        (conn.serverPopcorn && conn.serverPopcorn.date === todayCst && conn.serverPopcorn.score < popcornLimit);
      const isPausedCheck = Boolean(conn.pausedByLimit || (!knownUnderLimitToday && bestTag !== null && bestTag >= popcornLimit && bestDialog === null));
      const lastActivityAt = Math.max(conn.lastViewingReportAt || 0, conn.lastReportActivityAt || 0);
      const recentNaturalMs = lastActivityAt > 0 ? Math.max(0, now - lastActivityAt) : Infinity;

      if (!isPausedCheck && conn.lastReportActivityAt > 0 && recentNaturalMs < (intervalMs - DIRECT_REPORT_RECENT_GRACE_MS)) {
        conn.lastPeriodicReportAt = now;
        conn.lastDialogCompareAt = now;
        directHandled = true;
        log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m direct-report skipped (recent natural report ${Math.round(recentNaturalMs / 1000)}s ago)`);
      } else {
        const mode = isPausedCheck ? 'probe' : 'earn';
        let durationSec = 0;
        if (mode === 'earn') {
          const baseMs = conn.lastViewingReportAt || conn.lastPeriodicReportAt || conn.connectedAt || (now - intervalMs);
          const rawElapsed = Math.round((now - baseMs) / 1000);
          const maxElapsed = Math.min(900, Math.round(intervalMs / 1000) + 60);
          durationSec = Math.min(Math.max(1, rawElapsed), maxElapsed);
        }
        const domInfo = await readDramaInfoAcrossContexts(conn, bestTagCid);
        const showScore = bestDialog !== null
          ? bestDialog
          : (conn.serverPopcorn && conn.serverPopcorn.date === todayCst
            ? conn.serverPopcorn.score
            : (bestTag !== null ? bestTag : 0));
        const dr = await runDirectReport(conn, mode, durationSec, showScore, domInfo);
        const drAt = Date.now();
        if (dr && dr.ok && typeof dr.totalPopcorn === 'number') {
          directHandled = true;
          conn.lastPeriodicReportAt = drAt;
          conn.lastDialogCompareAt = drAt;
          conn.lastReportActivityAt = drAt;
          if (mode === 'earn') conn.lastViewingReportAt = drAt;
          const drDate = dr.nowDate || cstDateString(drAt);
          conn.serverPopcorn = {
            score: dr.totalPopcorn,
            date: drDate,
            watchAll: dr.watchAllTime,
            tagAtFetch: bestTag,
            fetchedAt: drAt,
          };
          if (bestDialog === null) {
            bestDialog = dr.totalPopcorn;
            confirmedDialog = true;
          }
          conn.reloadToken += 1;
          conn.lastFullScan = 0;
          directReloadTriggered = true;
          const viewNote = mode === 'earn' ? `, viewing=${dr.viewingOk ? 'ok' : (dr.viewingErr || 'fail')}` : '';
          log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m direct-report (${mode}, duration=${dr.durationSec}s, drama=${dr.dramaId || '-'}${viewNote}) ok msg=${dr.errorMessage || 'OK'} total=${dr.totalPopcorn} watchAll=${dr.watchAllTime} date=${drDate} (tag=${bestTag})`);
          log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m direct-report auto-reload (token=${conn.reloadToken})`);
        } else {
          const retryDelay = Math.min(60000, intervalMs);
          conn.lastPeriodicReportAt = drAt - intervalMs + retryDelay;
          const reason = (dr && (dr.reason || dr.raw || dr.errorMessage || dr.err)) || 'unknown';
          log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m direct-report (${mode}, duration=${durationSec}s) failed (${reason}), falling back`);
        }
      }
    }

    if (!directHandled) {
      if (bestDialog !== null) {
        if (bestTag !== null && (conn.lastDialogCompareAt === 0 || now - conn.lastDialogCompareAt >= intervalMs)) {
          conn.lastDialogCompareAt = now;
          conn.lastPeriodicReportAt = now;
          ranPeriodicCompare = true;
          if (!keepAliveRanThisTick) {
            await runKeepAlive(conn, true);
            keepAliveRanThisTick = true;
          }
          log(`[miniapp:${conn.id}] slot=${conn.slot} popcorn compare (${syncIntervalMinutes}m, open): tag=${bestTag}, dialog=${bestDialog}, diff=${Math.abs(bestTag - bestDialog)}`);
        }
      } else if (bestTag !== null && total > 0 && bestTagCid !== null) {
        const dueByTimer = conn.lastDialogCompareAt > 0 && (now - conn.lastDialogCompareAt >= intervalMs);
        const dueOnOverLimitStart = conn.lastDialogCompareAt === 0 && (bestTag >= popcornLimit || conn.pausedByLimit);
        if (conn.lastDialogCompareAt === 0 && !dueOnOverLimitStart) {
          conn.lastDialogCompareAt = now;
          if (!keepAliveRanThisTick) {
            await runKeepAlive(conn, false);
            keepAliveRanThisTick = true;
          }
        } else if ((dueByTimer || dueOnOverLimitStart) && !conn.syncPlayCheck) {
          if (!keepAliveRanThisTick) {
            await runKeepAlive(conn, true);
            keepAliveRanThisTick = true;
          }
          const probed = await probePopcornDialog(conn, bestTagCid);
          const probedAt = Date.now();
          if (probed && probed.dialogScore !== null) {
            ranPeriodicCompare = true;
            confirmedDialog = true;
            conn.lastDialogCompareAt = probedAt;
            conn.lastPeriodicReportAt = probedAt;
            if (probed.tagScore !== null) bestTag = probed.tagScore;
            bestDialog = probed.dialogScore;
            const cmpDiff = bestTag !== null ? Math.abs(bestTag - bestDialog) : 0;
            log(`[miniapp:${conn.id}] slot=${conn.slot} popcorn compare (${syncIntervalMinutes}m): tag=${bestTag}, dialog=${bestDialog}, diff=${cmpDiff}`);
          } else {
            const retryDelay = Math.min(60000, intervalMs);
            conn.lastDialogCompareAt = probedAt - intervalMs + retryDelay;
            conn.lastPeriodicReportAt = probedAt - intervalMs + retryDelay;
          }
        }
      }
    }
    if (!ranPeriodicCompare && !keepAliveRanThisTick && now - conn.lastKeepAliveAt >= keepAliveMs) {
      await runKeepAlive(conn, false);
    }

    if (!conn.syncPlayCheck && pendingBbs && pendingBbs.ok && bestDialog === null) {
      const serverUnderWhilePaused = pendingBbs.totalPopcorn < popcornLimit &&
        (conn.pausedByLimit || (bestTag !== null && bestTag >= popcornLimit));
      const serverOverWhileUnder = pendingBbs.totalPopcorn >= popcornLimit &&
        !conn.pausedByLimit && (bestTag === null || bestTag < popcornLimit);
      if (serverUnderWhilePaused || serverOverWhileUnder) {
        bestDialog = pendingBbs.totalPopcorn;
        confirmedDialog = true;
        log(`[miniapp:${conn.id}] slot=${conn.slot} reportbbstaskstatus sync total=${pendingBbs.totalPopcorn} (date=${pendingBbs.nowDate || '-'}, tag=${bestTag})`);
      }
    }

    if (bestDialog === null && conn.serverPopcorn && conn.serverPopcorn.date === todayCst) {
      const sp = conn.serverPopcorn;
      const frozenOrLagging = bestTag === null || bestTag === sp.tagAtFetch || bestTag < sp.score;
      if (!conn.pausedByLimit && frozenOrLagging && sp.score > (bestTag || 0)) {
        bestDialog = sp.score;
      } else if (conn.pausedByLimit && sp.score >= popcornLimit && (bestTag === null || bestTag < popcornLimit)) {
        bestDialog = sp.score;
      }
    }

    let bestPopcorn = null;
    if (bestDialog !== null || bestTag !== null) {
      bestPopcorn = {
        score: bestDialog !== null ? bestDialog : bestTag,
        source: bestDialog !== null ? 'dialog' : 'tag',
        tagScore: bestTag,
        dialogScore: bestDialog,
      };
    }

    const wasPausedBeforeUpdate = conn.pausedByLimit;
    let actionNeeded = updatePopcornState(
      conn,
      bestPopcorn,
      needFullScan,
      popcornLimit,
      RESET_CONFIRM_TICKS,
      { confirmedDialog, playingCount: conn.playingCount },
    );
    if (wasPausedBeforeUpdate && !conn.pausedByLimit) {
      conn.lastViewingReportAt = Date.now();
    }
    if (directReloadTriggered) {
      actionNeeded = true;
    }

    if (conn.syncPlayCheck) {
      if (!conn.pausedByLimit) {
        log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m sync-play cleared (score below limit)`);
        conn.syncPlayCheck = null;
      } else {
        const sc = conn.syncPlayCheck;
        const nowCheck = Date.now();
        const phaseElapsed = nowCheck - sc.phaseStartedAt;
        if (!sc.readyAt && sc.sawViewingReq && sc.sawBbsReq && sc.lastReqAt && (nowCheck - sc.lastReqAt >= 5000)) {
          sc.readyAt = nowCheck;
        }
        if (!sc.readyAt && sc.sawBbsRes && sc.bbsResAt && (nowCheck - sc.bbsResAt >= 2000)) {
          sc.readyAt = nowCheck;
        }
        const settled = sc.readyAt > 0 && (nowCheck - sc.readyAt >= SYNC_PLAY_SETTLE_MS);
        const maxWait = conn.netHookInstalled ? SYNC_PLAY_TIMEOUT_MS : 70000;
        const timedOut = sc.phase === 'playing' && (phaseElapsed >= maxWait);
        if (settled || timedOut) {
          const finishedPhase = sc.phase;
          conn.syncPlayCheck = null;
          conn.lastDialogCompareAt = nowCheck;
          if (sc.bbsTotalPopcorn !== null && sc.bbsTotalPopcorn < popcornLimit) {
            updatePopcornState(
              conn,
              {
                score: sc.bbsTotalPopcorn,
                source: 'dialog',
                tagScore: bestTag,
                dialogScore: sc.bbsTotalPopcorn,
              },
              false,
              popcornLimit,
              RESET_CONFIRM_TICKS,
              { confirmedDialog: true, playingCount: conn.playingCount },
            );
            log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m sync-play server total=${sc.bbsTotalPopcorn} < ${popcornLimit} (phase=${finishedPhase}, date=${sc.bbsNowDate || '-'}), continuing playback`);
          } else if (settled) {
            const skippedMsg = finishedPhase !== 'playing' ? 'skipped temp-play, ' : '';
            log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m sync-play done (${skippedMsg}phase=${finishedPhase}, viewing=${sc.sawViewingRes}, bbs=${sc.sawBbsRes}, total=${sc.bbsTotalPopcorn}, date=${sc.bbsNowDate || '-'}, ok=${sc.bbsOk}), restoring pause`);
          } else {
            log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m sync-play timeout after ${phaseElapsed}ms (viewingReq=${sc.sawViewingReq}, viewingRes=${sc.sawViewingRes}, bbsReq=${sc.sawBbsReq}, bbsRes=${sc.sawBbsRes}), restoring pause`);
          }
          actionNeeded = true;
        } else if (sc.phase === 'pulse-play') {
          if (conn.playingCount > 0 && !sc.pulsePlayingSince) {
            sc.pulsePlayingSince = nowCheck;
          }
          const playedEnough = sc.pulsePlayingSince > 0 && (nowCheck - sc.pulsePlayingSince >= SYNC_PULSE_PLAY_MS);
          if (playedEnough || phaseElapsed >= SYNC_PULSE_PLAY_MAX_MS) {
            sc.phase = 'pulse-pause';
            sc.phaseStartedAt = nowCheck;
            sc.flushing = true;
            actionNeeded = true;
            log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m sync-play pre-pause (checking for report packet)`);
          }
        } else if (sc.phase === 'pulse-pause') {
          const waitLimit = (sc.sawViewingReq || sc.sawBbsReq) ? (SYNC_PULSE_WAIT_MS + 2500) : SYNC_PULSE_WAIT_MS;
          if (phaseElapsed >= waitLimit) {
            sc.phase = 'playing';
            sc.flushing = false;
            sc.phaseStartedAt = nowCheck;
            bumpResumeToken(conn);
            actionNeeded = true;
            log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m sync-play pre-pause had no report, starting temp playback`);
          }
        } else if (sc.phase === 'playing') {
          const readyToFlush = conn.netHookInstalled && !sc.flushing && !sc.readyAt &&
            ((phaseElapsed >= SYNC_PLAY_FLUSH_MS && !sc.sawViewingReq && !sc.sawBbsReq) ||
             phaseElapsed >= SYNC_PLAY_FLUSH_MS + 10000);
          if (readyToFlush) {
            sc.flushing = true;
            sc.flushedAt = nowCheck;
            actionNeeded = true;
            log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m sync-play flushing report via pause (elapsed=${phaseElapsed}ms)`);
          }
        }
      }
    } else if (ranPeriodicCompare && conn.pausedByLimit && total > 0) {
      const startPhase = conn.netHookInstalled ? 'pulse-play' : 'playing';
      conn.syncPlayCheck = {
        phase: startPhase,
        startedAt: Date.now(),
        phaseStartedAt: Date.now(),
        pulsePlayingSince: 0,
        flushing: false,
        flushedAt: 0,
        sawViewingReq: false,
        sawViewingRes: false,
        sawBbsReq: false,
        sawBbsRes: false,
        bbsTotalPopcorn: null,
        bbsNowDate: null,
        bbsOk: null,
        bbsResAt: 0,
        lastReqAt: 0,
        readyAt: 0,
      };
      bumpResumeToken(conn);
      actionNeeded = true;
      log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m sync-play started (phase=${startPhase}, pausedByLimit=true)`);
    }

    if (actionNeeded) {
      const actionContexts = Array.from(new Set([...conn.videoCtx, ...conn.popcornCtx]));
      if (actionContexts.length > 0) {
        const after = await Promise.all(actionContexts.map((cid) => evaluateAgent(conn, cid)));
        conn.playingCount = after.reduce((sum, r) => sum + (r.ok && r.playing > 0 ? r.playing : 0), 0);
        for (const r of after) {
          if (r.ok && r.count > 0 && r.hidden !== null) videoHidden = r.hidden;
          if (r.ok && r.bgResumed > 0) bgResumedTotal += r.bgResumed;
        }
      }
      if (directReloadTriggered) {
        await sleep(1000);
        const cyc = await cycleEpisodesTwoThenOne(conn, bestTagCid);
        if (cyc && cyc.ok) {
          log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m auto-reload episode cycle 2->1 ok (initial=${cyc.initialSerial}, afterFirst=${cyc.afterFirst}, afterSecond=${cyc.afterSecond})`);
        } else {
          const reason = (cyc && cyc.reason) || 'unknown';
          log(`[miniapp:${conn.id}] slot=${conn.slot} ${syncIntervalMinutes}m auto-reload episode cycle 2->1 failed (${reason}, afterFirst=${cyc ? cyc.afterFirst : null}, afterSecond=${cyc ? cyc.afterSecond : null})`);
        }
        if (!conn.pausedByLimit) bumpResumeToken(conn);
        conn.lastFullScan = 0;
        if (actionContexts.length > 0) {
          const afterCycle = await Promise.all(actionContexts.map((cid) => evaluateAgent(conn, cid)));
          conn.playingCount = afterCycle.reduce((sum, r) => sum + (r.ok && r.playing > 0 ? r.playing : 0), 0);
          for (const r of afterCycle) {
            if (r.ok && r.count > 0 && r.hidden !== null) videoHidden = r.hidden;
            if (r.ok && r.bgResumed > 0) bgResumedTotal += r.bgResumed;
          }
        }
      }
    }

    const isStuckHiddenZero = conn.videoCount > 0 && conn.playingCount === 0 && !conn.pausedByLimit && videoHidden === true;
    const nowLog = Date.now();
    if (isStuckHiddenZero) {
      if (!conn.stuckBgZeroSince) conn.stuckBgZeroSince = nowLog;
      if (bgResumedTotal > 0) {
        if (conn.lastBgZeroLogAt === 0 || nowLog - conn.lastBgZeroLogAt >= BG_ZERO_LOG_INTERVAL_MS) {
          const suppressedNote = conn.bgZeroSuppressedCount > 0 ? `, suppressed=${conn.bgZeroSuppressedCount}` : '';
          log(`[miniapp:${conn.id}] slot=${conn.slot} bg-resume (${bgResumedTotal}x, playing=0/${conn.videoCount}, hidden=true${suppressedNote})`);
          conn.lastBgZeroLogAt = nowLog;
          conn.bgZeroSuppressedCount = 0;
        } else {
          conn.bgZeroSuppressedCount += bgResumedTotal;
        }
      }
      if (!directReloadTriggered && !conn.syncPlayCheck &&
          nowLog - conn.stuckBgZeroSince >= STUCK_BG_RELOAD_AFTER_MS &&
          nowLog - conn.lastStuckReloadAt >= STUCK_BG_RELOAD_COOLDOWN_MS) {
        conn.lastStuckReloadAt = nowLog;
        conn.reloadToken += 1;
        conn.lastFullScan = 0;
        const stuckSec = Math.round((nowLog - conn.stuckBgZeroSince) / 1000);
        log(`[miniapp:${conn.id}] slot=${conn.slot} stuck playing=0/${conn.videoCount} (hidden=true) for ${stuckSec}s, auto-reloading (token=${conn.reloadToken})`);
        const retryCtxs = Array.from(new Set([...conn.videoCtx, ...conn.popcornCtx]));
        if (retryCtxs.length > 0) {
          const retried = await Promise.all(retryCtxs.map((cid) => evaluateAgent(conn, cid)));
          conn.playingCount = retried.reduce((sum, r) => sum + (r.ok && r.playing > 0 ? r.playing : 0), 0);
          for (const r of retried) {
            if (r.ok && r.count > 0 && r.hidden !== null) videoHidden = r.hidden;
          }
        }
      }
    } else {
      conn.stuckBgZeroSince = 0;
      conn.lastBgZeroLogAt = 0;
      conn.bgZeroSuppressedCount = 0;
      if (bgResumedTotal > 0) {
        log(`[miniapp:${conn.id}] slot=${conn.slot} bg-resume (${bgResumedTotal}x, playing=${conn.playingCount}/${conn.videoCount}, hidden=${videoHidden})`);
      }
    }
    if (conn.videoCount > 0) {
      const isPlayingNow = conn.playingCount > 0;
      if (conn.lastLoggedPlaying === null) {
        if (!isPlayingNow) {
          log(`[miniapp:${conn.id}] slot=${conn.slot} state paused (playing=0/${conn.videoCount}, hidden=${videoHidden}, pausedByLimit=${conn.pausedByLimit})`);
        }
        conn.lastLoggedPlaying = isPlayingNow;
      } else if (conn.lastLoggedPlaying !== isPlayingNow) {
        log(`[miniapp:${conn.id}] slot=${conn.slot} state ${conn.lastLoggedPlaying ? 'playing' : 'paused'}->${isPlayingNow ? 'playing' : 'paused'} (playing=${conn.playingCount}/${conn.videoCount}, hidden=${videoHidden}, pausedByLimit=${conn.pausedByLimit})`);
        conn.lastLoggedPlaying = isPlayingNow;
      }
    } else {
      conn.lastLoggedPlaying = null;
    }

    // If all cached video/popcorn contexts vanished, rescan on the next tick.
    if ((conn.videoCtx.size === 0 && conn.videoCount === 0) || (conn.popcornCtx.size === 0 && bestPopcorn === null)) {
      conn.lastFullScan = 0;
    }
  }
}

function tick(force = false) {
  if (!activeTick) {
    const run = (async () => {
      try {
        await runTick(force);
      } finally {
        activeTick = null;
      }
    })();
    activeTick = run;
    return run;
  }
  if (!force) return activeTick;
  queuedForce = true;
  if (!queuedTick) {
    queuedTick = activeTick.catch(() => {}).then(() => {
      const f = queuedForce;
      queuedTick = null;
      queuedForce = false;
      return tick(f);
    });
  }
  return queuedTick;
}

function windowSnapshots() {
  const now = Date.now();
  const targets = Array.from(miniapps)
    .filter(isTarget)
    .sort((a, b) => (a.connSeq || 0) - (b.connSeq || 0));
  return targets.map((c, idx) => {
    const startedAt = c.launchAt || c.connectedAt || null;
    const uptimeSec = startedAt ? Math.max(0, Math.floor((now - startedAt) / 1000)) : null;
    return {
      id: c.id,
      slot: idx + 1,
      videos: c.videoCount || 0,
      playing: c.playingCount || 0,
      popcorn: c.popcornScore,
      popcornSource: c.popcornSource,
      tagPopcorn: c.tagPopcornScore,
      dialogPopcorn: c.lastDialogCompareScore,
      lastCompareAt: c.lastDialogCompareAt || null,
      startedAt,
      uptimeSec,
      pausedByLimit: !!(c.pausedByLimit && (!c.syncPlayCheck || c.syncPlayCheck.flushing)),
      syncChecking: !!c.syncPlayCheck,
      userNickname: c.userNickname || null,
      userAvatarUrl: c.userAvatarUrl || null,
    };
  });
}

function statusPayload() {
  const windows = windowSnapshots();
  const videos = windows.reduce((sum, w) => sum + (w.videos || 0), 0);
  return {
    ok: true,
    rate: desiredRate,
    loop: desiredLoop,
    mute: desiredMute,
    popcornLimit,
    syncIntervalMinutes,
    miniapps: windows.length,
    videos,
    windows,
    connected: windows.length > 0,
  };
}

function parseBoolFlag(raw) {
  if (raw === true || raw === 'true' || raw === '1' || raw === 1) return true;
  if (raw === false || raw === 'false' || raw === '0' || raw === 0) return false;
  return null;
}

function clampRate(rate) {
  const n = Number(rate);
  if (!Number.isFinite(n)) return null;
  return Math.round(Math.min(MAX_RATE, Math.max(MIN_RATE, n)) * 10000) / 10000;
}

const HTTP_HEADERS = {
  'content-type': 'application/json; charset=utf-8',
  'cache-control': 'no-store',
  'access-control-allow-origin': '*',
  'access-control-allow-methods': 'GET,POST,OPTIONS',
  'access-control-allow-headers': 'content-type',
};

function sendJson(res, code, obj) {
  res.writeHead(code, HTTP_HEADERS);
  res.end(JSON.stringify(obj));
}

function readBody(req) {
  return new Promise((resolve) => {
    let data = '';
    req.on('data', (chunk) => { data += chunk; if (data.length > 65536) req.destroy(); });
    req.on('end', () => resolve(data));
    req.on('error', () => resolve(''));
  });
}

const CONTROL_HTML = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>绿泡泡短剧倍速</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  :root { color-scheme: dark; }
  body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#15161a;color:#e8eaed;font-family:"Microsoft YaHei",system-ui,sans-serif}
  .card{width:min(560px,92vw);background:#202227;border:1px solid #33363d;border-radius:18px;padding:24px;box-shadow:0 20px 60px rgba(0,0,0,.45)}
  h1{font-size:20px;margin:0 0 6px}.sub{color:#9aa0a6;font-size:13px;margin-bottom:20px}
  .status{background:#181a1e;border-radius:12px;padding:12px 14px;font-size:13px;color:#aab0b8;margin-bottom:18px;line-height:1.7}
  .status b{color:#5ee08a}.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:8px}
  button{cursor:pointer;border:1px solid #373b43;background:#2a2d34;color:#e8eaed;border-radius:10px;padding:10px 4px;font-size:13px;transition:.15s}
  button:hover{background:#343841}button.active{background:#2f7d4f;border-color:#43a86b;color:#fff;font-weight:700}
  .row{display:flex;gap:8px;margin-top:12px}.row button{flex:1}
  .foot{margin-top:16px;color:#7d838b;font-size:12px;line-height:1.7}
</style></head><body><div class="card">
<h1>绿泡泡短剧倍速</h1><div class="sub">PC 微信小程序播放速度控制</div>
<div class="status" id="status">正在连接…</div>
<div class="grid" id="grid"></div>
<div class="row"><button onclick="adjust(-0.25)">－ 0.25</button><button onclick="setRate(1)">重置 1.0x</button><button onclick="adjust(0.25)">＋ 0.25</button></div>
<div class="foot">快捷键：Ctrl+Alt+↑ 加速 / Ctrl+Alt+↓ 减速（每次 0.1）/ Ctrl+Alt+0 重置<br>支持 0.01x ~ 10x。低于 0.0625x 时使用逐帧慢放（无音频）。插件会持续保持倍速。</div>
<div class="foot" id="popcorn">积分进度（38000分）　暂无短剧窗口</div>
</div><script>
const rates=[0.01,0.0625,0.1,0.25,0.5,0.75,1,1.25,1.5,2,2.5,3,5,8,10];
const grid=document.getElementById('grid');
rates.forEach(r=>{const b=document.createElement('button');b.textContent=r+'x';b.dataset.rate=r;b.onclick=()=>setRate(r);grid.appendChild(b)});
function fmtRate(r){return String(Number(r).toFixed(4)).replace(/0+$/,'').replace(/\.$/,'')}
function fmtPopcorn(s){const lim=s.popcornLimit||38000;const prefix='积分进度（'+lim+'分）';const ws=s.windows||[];if(!ws.length)return prefix+'　暂无短剧窗口';return prefix+'　'+ws.map((w,i)=>{const label=w.userNickname||('窗口'+(i+1));const img=w.userAvatarUrl?('<img src="'+w.userAvatarUrl.replace(/"/g,'&quot;')+'" style="width:16px;height:16px;border-radius:50%;vertical-align:middle;margin-right:4px">'):'';let val=(w.videos||0)>0?'非“微信支付提现笔笔省”渠道':'待播放';if(w.popcorn!=null){const pct=((w.popcorn/lim)*100).toFixed(2);const st=w.pausedByLimit?'已暂停':((w.playing||0)>0?'播放中':'已暂停');val=w.popcorn+' / '+pct+'%（'+st+'）'}return img+label.replace(/[<>&]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]))+'：'+val}).join('　')}
async function call(path,body){const opt=body?{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)}:{};const r=await fetch(path,opt);return r.json()}
async function refresh(){try{const s=await call('/api/status');document.getElementById('status').innerHTML=s.connected?('已连接：<b>'+s.miniapps+'</b> 个短剧窗口　视频：<b>'+s.videos+'</b> 个　当前倍速：<b>'+fmtRate(s.rate)+'x</b>'):'等待短剧窗口… 请在微信中打开「绿泡泡短剧」';document.getElementById('popcorn').innerHTML=fmtPopcorn(s);document.querySelectorAll('#grid button').forEach(b=>b.classList.toggle('active',Number(b.dataset.rate)===s.rate))}catch(e){document.getElementById('status').textContent='后台服务未启动'}}
async function setRate(r){await call('/api/speed',{rate:r});refresh()}
async function adjust(d){await call('/api/adjust',{delta:d});refresh()}
refresh();setInterval(refresh,1000);
</script></body></html>`;

const httpServer = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    const path = url.pathname;

    if (req.method === 'OPTIONS') {
      res.writeHead(204, HTTP_HEADERS);
      res.end();
      return;
    }

    if (req.method === 'GET' && (path === '/' || path === '/index.html')) {
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
      res.end(CONTROL_HTML);
      return;
    }

    if (req.method === 'GET' && path === '/api/status') {
      sendJson(res, 200, statusPayload());
      return;
    }

    if (req.method === 'GET' && path === '/api/popcorn') {
      sendJson(res, 200, { ok: true, popcornLimit, windows: windowSnapshots() });
      return;
    }

    if (req.method === 'POST' && path === '/api/popcorn_limit') {
      let body = {};
      try { body = JSON.parse(await readBody(req) || '{}'); } catch {}
      const nextLimit = clampPopcornLimit(firstDefined(url.searchParams.get('limit'), body.limit));
      if (nextLimit === null) { sendJson(res, 400, { ok: false, error: 'invalid limit' }); return; }
      popcornLimit = nextLimit;
      for (const conn of miniapps) {
        if (isTarget(conn) && conn.pausedByLimit && conn.popcornScore !== null && conn.popcornScore < popcornLimit) {
          conn.belowLimitStreak = Math.max(conn.belowLimitStreak, RESET_CONFIRM_TICKS - 1);
        }
      }
      await tick(true);
      sendJson(res, 200, statusPayload());
      return;
    }

    if (req.method === 'GET' && path === '/api/health') {
      sendJson(res, 200, { ok: true, version: BRIDGE_VERSION, parentPid: PARENT_PID || null });
      return;
    }

    if (req.method === 'POST' && path === '/api/speed') {
      let body = {};
      try { body = JSON.parse(await readBody(req) || '{}'); } catch {}
      const rate = clampRate(firstDefined(url.searchParams.get('rate'), body.rate));
      if (rate === null) { sendJson(res, 400, { ok: false, error: 'invalid rate' }); return; }
      desiredRate = rate;
      await tick(true);
      sendJson(res, 200, statusPayload());
      return;
    }

    if (req.method === 'POST' && path === '/api/adjust') {
      let body = {};
      try { body = JSON.parse(await readBody(req) || '{}'); } catch {}
      const delta = Number(firstDefined(url.searchParams.get('delta'), body.delta, 0));
      const rate = clampRate(desiredRate + delta);
      if (rate === null) { sendJson(res, 400, { ok: false, error: 'invalid delta' }); return; }
      desiredRate = rate;
      await tick(true);
      sendJson(res, 200, statusPayload());
      return;
    }

    if (req.method === 'POST' && (path === '/api/loop' || path === '/api/mute')) {
      const key = path === '/api/loop' ? 'loop' : 'mute';
      let body = {};
      try { body = JSON.parse(await readBody(req) || '{}'); } catch {}
      const parsed = parseBoolFlag(firstDefined(url.searchParams.get(key), body[key]));
      if (parsed === null) { sendJson(res, 400, { ok: false, error: `invalid ${key}` }); return; }
      if (key === 'loop') desiredLoop = parsed;
      else desiredMute = parsed;
      await tick(true);
      sendJson(res, 200, statusPayload());
      return;
    }

    if (req.method === 'POST' && path === '/api/sync_interval') {
      let body = {};
      try { body = JSON.parse(await readBody(req) || '{}'); } catch {}
      const nextMinutes = clampSyncInterval(firstDefined(
        url.searchParams.get('minutes'),
        body.minutes,
        body.syncIntervalMinutes,
      ));
      if (nextMinutes === null) { sendJson(res, 400, { ok: false, error: 'invalid minutes' }); return; }
      syncIntervalMinutes = nextMinutes;
      log(`[http] syncIntervalMinutes=${syncIntervalMinutes}`);
      await tick(true);
      sendJson(res, 200, statusPayload());
      return;
    }

    if (req.method === 'POST' && path === '/api/reload') {
      let body = {};
      try { body = JSON.parse(await readBody(req) || '{}'); } catch {}
      const targetId = firstDefined(url.searchParams.get('id'), body.id);
      let targets = 0;
      let reloaded = 0;
      for (const conn of miniapps) {
        if (!isTarget(conn)) continue;
        if (targetId && conn.id !== String(targetId)) continue;
        targets += 1;
        conn.reloadToken += 1;
        conn.lastFullScan = 0;
        log(`[miniapp:${conn.id}] slot=${conn.slot} reload requested (token=${conn.reloadToken})`);
      }
      if (targets > 0) {
        await tick(true);
        for (const conn of miniapps) {
          if (!isTarget(conn)) continue;
          if (targetId && conn.id !== String(targetId)) continue;
          if (conn.videoCount > 0) reloaded += 1;
        }
      }
      sendJson(res, 200, { ...statusPayload(), targets, reloaded });
      return;
    }

    sendJson(res, 404, { ok: false, error: 'not found' });
  } catch (e) {
    log('[http] request error', e && e.message ? e.message : String(e));
    if (!res.headersSent) {
      try { sendJson(res, 400, { ok: false, error: 'bad request' }); } catch {}
    } else {
      try { res.end(); } catch {}
    }
  }
});

if (require.main === module) {
  startServers();
  httpServer.on('error', (e) => {
    log(`[http] server error: ${e.message}`);
    process.exit(1);
  });

  httpServer.listen(HTTP_PORT, '127.0.0.1', () => {
    log(`[http] http://127.0.0.1:${HTTP_PORT}`);
  });

  setInterval(() => { tick(false).catch((e) => log('[tick] error', e.message)); }, 1200).unref();

  if (PARENT_PID) {
    setInterval(() => {
      try {
        process.kill(PARENT_PID, 0);
      } catch (e) {
        if (e && e.code === 'ESRCH') {
          log('[bridge] parent exited, stopping');
          process.exit(0);
        }
      }
    }, 1000).unref();
  }

  process.on('SIGINT', () => process.exit(0));
  process.on('SIGTERM', () => process.exit(0));
}

module.exports = {
  BRIDGE_VERSION,
  DEFAULT_POPCORN_LIMIT,
  RESET_CONFIRM_TICKS,
  DEFAULT_SYNC_INTERVAL_MINUTES,
  POPCORN_COMPARE_INTERVAL_MS,
  POPCORN_COMPARE_DIFF_THRESHOLD,
  KEEPALIVE_INTERVAL_MS,
  DIRECT_REPORT_RECENT_GRACE_MS,
  BG_ZERO_LOG_INTERVAL_MS,
  STUCK_BG_RELOAD_AFTER_MS,
  STUCK_BG_RELOAD_COOLDOWN_MS,
  SYNC_PULSE_PLAY_MS,
  SYNC_PULSE_PLAY_MAX_MS,
  SYNC_PULSE_WAIT_MS,
  SYNC_PLAY_FLUSH_MS,
  SYNC_PLAY_TIMEOUT_MS,
  cstDateString,
  clampPopcornLimit,
  clampSyncInterval,
  MiniappConnection,
  agentExpression,
  readPopcornOnlyExpression,
  openPopcornDialogExpression,
  closePopcornDialogExpression,
  cycleEpisodesExpression,
  cycleEpisodesTwoThenOne,
  serviceContextProbeExpression,
  installNetMonitorExpression,
  drainNetEventsExpression,
  keepAliveExpression,
  readDramaInfoExpression,
  directReportPopcornExpression,
  probePopcornDialog,
  assignTargetSlot,
  updatePopcornState,
  runTick,
  miniapps,
  windowSnapshots,
  statusPayload,
};
