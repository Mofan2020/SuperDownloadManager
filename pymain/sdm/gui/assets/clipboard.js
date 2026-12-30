/* 剪贴板确认窗口的逻辑。数据全部来自后端 API（经 ClipboardWindowBridge）。 */
"use strict";

const ClipboardState = {
  strings: {},
  candidate: null,
  useCustomDir: false,
  busy: false,
};

const capi = () => window.pywebview?.api;
const $ = (id) => document.getElementById(id);

function ct(key, fallback) {
  const value = ClipboardState.strings[key];
  if (value !== undefined && value !== null) return value;
  return fallback !== undefined ? fallback : key;
}

function applyClipboardStrings() {
  $("title").textContent = ct("clipboardSheetTitle", "从剪贴板下载？");
  $("subtitle").textContent = ct("clipboardSheetSubtitle", "");
  $("lblCategory").textContent = ct("clipboardCategory", "保存到分类");
  $("lblPath").textContent = ct("clipboardSavePath", "保存路径");
  $("chooseBtn").textContent = ct("clipboardChoose", "选择…");
  $("lblThreads").textContent = ct("clipboardMaxThreads", "本下载的线程数");
  $("threadsHint").textContent = ct("clipboardMaxThreadsHint", "1 – 128");
  $("lblDisable").textContent = ct("clipboardDisableToggle", "停止监听剪贴板");
  $("skipBtn").textContent = ct("clipboardSkip", "跳过");
  $("downloadBtn").textContent = ct("clipboardDownload", "下载");
  const labels = {
    video: "categoryVideo", music: "categoryMusic", pictures: "categoryPictures",
    archives: "categoryArchives", documents: "categoryDocuments",
    software: "categorySoftware", other: "categoryOther",
  };
  for (const [value, key] of Object.entries(labels)) {
    const option = $("category").querySelector(`option[value="${value}"]`);
    if (option) option.textContent = ct(key, option.textContent);
  }
}

async function syncDefaultDir() {
  if (ClipboardState.useCustomDir) return;
  const res = await capi()?.get_default_dir($("category").value);
  if (res && res.path) $("savePath").value = res.path;
}

function renderCandidate(candidate) {
  ClipboardState.candidate = candidate;
  ClipboardState.useCustomDir = false;
  if (!candidate) return;
  $("urlBox").textContent = candidate.url || "";
  if (candidate.category) $("category").value = candidate.category;
  $("threads").value = String(candidate.default_threads || 32);
  $("disableToggle").checked = false;
  syncDefaultDir();
}

async function refreshClipboard() {
  const candidate = await capi()?.get_candidate();
  renderCandidate(candidate);
}

async function submitClipboard(skip) {
  const candidate = ClipboardState.candidate;
  if (!candidate || ClipboardState.busy) return;
  ClipboardState.busy = true;
  $("downloadBtn").disabled = true;
  $("skipBtn").disabled = true;
  try {
    const disable = $("disableToggle").checked;
    if (skip) {
      await capi()?.skip(disable);
    } else {
      let dir = $("savePath").value.trim();
      if (!dir) {
        const res = await capi()?.get_default_dir($("category").value);
        dir = res?.path || "";
      }
      const threads = parseInt($("threads").value, 10) || null;
      await capi()?.submit(candidate.url, $("category").value, dir, threads, disable);
    }
  } finally {
    ClipboardState.busy = false;
    $("downloadBtn").disabled = false;
    $("skipBtn").disabled = false;
  }
}

function wireClipboard() {
  $("category").addEventListener("change", syncDefaultDir);
  $("savePath").addEventListener("input", () => { ClipboardState.useCustomDir = true; });
  $("chooseBtn").addEventListener("click", async () => {
    const res = await capi()?.choose_directory();
    if (res && res.path) {
      $("savePath").value = res.path;
      ClipboardState.useCustomDir = true;
    }
  });
  $("skipBtn").addEventListener("click", () => submitClipboard(true));
  $("downloadBtn").addEventListener("click", () => submitClipboard(false));
}

window.sdmClipboardShow = function sdmClipboardShow(candidate) {
  if (candidate) renderCandidate(candidate);
  else refreshClipboard();
};

async function bootClipboard() {
  try {
    const info = await capi()?.get_translations();
    if (info && info.translations) ClipboardState.strings = info.translations;
  } catch (err) { /* 文案拿不到就用默认中文 */ }
  applyClipboardStrings();
  wireClipboard();
  await refreshClipboard();
}

window.addEventListener("pywebviewready", () => { bootClipboard(); });
if (!window.pywebview) {
  // 在普通浏览器里打开做样式预览时也能渲染一个占位。
  window.addEventListener("DOMContentLoaded", () => { applyClipboardStrings(); });
}
