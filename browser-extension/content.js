"use strict";

(() => {
  if (window.__aporiaNotebookLmBridgeMounted) return;
  window.__aporiaNotebookLmBridgeMounted = true;

  const runtimeApi = typeof browser !== "undefined" ? browser : chrome;

  function sendBridgeMessage(payload) {
    return new Promise((resolve) => {
      try {
        runtimeApi.runtime.sendMessage(payload, (resp) => {
          const lastErr = runtimeApi.runtime && runtimeApi.runtime.lastError;
          if (lastErr) {
            resolve({ ok: false, error: lastErr.message || "Extension runtime unavailable" });
            return;
          }
          resolve(resp || { ok: false, error: "No response from background worker" });
        });
      } catch (err) {
        resolve({ ok: false, error: String((err && err.message) || err) });
      }
    });
  }

  function extractSynthesisText() {
    const sel = window.getSelection ? String(window.getSelection().toString() || "").trim() : "";
    if (sel.length >= 12) {
      return { text: sel, source: "selection" };
    }
    const candidates = document.querySelectorAll(
      "[data-test-id*='response'], .to-user-container, .chat-message-pair, message-content, .markdown-content, article"
    );
    for (let i = candidates.length - 1; i >= 0; i--) {
      const txt = String(candidates[i].innerText || candidates[i].textContent || "").trim();
      if (txt.length >= 40) {
        return { text: txt, source: "latest-response" };
      }
    }
    return { text: "", source: "none" };
  }

  function getNotebookTitle() {
    const h = document.querySelector("h1, [data-test-id*='title'], input[aria-label*='title' i]");
    const raw = h ? (h.value || h.textContent || "") : (document.title || "");
    const clean = String(raw).replace(/\s*[-|]\s*NotebookLM.*$/i, "").trim();
    return clean || "NotebookLM Synthesis";
  }

  const dock = document.createElement("div");
  dock.className = "aa-nlm-dock is-collapsed";
  dock.setAttribute("role", "region");
  dock.setAttribute("aria-label", "Aporia NotebookLM to Zotero Bridge");

  const toggleBtn = document.createElement("button");
  toggleBtn.type = "button";
  toggleBtn.className = "aa-nlm-toggle";
  toggleBtn.title = "Toggle Aporia Zotero Bridge (Verify [p. X | @citekey] claims or save synthesis to Zotero)";

  const led = document.createElement("span");
  led.className = "aa-nlm-led";
  toggleBtn.appendChild(led);

  const brand = document.createElement("span");
  brand.className = "aa-nlm-brand";
  brand.textContent = "Aporia · Zotero";
  toggleBtn.appendChild(brand);

  const panel = document.createElement("div");
  panel.className = "aa-nlm-panel";

  const makeActionBtn = (label, tip, cls, onClick) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "aa-nlm-btn " + cls;
    btn.textContent = label;
    btn.title = tip;
    btn.addEventListener("click", onClick);
    panel.appendChild(btn);
    return btn;
  };

  const statusLine = document.createElement("div");
  statusLine.className = "aa-nlm-status";
  statusLine.textContent = "Select a NotebookLM response (or leave unselected for latest).";

  function showToast(msg, isError) {
    statusLine.textContent = msg;
    statusLine.classList.toggle("is-error", Boolean(isError));
    statusLine.classList.toggle("is-ok", !isError);
  }

  makeActionBtn(
    "Verify in Inbox",
    "Queue selected (or latest) NotebookLM response into Aporia MCP Inbox for PDF page-level fact-checking",
    "is-verify",
    async () => {
      const found = extractSynthesisText();
      if (!found.text) {
        showToast("Highlight a NotebookLM synthesis passage first.", true);
        return;
      }
      showToast("Queueing synthesis to local MCP inbox…", false);
      const res = await sendBridgeMessage({
        type: "QUEUE_INBOX",
        title: "Verify: " + getNotebookTitle(),
        content: found.text,
        kind: "verify_synthesis",
        notebookUrl: window.location.href,
      });
      if (!res.ok) {
        showToast("Bridge error: " + (res.error || "Check :23120 & APORIA_HTTP_TOKEN in extension popup"), true);
        return;
      }
      const itemId = (res.data && res.data.item && res.data.item.id) || "queued";
      showToast("Queued (" + itemId + ") — ask your AI agent to check your NotebookLM inbox.", false);
    }
  );

  makeActionBtn(
    "Save to Zotero",
    "Resolve @citekeys to zotero:// links, append APA 7 bibliography, and save directly into Zotero",
    "is-save",
    async () => {
      const found = extractSynthesisText();
      if (!found.text) {
        showToast("Highlight a NotebookLM synthesis passage first.", true);
        return;
      }
      showToast("Saving @citekey-linked synthesis to Zotero…", false);
      const res = await sendBridgeMessage({
        type: "SAVE_SYNTHESIS",
        title: getNotebookTitle(),
        content: found.text,
        notebookUrl: window.location.href,
      });
      if (!res.ok) {
        showToast("Save failed: " + (res.error || "Check :23120 & APORIA_HTTP_TOKEN"), true);
        return;
      }
      const noteKey = (res.data && res.data.note_key) || "saved";
      showToast("Saved to Zotero Note (" + noteKey + ") with APA 7 references.", false);
    }
  );

  makeActionBtn(
    "Copy Citekey Prompt",
    "Copy a [p. X | @citekey]-enforcing synthesis prompt from your Zotero library",
    "is-prompt",
    async () => {
      showToast("Building grounded Zotero prompt…", false);
      const res = await sendBridgeMessage({ type: "BUILD_PROMPT" });
      if (!res.ok) {
        showToast("Prompt error: " + (res.error || "Check :23120 bridge"), true);
        return;
      }
      const promptText = (res.data && res.data.prompt) || "";
      if (!promptText) {
        showToast("No prompt returned — select items in Zotero or set a collection in popup.", true);
        return;
      }
      try {
        await navigator.clipboard.writeText(promptText);
        showToast("Copied [p. X | @citekey] prompt to clipboard.", false);
      } catch (_err) {
        showToast("Prompt ready — open extension popup to copy.", false);
      }
    }
  );

  panel.appendChild(statusLine);
  dock.appendChild(toggleBtn);
  dock.appendChild(panel);

  toggleBtn.addEventListener("click", async () => {
    const collapsed = dock.classList.toggle("is-collapsed");
    if (!collapsed) {
      const st = await sendBridgeMessage({ type: "BRIDGE_STATUS" });
      if (st.ok && st.data) {
        led.classList.toggle("is-online", Boolean(st.data.zotero_running));
        led.classList.toggle("is-offline", !st.data.zotero_running);
        showToast(
          st.data.zotero_running
            ? ("Zotero Online · " + (st.data.total_items || 0) + " items · Inbox: " + (st.data.pending_inbox || 0))
            : "MCP HTTP Bridge online (:23120), waiting for Zotero Desktop (:23119).",
          !st.data.zotero_running
        );
      } else {
        led.classList.remove("is-online");
        led.classList.add("is-offline");
        showToast("Start `aporia-atelier-mcp --http` and set token in toolbar popup.", true);
      }
    }
  });

  document.body.appendChild(dock);

  runtimeApi.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg && msg.type === "GET_PAGE_SYNTHESIS") {
      const found = extractSynthesisText();
      sendResponse({
        text: found.text,
        source: found.source,
        title: getNotebookTitle(),
        notebookUrl: window.location.href,
      });
      return true;
    }
    return false;
  });
})();
