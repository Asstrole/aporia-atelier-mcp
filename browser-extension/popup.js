"use strict";

const runtimeApi = typeof browser !== "undefined" ? browser : chrome;

const portEl = document.getElementById("bridgePort");
const tokenEl = document.getElementById("httpToken");
const colEl = document.getElementById("defaultCollection");
const tplEl = document.getElementById("promptTemplate");
const statusEl = document.getElementById("statusBox");

function setStatus(text, ok) {
  statusEl.textContent = text;
  statusEl.classList.toggle("is-ok", Boolean(ok));
  statusEl.classList.toggle("is-warn", !ok);
}

function sendMsg(payload) {
  return new Promise((resolve) => {
    runtimeApi.runtime.sendMessage(payload, (resp) => {
      const err = runtimeApi.runtime && runtimeApi.runtime.lastError;
      if (err) {
        resolve({ ok: false, error: err.message });
        return;
      }
      resolve(resp || { ok: false, error: "No response" });
    });
  });
}

async function refreshStatus() {
  const res = await sendMsg({ type: "BRIDGE_STATUS" });
  if (!res.ok || !res.data) {
    setStatus("Offline: start `APORIA_HTTP_TOKEN=... aporia-atelier-mcp --http` (" + (res.error || "unreachable") + ")", false);
    return;
  }
  const d = res.data;
  if (d.zotero_running) {
    setStatus(
      "Connected (: " + d.port + ") · Zotero Online (" + d.total_items + " items) · Inbox: " + d.pending_inbox,
      true
    );
  } else {
    setStatus("MCP HTTP Bridge online (:" + d.port + "), but Zotero Desktop (:23119) is not reachable.", false);
  }
}

function saveConfig() {
  return new Promise((resolve) => {
    runtimeApi.storage.local.set(
      {
        bridgePort: Number(portEl.value) || 23120,
        httpToken: String(tokenEl.value || "").trim(),
        defaultCollection: String(colEl.value || "").trim(),
        promptTemplate: tplEl.value || "synthesis_matrix",
      },
      () => resolve()
    );
  });
}

runtimeApi.storage.local.get(
  {
    bridgePort: 23120,
    httpToken: "",
    defaultCollection: "",
    promptTemplate: "synthesis_matrix",
  },
  (cfg) => {
    portEl.value = String(cfg.bridgePort || 23120);
    tokenEl.value = cfg.httpToken || "";
    colEl.value = cfg.defaultCollection || "";
    tplEl.value = cfg.promptTemplate || "synthesis_matrix";
    void refreshStatus();
  }
);

document.getElementById("saveCfgBtn").addEventListener("click", async () => {
  await saveConfig();
  await refreshStatus();
});

document.getElementById("copyPromptBtn").addEventListener("click", async () => {
  await saveConfig();
  const res = await sendMsg({
    type: "BUILD_PROMPT",
    templateId: tplEl.value,
    collection: String(colEl.value || "").trim(),
  });
  if (!res.ok || !res.data || !res.data.prompt) {
    setStatus("Prompt error: " + (res.error || "Select items in Zotero or set a collection"), false);
    return;
  }
  await navigator.clipboard.writeText(res.data.prompt);
  setStatus("Copied [p. X | @citekey] grounded prompt to clipboard.", true);
});

document.getElementById("deltaBtn").addEventListener("click", async () => {
  await saveConfig();
  const tabs = await new Promise((resolve) => runtimeApi.tabs.query({ active: true, currentWindow: true }, resolve));
  const activeUrl = (tabs && tabs[0] && tabs[0].url) || "";
  const res = await sendMsg({
    type: "CHECK_DELTA",
    notebookUrl: activeUrl,
    collection: String(colEl.value || "").trim(),
    compileIfChanges: false,
  });
  if (!res.ok || !res.data) {
    setStatus("Delta check failed: " + (res.error || "Provide collection or open a linked NotebookLM tab"), false);
    return;
  }
  const d = res.data;
  const added = (d.added_keys && d.added_keys.length) || 0;
  const changed = (d.changed_keys && d.changed_keys.length) || 0;
  setStatus("Delta status: " + added + " new item(s), " + changed + " modified item(s) since last sync.", true);
});

document.getElementById("verifyPageBtn").addEventListener("click", async () => {
  await saveConfig();
  const tabs = await new Promise((resolve) => runtimeApi.tabs.query({ active: true, currentWindow: true }, resolve));
  const tab = tabs && tabs[0];
  if (!tab || !tab.id || !/^https:\/\/notebooklm\.google\.com\//i.test(tab.url || "")) {
    setStatus("Open a notebooklm.google.com tab first to capture a synthesis.", false);
    return;
  }
  runtimeApi.tabs.sendMessage(tab.id, { type: "GET_PAGE_SYNTHESIS" }, async (pageResp) => {
    const lastErr = runtimeApi.runtime && runtimeApi.runtime.lastError;
    if (lastErr || !pageResp || !pageResp.text) {
      setStatus("Highlight a NotebookLM response on the page first.", false);
      return;
    }
    const qRes = await sendMsg({
      type: "QUEUE_INBOX",
      title: "Verify: " + (pageResp.title || "NotebookLM Synthesis"),
      content: pageResp.text,
      kind: "verify_synthesis",
      notebookUrl: pageResp.notebookUrl || tab.url,
    });
    if (!qRes.ok) {
      setStatus("Inbox error: " + (qRes.error || "Check APORIA_HTTP_TOKEN"), false);
      return;
    }
    setStatus("Queued synthesis to MCP Inbox — ask your AI agent to verify claims.", true);
  });
});
