// 油猴脚本的行为测试（在 Node vm 里跑真脚本）。
//
// 覆盖：
// - 点击视频/音频（含视频里的覆盖链接）不拦截、不触发下载
// - 点击文件链接正常拦截并派单
// - 分段响应（206）与视频流片段不弹附件提示，真正的附件响应照常提示
//
// 跑法：node tests/test_userscript_js.mjs

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import assert from "node:assert/strict";
import vm from "node:vm";

const here = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(
  join(here, "..", "..", "Extensions", "userscript", "sdm-capture.user.js"),
  "utf-8"
);

function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(),
    children: [],
    style: {},
    dataset: {},
    attributes: {},
    listeners: {},
    _text: "",
    innerHTMLValue: "",
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      this.children = this.children.filter((c) => c !== child);
      return child;
    },
    remove() {},
    addEventListener(name, fn) {
      (this.listeners[name] = this.listeners[name] || []).push(fn);
    },
    getAttribute(k) {
      return k in this.attributes ? this.attributes[k] : null;
    },
    hasAttribute(k) {
      return k in this.attributes;
    },
    setAttribute(k, v) {
      this.attributes[k] = String(v);
    },
    closest() {
      return null;
    },
    contains() {
      return false;
    },
    get innerHTML() {
      return this.innerHTMLValue;
    },
    set innerHTML(v) {
      this.innerHTMLValue = v;
    },
    get textContent() {
      return this._text;
    },
    set textContent(v) {
      this._text = v;
      this.children = [];
    },
    get firstChild() {
      return this.children.length ? this.children[0] : null;
    },
  };
  return node;
}

// -- 构造运行环境 ---------------------------------------------------

const buttonNode = makeNode("div");
const toastsNode = makeNode("div");
const docListeners = {};
const requests = [];
let store = { token: "tok-123" };

const document = {
  readyState: "loading",
  documentElement: makeNode("html"),
  createElement(tag) {
    const node = makeNode(tag);
    if (tag === "div") {
      node.attachShadow = () => ({
        getElementById(id) {
          if (id === "sdm-btn") return buttonNode;
          if (id === "sdm-toasts") return toastsNode;
          return null;
        },
        querySelector() {
          return null;
        },
        set innerHTML(v) {
          this._html = v;
        },
        get innerHTML() {
          return this._html || "";
        },
      });
    }
    return node;
  },
  addEventListener(type, fn) {
    (docListeners[type] = docListeners[type] || []).push(fn);
  },
  getElementById() {
    return null;
  },
};

const fetchCalls = [];
function headerMap(obj) {
  return {
    get(name) {
      return obj[String(name).toLowerCase()] || null;
    },
  };
}
function fakeResponse({ status = 200, url, headers = {} }) {
  return { status, url, headers: headerMap(headers) };
}
function fakeFetch(input, init) {
  fetchCalls.push([input, init]);
  if (String(input).includes("report.pdf")) {
    return Promise.resolve(
      fakeResponse({
        status: 200,
        url: String(input),
        headers: {
          "content-type": "application/pdf",
          "content-length": "524288",
          "content-disposition": "attachment; filename=report.pdf",
        },
      })
    );
  }
  return Promise.resolve(
    fakeResponse({
      status: 206,
      url: String(input),
      headers: { "content-type": "video/mp4", "content-length": "1048576" },
    })
  );
}

const win = {
  addEventListener() {},
  innerWidth: 1280,
  innerHeight: 800,
  fetch: fakeFetch,
};
const context = {
  console,
  setTimeout,
  clearTimeout,
  URL,
  window: win,
  unsafeWindow: win,
  document,
  location: { href: "https://site.example/watch" },
  navigator: { language: "zh-CN", userAgent: "TestUA" },
  GM_getValue(key, fallback) {
    return key in store ? store[key] : fallback;
  },
  GM_setValue(key, value) {
    store[key] = value;
  },
  GM_xmlhttpRequest(opts) {
    requests.push(opts);
    if (typeof opts.onload === "function") {
      opts.onload({
        status: 200,
        responseText: JSON.stringify({ ok: true, result: { task_id: "task-1" } }),
      });
    }
  },
};
vm.createContext(context);
vm.runInContext(source, context);

// 触发 DOMContentLoaded → boot() 注册点击监听
for (const fn of docListeners.DOMContentLoaded || []) fn();
assert.ok((docListeners.click || []).length >= 1, "脚本没有注册 click 监听");
const onClick = docListeners.click[0];

function makeEvent(target) {
  const flags = { prevented: false, stopped: false };
  return {
    flags,
    event: {
      button: 0,
      ctrlKey: false,
      metaKey: false,
      shiftKey: false,
      altKey: false,
      target,
      preventDefault() {
        flags.prevented = true;
      },
      stopImmediatePropagation() {
        flags.stopped = true;
      },
    },
  };
}

function makeLink(href, hasDownload = false) {
  const link = makeNode("a");
  link.href = href;
  if (hasDownload) link.attributes.download = "";
  link.closest = (sel) => {
    if (sel === "a[href]") return link;
    return null;
  };
  return link;
}

function makeVideo() {
  const video = makeNode("video");
  video.currentSrc = "https://cdn.example/movie.mp4";
  video.closest = (sel) => {
    if (sel === "video,audio") return video;
    return null;
  };
  return video;
}

const cases = [];
function test(name, fn) {
  cases.push([name, fn]);
}

test("点击视频不会拦截，也不会派单下载", async () => {
  const video = makeVideo();
  const { event, flags } = makeEvent(video);
  requests.length = 0;
  await onClick(event);
  assert.equal(flags.prevented, false, "点视频不该 preventDefault");
  assert.equal(flags.stopped, false, "点视频不该 stopImmediatePropagation");
  assert.equal(requests.length, 0, "点视频不该请求 SDM");
});

test("视频里的覆盖链接同样不拦截", async () => {
  const video = makeVideo();
  const overlay = makeNode("div");
  const link = makeLink("https://example.com/a.zip");
  overlay.closest = (sel) => {
    if (sel === "video,audio") return video;
    if (sel === "a[href]") return link;
    return null;
  };
  const { event, flags } = makeEvent(overlay);
  requests.length = 0;
  await onClick(event);
  assert.equal(flags.prevented, false);
  assert.equal(requests.length, 0);
});

test("点击 zip 链接正常拦截并派单", async () => {
  const link = makeLink("https://example.com/a.zip");
  const { event, flags } = makeEvent(link);
  requests.length = 0;
  await onClick(event);
  assert.equal(flags.prevented, true, "下载链接应该被接管");
  assert.equal(flags.stopped, true);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, "http://127.0.0.1:7955/add");
  assert.equal(requests[0].headers["X-SDM-Token"], "tok-123");
  const body = JSON.parse(requests[0].data);
  assert.equal(body.url, "https://example.com/a.zip");
});

test("分段视频响应（206）不弹附件提示", async () => {
  toastsNode.children.length = 0;
  await win.fetch("https://cdn.example/seg-1.mp4");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(toastsNode.children.length, 0, "206 视频分段不该弹附件提示");
});

test("真正的附件响应仍会弹提示", async () => {
  toastsNode.children.length = 0;
  await win.fetch("https://example.com/report.pdf");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(toastsNode.children.length >= 1, "附件响应应该弹提示");
});

// -- 跑 -----------------------------------------------------------

let passed = 0;
for (const [name, fn] of cases) {
  try {
    await fn();
    passed++;
    console.log(`  ✓ ${name}`);
  } catch (err) {
    console.error(`  ✗ ${name}`);
    console.error(err && err.stack ? err.stack : err);
    process.exitCode = 1;
  }
}
console.log(`${passed} 个用例通过`);
// 脚本里的 toast 定时器会让 Node 多等十几秒，测完直接退出。
process.exit(passed === cases.length ? 0 : 1);
