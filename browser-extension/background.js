"use strict";

const runtimeApi = typeof browser !== "undefined" ? browser : chrome;

function normalizeLoopbackBase(rawPort) {
  const portNum = Number(rawPort) || 23120;
  const safePort = Math.max(1024, Math.min(65535, Math.trunc(portNum)));
  return "http://127.0.0.1:" + safePort;
}

async function loadSettings() {
  return new Promise((resolve) => {
    runtimeApi.storage.local.get(
      {
        bridgePort: 23120,
        httpToken: "",
        defaultCollection: "",
        promptTemplate: "synthesis_matrix",
      },
      (items) => resolve(items || {})
    );
  });
}

async function callLocalBridge(path, method, payload) {
  const cfg = await loadSettings();
  const base = normalizeLoopbackBase(cfg.bridgePort);
  const headers = {
    Accept: "application/json",
  };
  if (cfg.httpToken && String(cfg.httpToken).trim()) {
    headers.Authorization = "Bearer " + String(cfg.httpToken).trim();
  }
  const init = {
    method: method || "GET",
    headers,
  };
  if (method === "POST") {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(payload || {});
  }
  const resp = await fetch(base + path, init);
  const text = await resp.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (_err) {
      data = { error: text.slice(0, 240) };
    }
  }
  if (!resp.ok) {
    const msg = (data && data.error) || ("HTTP " + resp.status);
    throw new Error(msg);
  }
  return data;
}

runtimeApi.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  (async () => {
    try {
      const cfg = await loadSettings();
      if (msg.type === "BRIDGE_STATUS") {
        const res = await callLocalBridge("/api/status", "GET");
        sendResponse({ ok: true, data: res });
        return;
      }
      if (msg.type === "QUEUE_INBOX") {
        const res = await callLocalBridge("/api/inbox", "POST", {
          title: msg.title || "NotebookLM Synthesis Verification",
          content: msg.content || "",
          kind: msg.kind || "verify_synthesis",
          notebook_url: msg.notebookUrl || "",
          collection: msg.collection || cfg.defaultCollection || undefined,
        });
        sendResponse({ ok: true, data: res });
        return;
      }
      if (msg.type === "SAVE_SYNTHESIS") {
        const res = await callLocalBridge("/api/save-synthesis", "POST", {
          title: msg.title || "NotebookLM Synthesis",
          content: msg.content || "",
          notebook_url: msg.notebookUrl || "",
          collection: msg.collection || cfg.defaultCollection || undefined,
          auto_link_cited: true,
        });
        sendResponse({ ok: true, data: res });
        return;
      }
      if (msg.type === "BUILD_PROMPT") {
        const res = await callLocalBridge("/api/prompt", "POST", {
          template_id: msg.templateId || cfg.promptTemplate || "synthesis_matrix",
          collection: msg.collection || cfg.defaultCollection || undefined,
          custom_topic: msg.customTopic || undefined,
        });
        sendResponse({ ok: true, data: res });
        return;
      }
      if (msg.type === "CHECK_DELTA") {
        const res = await callLocalBridge("/api/delta", "POST", {
          notebook_url: msg.notebookUrl || "",
          collection: msg.collection || cfg.defaultCollection || undefined,
          compile_if_changes: Boolean(msg.compileIfChanges),
          mark_synced: false,
          return_markdown: false,
        });
        sendResponse({ ok: true, data: res });
        return;
      }
      sendResponse({ ok: false, error: "Unknown message type" });
    } catch (err) {
      sendResponse({ ok: false, error: String((err && err.message) || err) });
    }
  })();
  return true;
});
