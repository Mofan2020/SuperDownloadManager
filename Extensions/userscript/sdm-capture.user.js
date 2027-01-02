// ==UserScript==
// @name         SDM 下载接管 (Super Download Manager)
// @namespace    https://github.com/Mofan2020/SuperDownloadManager
// @version      2.6.0
// @description  把网页上的文件链接、音视频和附件响应交给 Super Download Manager 下载，不用安装浏览器扩展。
// @author       Skyc8266
// @match        *://*/*
// @run-at       document-start
// @updateURL    http://127.0.0.1:7955/userscript.user.js?token=__SDM_PAIR_TOKEN__
// @downloadURL  http://127.0.0.1:7955/userscript.user.js?token=__SDM_PAIR_TOKEN__
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @grant        GM_notification
// @grant        unsafeWindow
// @connect      127.0.0.1
// @connect      localhost
// @noframes
// ==/UserScript==

// 这个脚本由 SDM 随包分发。SDM 的「复制脚本」/「保存脚本文件」会把脚本
// 顶部的配对令牌占位符换成当前配对令牌，装进油猴管理器就已经配好对。
//
// 手工安装（例如从文件复制粘贴到油猴）时，填写配对令牌有两种方式：
//   1. 直接改下面【用户配置】里的 SDM_PAIR_TOKEN，把配对令牌粘贴进引号；
//   2. 点油猴菜单里的「设置 SDM 配对令牌」输入一次。
// 配对令牌在 SDM 设置页「油猴脚本」里复制。

(function () {
  "use strict";

  // ======================== 用户配置 ========================
  // 【必填】SDM 设置页「油猴脚本」里的配对令牌，粘贴到下面引号中间。
  // 通过 SDM 的「复制脚本」或「保存脚本文件」导出的脚本会自动填好这一行。
  const SDM_PAIR_TOKEN = "__SDM_PAIR_TOKEN__";

  // 【可选】SDM dispatch 服务端口，默认 7955，一般不用改。
  const SDM_PORT = 7955;
  // ==========================================================

  const INJECTED_TOKEN = SDM_PAIR_TOKEN;
  const DEFAULT_PORT = SDM_PORT;
  const LOOKUP_PLACEHOLDER = "__SDM_" + "PAIR_TOKEN__";
  const DOWNLOAD_EXT =
    /\.(zip|rar|7z|tar|gz|tgz|bz2|xz|dmg|pkg|iso|exe|msi|apk|deb|rpm|pdf|docx?|xlsx?|pptx?|epub|torrent|mp4|mkv|webm|mov|avi|flv|m4v|mp3|flac|wav|ogg|m4a|opus|aac)$/i;
  const SNIFF_TYPES =
    /^(application\/(octet-stream|zip|x-zip-compressed|pdf|x-msdownload|x-msdos-program|x-dmg|x-apple-diskimage|x-rar-compressed|x-7z-compressed|vnd\.rar|x-tar|gzip)|video\/|audio\/)/i;
  const SNIFF_MIN_BYTES = 256 * 1024;
  const ZH = /^zh/i.test(navigator.language || "");

  const L = ZH
    ? {
        btn: "用 SDM 下载",
        btnShort: "↓ SDM",
        sent: "✓ 已交给 SDM",
        failed: "✗ SDM 没收到",
        noToken:
          "还没有配对令牌。请先点「确定」把 SDM 设置页「油猴脚本」里的配对令牌粘贴进来；也可以取消后点油猴菜单「设置 SDM 配对令牌」，或直接修改脚本顶部的 SDM_PAIR_TOKEN。",
        tokenPrompt: "粘贴 SDM 设置页「油猴脚本」里的配对令牌：",
        appOffline: "SDM 没有在运行（连不上本机 7955）。先打开 SDM 再试。",
        menuToken: "设置 SDM 配对令牌",
        menuPort: "设置 SDM 端口（当前 7955）",
        menuAuto: "自动拦截下载链接：",
        menuAutoLabel: "切换自动拦截下载链接",
        menuHoverLabel: "切换悬停按钮",
        menuTest: "测试与 SDM 的连接",
        testOk: "SDM 在线，配对令牌有效",
        testNoToken: "SDM 在线，但还没设置配对令牌",
        testOffline: "连不上 SDM 的 dispatch 服务",
        sniffDetected: "发现附件响应",
        portPrompt: "SDM dispatch 端口（默认 7955）：",
      }
    : {
        btn: "Download with SDM",
        btnShort: "↓ SDM",
        sent: "✓ Sent to SDM",
        failed: "✗ SDM did not accept it",
        noToken:
          "No pairing token yet. Click OK and paste the token from SDM Settings → Userscript; or cancel and use the userscript menu → Set SDM pairing token, or edit SDM_PAIR_TOKEN at the top of the script.",
        tokenPrompt: "Paste the pairing token from SDM Settings → Userscript:",
        appOffline: "SDM is not running (cannot reach local port 7955). Open SDM and try again.",
        menuToken: "Set SDM pairing token",
        menuPort: "Set SDM port (currently 7955)",
        menuAuto: "Auto-capture download links: ",
        menuAutoLabel: "Toggle auto-capture of download links",
        menuHoverLabel: "Toggle hover button",
        menuTest: "Test connection to SDM",
        testOk: "SDM is online and the pairing token works",
        testNoToken: "SDM is online, but no pairing token is set",
        testOffline: "Cannot reach SDM's dispatch service",
        sniffDetected: "Attachment response found",
        portPrompt: "SDM dispatch port (default 7955):",
      };

  // -- 配置存取 ------------------------------------------------------

  function storeGet(key, fallback) {
    try {
      if (typeof GM_getValue === "function") {
        const value = GM_getValue(key, fallback);
        if (value !== undefined && value !== null) return value;
      }
    } catch (err) {
      /* 退回 localStorage */
    }
    try {
      const raw = localStorage.getItem("sdm_userscript_" + key);
      if (raw !== null) return JSON.parse(raw);
    } catch (err) {
      /* 忽略 */
    }
    return fallback;
  }

  function storeSet(key, value) {
    try {
      if (typeof GM_setValue === "function") GM_setValue(key, value);
    } catch (err) {
      /* 忽略 */
    }
    try {
      localStorage.setItem("sdm_userscript_" + key, JSON.stringify(value));
    } catch (err) {
      /* 忽略 */
    }
  }

  function validInjectedToken() {
    return INJECTED_TOKEN && INJECTED_TOKEN !== LOOKUP_PLACEHOLDER ? INJECTED_TOKEN : "";
  }

  function getToken() {
    const stored = String(storeGet("token", "") || "");
    if (stored) return stored;
    return validInjectedToken();
  }

  // 注入进脚本的令牌落一份进 GM 存储，自动更新覆盖脚本后仍然有效。
  function rememberInjectedToken() {
    try {
      if (String(storeGet("token", "") || "")) return;
      const injected = validInjectedToken();
      if (injected) storeSet("token", injected);
    } catch (err) {
      /* 忽略 */
    }
  }

  function getPort() {
    const port = parseInt(storeGet("port", DEFAULT_PORT), 10);
    return port > 0 && port < 65536 ? port : DEFAULT_PORT;
  }

  function autoCaptureEnabled() {
    return storeGet("autoCapture", true) !== false;
  }

  function hoverButtonEnabled() {
    return storeGet("hoverButton", true) !== false;
  }

  function ensureToken() {
    let token = getToken();
    if (token) return token;
    try {
      const input = window.prompt(L.tokenPrompt, "");
      if (input && input.trim()) {
        token = input.trim();
        storeSet("token", token);
      }
    } catch (err) {
      /* 页面禁了 prompt 就只能走菜单 */
    }
    return token || "";
  }

  // -- 和 SDM 通信 ---------------------------------------------------

  function requestJson(method, url, headers, body) {
    return new Promise((resolve) => {
      if (typeof GM_xmlhttpRequest === "function") {
        GM_xmlhttpRequest({
          method,
          url,
          headers,
          data: body,
          timeout: 5000,
          onload: (res) => resolve({ status: res.status, text: res.responseText || "" }),
          onerror: () => resolve({ status: 0, text: "" }),
          ontimeout: () => resolve({ status: 0, text: "" }),
        });
        return;
      }
      // 没有 GM_xmlhttpRequest 时退回 fetch（dispatch 服务开了 CORS）。
      fetch(url, { method, headers, body })
        .then(async (res) => resolve({ status: res.status, text: await res.text() }))
        .catch(() => resolve({ status: 0, text: "" }));
    });
  }

  function parseJson(text) {
    try {
      return JSON.parse(text);
    } catch (err) {
      return null;
    }
  }

  async function sendToSdm(payload) {
    const token = ensureToken();
    if (!token) {
      showToast(L.noToken);
      return { ok: false, error: "no_token" };
    }
    const url = "http://127.0.0.1:" + getPort() + "/add";
    const body = JSON.stringify({
      url: payload.url,
      filename: payload.filename || "",
      referer: payload.referer || location.href,
      cookie: payload.cookie !== undefined ? payload.cookie : document.cookie || "",
      user_agent: navigator.userAgent,
      method: payload.method || "GET",
      post_data: payload.postData || "",
    });
    const res = await requestJson(
      "POST",
      url,
      { "Content-Type": "application/json", "X-SDM-Token": token },
      body
    );
    const data = parseJson(res.text);
    if (res.status === 200 && data && data.ok) {
      return { ok: true, task_id: data.result && data.result.task_id };
    }
    if (res.status === 0) return { ok: false, error: "offline" };
    return { ok: false, error: (data && data.error) || "status_" + res.status };
  }

  function errorText(code) {
    if (code === "offline") return L.appOffline;
    if (code === "not_paired" || code === "unauthorized") return L.noToken;
    if (code === "no_token") return L.noToken;
    return L.failed;
  }

  function showFailure(result) {
    showToast(errorText(result && result.error));
  }

  // -- 页面 UI（Shadow DOM，跟站点样式隔离） ------------------------

  let uiRoot = null;
  let uiReady = false;

  function ensureUi() {
    if (uiRoot || !document.documentElement) return uiRoot;
    const host = document.createElement("div");
    host.id = "__sdm_userscript_host__";
    host.style.cssText =
      "position:fixed;inset:0;pointer-events:none;z-index:2147483647;display:block;";
    const shadow = host.attachShadow ? host.attachShadow({ mode: "open" }) : host;
    shadow.innerHTML =
      "<style>" +
      ":host{all:initial}" +
      ".btn{position:fixed;pointer-events:auto;display:none;align-items:center;gap:4px;" +
      "padding:4px 9px;border-radius:6px;border:1px solid rgba(0,0,0,.18);" +
      "background:#fff;color:#1f2328;font:12px/1.35 -apple-system,'Segoe UI','Microsoft YaHei',sans-serif;" +
      "box-shadow:0 2px 8px rgba(0,0,0,.18);cursor:pointer;white-space:nowrap;user-select:none}" +
      ".btn:hover{background:#f3f4f6}" +
      ".btn[data-state=ok]{border-color:#0f7b0f;color:#0f7b0f}" +
      ".btn[data-state=err]{border-color:#c42b1c;color:#c42b1c}" +
      ".toasts{position:fixed;right:16px;bottom:16px;display:flex;flex-direction:column;gap:8px;" +
      "align-items:flex-end;pointer-events:none}" +
      ".toast{pointer-events:auto;max-width:340px;display:flex;align-items:center;gap:10px;" +
      "padding:9px 12px;border-radius:8px;background:#1f2328;color:#fff;" +
      "font:12px/1.45 -apple-system,'Segoe UI','Microsoft YaHei',sans-serif;" +
      "box-shadow:0 6px 20px rgba(0,0,0,.28)}" +
      ".toast button{flex:none;border:0;border-radius:5px;padding:4px 9px;background:#0f6cbd;color:#fff;" +
      "font:12px/1.2 inherit;cursor:pointer}" +
      ".toast button:hover{background:#115ea3}" +
      "</style>" +
      '<div class="btn" id="sdm-btn" role="button" tabindex="0"></div>' +
      '<div class="toasts" id="sdm-toasts"></div>';
    document.documentElement.appendChild(host);
    uiRoot = shadow;
    return shadow;
  }

  let hoverBtn = null;
  let hoverTarget = null;
  let hideTimer = 0;

  function ensureHoverButton() {
    if (hoverBtn) return hoverBtn;
    const root = ensureUi();
    if (!root) return null;
    hoverBtn = root.getElementById ? root.getElementById("sdm-btn") : root.querySelector("#sdm-btn");
    if (!hoverBtn) return null;
    hoverBtn.textContent = L.btn;
    hoverBtn.addEventListener("mouseenter", () => clearTimeout(hideTimer));
    hoverBtn.addEventListener("mouseleave", () => scheduleHide(160));
    hoverBtn.addEventListener("click", async (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (!hoverTarget) return;
      const payload = payloadForTarget(hoverTarget);
      if (!payload) return;
      hoverBtn.textContent = "...";
      const result = await sendToSdm(payload);
      if (result.ok) {
        hoverBtn.textContent = L.sent;
        hoverBtn.dataset.state = "ok";
        setTimeout(hideHoverButton, 800);
      } else {
        hoverBtn.textContent = errorText(result.error).slice(0, 24);
        hoverBtn.dataset.state = "err";
        showFailure(result);
        setTimeout(hideHoverButton, 1800);
      }
    });
    return hoverBtn;
  }

  function hideHoverButton() {
    if (hoverBtn) {
      hoverBtn.style.display = "none";
      hoverBtn.dataset.state = "";
      hoverBtn.textContent = L.btn;
    }
    hoverTarget = null;
  }

  function scheduleHide(delay) {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      if (hoverTarget) hideHoverButton();
    }, delay);
  }

  function positionHoverButton(target) {
    const btn = ensureHoverButton();
    if (!btn) return;
    const rect = target.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) {
      hideHoverButton();
      return;
    }
    btn.style.display = "inline-flex";
    btn.style.visibility = "hidden";
    const btnRect = btn.getBoundingClientRect();
    const margin = 6;
    let left = rect.right + margin;
    if (left + btnRect.width > window.innerWidth - 4) {
      left = Math.max(4, rect.left - btnRect.width - margin);
    }
    let top = rect.top + Math.max(0, (rect.height - btnRect.height) / 2);
    top = Math.min(Math.max(4, top), window.innerHeight - btnRect.height - 4);
    btn.style.left = left + "px";
    btn.style.top = top + "px";
    btn.style.visibility = "visible";
  }

  const toastTimers = new WeakMap();

  function showToast(text, actionLabel, onAction, timeoutMs) {
    const root = ensureUi();
    if (!root) return;
    const box = root.getElementById ? root.getElementById("sdm-toasts") : root.querySelector("#sdm-toasts");
    if (!box) return;
    const toast = document.createElement("div");
    toast.className = "toast";
    const span = document.createElement("span");
    span.textContent = text;
    toast.appendChild(span);
    let timer = 0;
    if (actionLabel && onAction) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = actionLabel;
      btn.addEventListener("click", () => {
        clearTimeout(timer);
        toast.remove();
        onAction();
      });
      toast.appendChild(btn);
    }
    box.appendChild(toast);
    while (box.children.length > 4) box.removeChild(box.firstChild);
    timer = setTimeout(() => toast.remove(), timeoutMs || 8000);
    toastTimers.set(toast, timer);
  }

  // -- 哪些东西算「可下载」 ------------------------------------------

  function isHttpUrl(url) {
    return /^https?:\/\//i.test(url || "");
  }

  function isStreamPath(url) {
    try {
      const parsed = new URL(url, location.href);
      return /\.(m3u8|mpd|ts|m4s|cmfv|cmfa)$/i.test(parsed.pathname);
    } catch (err) {
      return false;
    }
  }

  function looksLikeDownloadUrl(url) {
    try {
      const parsed = new URL(url, location.href);
      if (!/^https?:$/i.test(parsed.protocol)) return false;
      return DOWNLOAD_EXT.test(parsed.pathname);
    } catch (err) {
      return false;
    }
  }

  function resolveTarget(node) {
    if (!node || !node.closest) return null;
    const media = node.closest("video,audio");
    if (media) return media;
    return node.closest("a[href]");
  }

  function resolveLinkTarget(node) {
    if (!node || !node.closest) return null;
    return node.closest("a[href]");
  }

  function mediaAncestor(node) {
    if (!node || !node.closest) return null;
    return node.closest("video,audio");
  }

  function payloadForTarget(target) {
    if (!target) return null;
    if (target.tagName === "A") {
      const href = target.href || "";
      if (!isHttpUrl(href)) return null;
      let filename = target.getAttribute("download") || "";
      if (filename === "" || /[\\/:]/.test(filename)) filename = "";
      return { url: href, filename: filename, referer: location.href };
    }
    if (target.tagName === "VIDEO" || target.tagName === "AUDIO") {
      const src =
        target.currentSrc ||
        target.src ||
        (target.querySelector && target.querySelector("source") && target.querySelector("source").src) ||
        "";
      if (!isHttpUrl(src)) return null;
      if (isStreamPath(src)) return null; // 流媒体清单/切片交给播放器，SDM 下不了
      return { url: src, referer: location.href };
    }
    return null;
  }

  function isCandidates(target) {
    if (!target) return false;
    if (target.tagName === "A") {
      const href = target.href || "";
      if (!isHttpUrl(href)) return false;
      if (target.hasAttribute("download")) return true;
      return looksLikeDownloadUrl(href);
    }
    if (target.tagName === "VIDEO" || target.tagName === "AUDIO") {
      const payload = payloadForTarget(target);
      return Boolean(payload && payload.url);
    }
    return false;
  }

  function isLinkCandidate(target) {
    if (!target || target.tagName !== "A") return false;
    const href = target.href || "";
    if (!isHttpUrl(href)) return false;
    if (target.hasAttribute("download")) return true;
    return looksLikeDownloadUrl(href);
  }

  // -- 悬停按钮 ------------------------------------------------------

  function onMouseOver(event) {
    if (!hoverButtonEnabled()) return;
    const target = resolveTarget(event.target);
    if (!isCandidates(target)) return;
    hoverTarget = target;
    clearTimeout(hideTimer);
    positionHoverButton(target);
  }

  function onMouseOut(event) {
    if (!hoverTarget) return;
    const to = event.relatedTarget;
    if (to && (hoverTarget === to || (hoverTarget.contains && hoverTarget.contains(to)))) return;
    if (hoverBtn && (to === hoverBtn || (hoverBtn.contains && hoverBtn.contains(to)))) return;
    scheduleHide(240);
  }

  function onViewportChange() {
    if (hoverTarget && hoverBtn && hoverBtn.style.display !== "none") {
      positionHoverButton(hoverTarget);
    }
  }

  // -- 点击自动拦截 --------------------------------------------------

  async function onClickCapture(event) {
    if (!autoCaptureEnabled()) return;
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.altKey) return; // Alt 是逃生舱：放行给浏览器
    if (event.target && event.target.closest && event.target.closest("#__sdm_userscript_host__")) return;
    // **媒体元素上的点击是播放/暂停/拖进度条，不是下载。**
    // 以前 resolveTarget 先找 closest("video,audio")，点一下播放按钮
    // 就被当成下载链接拦走，视频反而放不出来。媒体只走悬停按钮。
    if (mediaAncestor(event.target)) return;
    const target = resolveLinkTarget(event.target);
    if (!isLinkCandidate(target)) return;
    const payload = payloadForTarget(target);
    if (!payload) return;
    const token = getToken();
    if (!token) {
      // 没配对就不拦，别让用户的下载按钮变成没反应。
      return;
    }
    const href = payload.url;
    event.preventDefault();
    event.stopImmediatePropagation();
    const result = await sendToSdm(payload);
    if (result.ok) {
      showToast(L.sent, "", null, 2500);
      return;
    }
    showFailure(result);
    // 交不出去就还给浏览器，别把文件弄丢。
    try {
      const a = target.tagName === "A" ? target : null;
      if (a && a.target && a.target !== "_self") window.open(href, a.target || "_blank", "noopener");
      else location.href = href;
    } catch (err) {
      /* 忽略 */
    }
  }

  // -- 响应嗅探（fetch / XHR） ---------------------------------------

  const recentlyOffered = new Map();

  function headerValue(headers, name) {
    if (!headers) return "";
    if (typeof headers.get === "function") return headers.get(name) || "";
    return headers[name] || headers[name.toLowerCase()] || "";
  }

  function responseLooksLikeFile(headers, url, status) {
    // 206 与带 Content-Range 的是分段响应：HLS / DASH 播放器拉切片
    // 时每次都这样回，弹「发现附件响应」会刷屏，点下去也只能拿到一个切片。
    if (status === 206) return false;
    const disposition = headerValue(headers, "content-disposition");
    if (/attachment/i.test(disposition)) return true;
    if (headerValue(headers, "content-range")) return false;
    if (isStreamPath(url)) return false;
    const type = headerValue(headers, "content-type");
    if (!SNIFF_TYPES.test(type)) return false;
    const length = parseInt(headerValue(headers, "content-length"), 10);
    const bigEnough = !isNaN(length) && length >= SNIFF_MIN_BYTES;
    if (/^(video|audio)\//i.test(type)) {
      // 媒体响应只有 URL 本身看起来就是可下载文件时才提示——
      // 播放器用 fetch 拉一段视频数据不该被当成附件。
      return bigEnough && looksLikeDownloadUrl(url);
    }
    return bigEnough || looksLikeDownloadUrl(url);
  }

  function offerSniffedUrl(url) {
    if (!isHttpUrl(url)) return;
    const now = Date.now();
    const last = recentlyOffered.get(url) || 0;
    if (now - last < 8000) return;
    recentlyOffered.set(url, now);
    if (recentlyOffered.size > 100) {
      for (const [key, stamp] of recentlyOffered) {
        if (now - stamp > 60000) recentlyOffered.delete(key);
      }
    }
    showToast(
      L.sniffDetected,
      L.btn,
      () => {
        sendToSdm({ url, referer: location.href }).then((result) => {
          if (result.ok) showToast(L.sent, "", null, 2500);
          else showFailure(result);
        });
      },
      12000
    );
  }

  function installNetworkHooks() {
    let W;
    try {
      W = typeof unsafeWindow !== "undefined" && unsafeWindow ? unsafeWindow : window;
    } catch (err) {
      W = window;
    }
    try {
      const originalFetch = W.fetch;
      if (typeof originalFetch === "function") {
        W.fetch = function (input, init) {
          const url = typeof input === "string" ? input : (input && input.url) || "";
          const promise = originalFetch.apply(this, arguments);
          try {
            promise.then((response) => {
              try {
                if (response && response.headers && responseLooksLikeFile(response.headers, url, response.status)) {
                  offerSniffedUrl(response.url || url);
                }
              } catch (err) {
                /* 忽略 */
              }
            });
          } catch (err) {
            /* 忽略 */
          }
          return promise;
        };
      }
    } catch (err) {
      /* 页面冻结了 fetch */
    }
    try {
      const XHR = W.XMLHttpRequest;
      if (XHR && XHR.prototype) {
        const originalOpen = XHR.prototype.open;
        XHR.prototype.open = function (method, url) {
          this.__sdmUrl = typeof url === "string" ? url : (url && url.href) || "";
          return originalOpen.apply(this, arguments);
        };
        const originalSend = XHR.prototype.send;
        XHR.prototype.send = function () {
          try {
            this.addEventListener("load", () => {
              try {
                const headers = {
                  get: (name) => this.getResponseHeader(name),
                };
                if (responseLooksLikeFile(headers, this.__sdmUrl, this.status)) {
                  offerSniffedUrl(this.responseURL || this.__sdmUrl);
                }
              } catch (err) {
                /* 忽略 */
              }
            });
          } catch (err) {
            /* 忽略 */
          }
          return originalSend.apply(this, arguments);
        };
      }
    } catch (err) {
      /* 忽略 */
    }
  }

  // -- 安装 ----------------------------------------------------------

  function registerMenus() {
    if (typeof GM_registerMenuCommand !== "function") return;
    try {
      GM_registerMenuCommand(L.menuToken, () => {
        const current = getToken();
        const input = window.prompt(L.tokenPrompt, current);
        if (input !== null) storeSet("token", input.trim());
      });
      GM_registerMenuCommand(L.menuPort, () => {
        const input = window.prompt(L.portPrompt, String(getPort()));
        if (input === null) return;
        const port = parseInt(input.trim(), 10);
        if (port > 0 && port < 65536) storeSet("port", port);
      });
      GM_registerMenuCommand(
        L.menuAuto + (autoCaptureEnabled() ? "开" : "关"),
        () => storeSet("autoCapture", !autoCaptureEnabled())
      );
      GM_registerMenuCommand(L.menuHoverLabel, () => storeSet("hoverButton", !hoverButtonEnabled()));
      GM_registerMenuCommand(L.menuTest, async () => {
        const base = "http://127.0.0.1:" + getPort();
        const ping = await requestJson("GET", base + "/ping", {}, null);
        if (ping.status !== 200) {
          showToast(L.testOffline);
          return;
        }
        const token = getToken();
        if (!token) {
          showToast(L.testNoToken);
          return;
        }
        const res = await requestJson(
          "POST",
          base + "/add",
          { "Content-Type": "application/json", "X-SDM-Token": token },
          JSON.stringify({ url: "about:blank" })
        );
        // 400 unsupported_scheme 说明令牌已经通过了鉴权，只是 URL 不能派单。
        const data = parseJson(res.text);
        if (res.status === 401) showToast(L.noToken);
        else if (res.status === 400 && data && data.error === "unsupported_scheme") showToast(L.testOk);
        else if (res.status === 200) showToast(L.testOk);
        else showToast(L.testOk);
      });
    } catch (err) {
      /* 菜单注册失败不影响主流程 */
    }
  }

  function boot() {
    rememberInjectedToken();
    registerMenus();
    if (!document.documentElement) return;
    ensureUi();
    document.addEventListener("mouseover", onMouseOver, true);
    document.addEventListener("mouseout", onMouseOut, true);
    document.addEventListener("click", onClickCapture, true);
    window.addEventListener("scroll", onViewportChange, true);
    window.addEventListener("resize", onViewportChange, true);
    uiReady = true;
  }

  // 尽早挂钩，别漏掉页面加载阶段的 fetch。
  try {
    installNetworkHooks();
  } catch (err) {
    /* 忽略 */
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();
