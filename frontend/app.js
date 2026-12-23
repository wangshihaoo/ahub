import { escapeHtml, renderMarkdown } from "/static/markdown.js";

const $ = (id) => document.getElementById(id);
const KB_ID = "default";
const STORAGE_MODEL = "ahub.model";
const STORAGE_THEME = "ahub.theme";

const state = {
  config: null,
  health: null,
  models: [],
  conversations: [],
  activeId: null,
  activeConversation: null,
  messages: [],
  selectedModel: localStorage.getItem(STORAGE_MODEL) || "",
  kbEnabled: true,
  toolsEnabled: true,
  streaming: false,
  abortController: null,
  projects: [],
  projectId: "",
  preferences: null,
  memories: [],
  documents: [],
  modalOpen: false,
  docPollTimer: null,
  healthTimer: null,
  renderFrames: new Map(),
};

const els = {
  sidebar: $("sidebar"),
  sidebarOverlay: $("sidebar-overlay"),
  conversationSearch: $("conversation-search"),
  conversationList: $("conversation-list"),
  healthPill: $("health-pill"),
  healthDot: $("health-dot"),
  healthText: $("health-text"),
  chatTitle: $("chat-title"),
  chatModelChip: $("chat-model-chip"),
  chatScroll: $("chat-scroll"),
  welcome: $("welcome"),
  messages: $("messages"),
  configWarning: $("config-warning"),
  composer: $("composer"),
  promptInput: $("prompt-input"),
  uploadQueue: $("upload-queue"),
  fileInput: $("file-input"),
  kbToggle: $("kb-toggle"),
  toolsToggle: $("tools-toggle"),
  modelSelect: $("model-select"),
  sendBtn: $("send-btn"),
  stopBtn: $("stop-btn"),
  kbDrawer: $("kb-drawer"),
  kbServiceBanner: $("kb-service-banner"),
  kbStats: $("kb-stats"),
  uploadZone: $("upload-zone"),
  docList: $("doc-list"),
  kbQueryForm: $("kb-query-form"),
  kbQueryInput: $("kb-query-input"),
  kbQueryResults: $("kb-query-results"),
  settingsModal: $("settings-modal"),
  settingsForm: $("settings-form"),
  systemPrompt: $("settings-system-prompt"),
  temperature: $("settings-temperature"),
  temperatureOutput: $("temperature-output"),
  settingsModelName: $("settings-model-name"),
  globalInstructions: $("settings-global-instructions"),
  projectInstructions: $("settings-project-instructions"),
  projectLabel: $("settings-project-label"),
  memoryEnabled: $("memory-enabled"),
  memoryList: $("memory-list"),
  memoryForm: $("memory-form"),
  memoryInput: $("memory-input"),
  toastContainer: $("toast-container"),
  projectSelect: $("project-select"),
  projectCreateBtn: $("project-create-btn"),
  projectDeleteBtn: $("project-delete-btn"),
  exportBtn: $("export-conversation-btn"),
  kbSidebarBadge: $("kb-sidebar-badge"),
};

function toast(message, type = "") {
  const item = document.createElement("div");
  item.className = `toast ${type}`.trim();
  item.textContent = message;
  els.toastContainer.appendChild(item);
  window.setTimeout(() => item.remove(), 3600);
}

function getErrorMessage(error) {
  if (!error) return "未知错误";
  if (typeof error === "string") return error;
  return error.message || String(error);
}

async function requestJson(url, options = {}) {
  const init = { method: options.method || "GET", headers: { ...(options.headers || {}) } };
  if (options.body instanceof FormData) {
    init.body = options.body;
  } else if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  if (options.signal) init.signal = options.signal;
  let response;
  try {
    response = await fetch(url, init);
  } catch (error) {
    throw new Error(`网络请求失败：${getErrorMessage(error)}`);
  }
  if (!response.ok) {
    let payload = null;
    try {
      payload = await response.json();
    } catch {
      /* non-JSON error body */
    }
    let detail = payload?.detail ?? payload?.message ?? `请求失败（HTTP ${response.status}）`;
    if (Array.isArray(detail)) {
      detail = detail.map((row) => row?.msg || JSON.stringify(row)).join("；");
    }
    const error = new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    error.status = response.status;
    error.code = payload?.code;
    throw error;
  }
  if (response.status === 204) return null;
  return response.json();
}

function formatBytes(value) {
  const bytes = Number(value || 0);
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const diff = Date.now() - date.getTime();
  if (diff < 60_000) return "刚刚";
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
  return date.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });
}

function makeTitle(text) {
  const compact = String(text || "").trim().replace(/\s+/g, " ").replace(/^[#>*\-\s]+/, "");
  if (!compact) return "新对话";
  return compact.length > 48 ? `${compact.slice(0, 48).trim()}…` : compact;
}

/* ----------------------------- Theme / layout ----------------------------- */

function initTheme() {
  const stored = localStorage.getItem(STORAGE_THEME);
  const prefersDark = window.matchMedia?.("(prefers-color-scheme: dark)").matches;
  const theme = stored || (prefersDark ? "dark" : "light");
  document.documentElement.dataset.theme = theme;
  $("theme-toggle").textContent = theme === "dark" ? "☀" : "☾";
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem(STORAGE_THEME, next);
  $("theme-toggle").textContent = next === "dark" ? "☀" : "☾";
}

function openSidebar() {
  els.sidebar.classList.add("open");
  els.sidebarOverlay.classList.add("show");
}

function closeSidebar() {
  els.sidebar.classList.remove("open");
  els.sidebarOverlay.classList.remove("show");
}

function autoResizeInput() {
  els.promptInput.style.height = "auto";
  els.promptInput.style.height = `${Math.min(els.promptInput.scrollHeight, 190)}px`;
}

function scrollToBottom(force = false) {
  const distance = els.chatScroll.scrollHeight - els.chatScroll.scrollTop - els.chatScroll.clientHeight;
  if (force || state.streaming || distance < 240) {
    els.chatScroll.scrollTop = els.chatScroll.scrollHeight;
  }
}

function showConfigWarning() {
  const config = state.config || {};
  const missing = [];
  if (!config.openai_configured) missing.push("OPENAI_API_KEY（对话与工具调用）");
  if (!config.bailian_configured) missing.push("DASHSCOPE_API_KEY（知识库 Embedding / Rerank / 图谱抽取）");
  if (!missing.length) {
    els.configWarning.classList.add("hidden");
    els.configWarning.textContent = "";
    return;
  }
  els.configWarning.classList.remove("hidden");
  els.configWarning.textContent = `待配置：${missing.join("、")}。请填写项目根目录 .env 后重启后端；密钥只从环境变量读取。`;
}

/* --------------------------------- Models -------------------------------- */

function updateModelUi() {
  const model = state.selectedModel || state.activeConversation?.model || "";
  els.chatModelChip.textContent = model || "未选择模型";
  if (state.modalOpen) els.settingsModelName.textContent = model || "跟随聊天输入框选择";
  if (model && els.modelSelect.value !== model) els.modelSelect.value = model;
}

function populateModelSelect() {
  if (!state.models.length) {
    els.modelSelect.innerHTML = `<option value="">${state.config?.openai_configured ? "暂无可用模型" : "配置 OPENAI_API_KEY 并重启后加载"}</option>`;
    els.modelSelect.disabled = true;
    updateModelUi();
    return;
  }
  els.modelSelect.disabled = false;
  const preferred = [
    state.selectedModel,
    state.activeConversation?.model,
    state.config?.default_model,
  ].filter(Boolean);
  const ids = state.models.map((model) => model.id);
  state.selectedModel = preferred.find((id) => ids.includes(id)) || state.selectedModel || ids[0] || "";
  if (!ids.includes(state.selectedModel)) state.selectedModel = ids[0] || "";
  els.modelSelect.innerHTML = state.models
    .map((model) => {
      const owner = model.owned_by ? ` · ${model.owned_by}` : "";
      return `<option value="${escapeHtml(model.id)}">${escapeHtml(model.id + owner)}</option>`;
    })
    .join("");
  if (state.selectedModel) els.modelSelect.value = state.selectedModel;
  updateModelUi();
}

async function loadModels(manual = false) {
  if (!state.config?.openai_configured) {
    state.models = [];
    populateModelSelect();
    if (manual) toast("请先在 .env 中填写 OPENAI_API_KEY 并重启后端", "error");
    return;
  }
  if (manual) els.modelSelect.innerHTML = `<option value="">正在刷新模型…</option>`;
  try {
    const models = await requestJson("/api/models");
    state.models = Array.isArray(models) ? models : [];
    if (!state.models.length) toast("当前 API Key 未返回任何可用模型", "error");
    populateModelSelect();
    if (manual) toast(`已加载 ${state.models.length} 个可用模型`, "success");
  } catch (error) {
    state.models = [];
    els.modelSelect.disabled = true;
    els.modelSelect.innerHTML = `<option value="">模型列表加载失败</option>`;
    updateModelUi();
    if (manual) toast(`模型列表加载失败：${getErrorMessage(error)}`, "error");
  }
}

function handleModelChange() {
  if (!els.modelSelect.value) return;
  state.selectedModel = els.modelSelect.value;
  localStorage.setItem(STORAGE_MODEL, state.selectedModel);
  updateModelUi();
  if (state.activeId) {
    requestJson(`/api/conversations/${state.activeId}`, {
      method: "PATCH",
      body: { model: state.selectedModel },
    }).catch((error) => toast(`保存模型选择失败：${getErrorMessage(error)}`, "error"));
  }
}

/* ------------------------------- Conversations --------------------------- */

function renderConversations() {
  if (!state.conversations.length) {
    els.conversationList.innerHTML = `<div class="conv-empty">${els.conversationSearch.value.trim() ? "没有匹配的对话" : "还没有对话，开始第一次提问吧。"}</div>`;
    return;
  }
  els.conversationList.innerHTML = state.conversations
    .map(
      (conversation) => `
      <div class="conversation-item ${conversation.id === state.activeId ? "active" : ""}" data-id="${escapeHtml(conversation.id)}" tabindex="0" role="button">
        <div class="conv-main">
          <span class="conv-title">${escapeHtml(conversation.title || "新对话")}</span>
          <span class="conv-time">${escapeHtml(formatTime(conversation.updated_at))}${conversation.project_id ? " · 项目" : ""}</span>
        </div>
        <div class="conv-actions">
          <button class="conv-action" type="button" data-action="rename" title="重命名">✎</button>
          <button class="conv-action" type="button" data-action="archive" title="归档">▣</button>
          <button class="conv-action" type="button" data-action="delete" title="删除">✕</button>
        </div>
      </div>`,
    )
    .join("");
}

async function loadConversations() {
  const params = new URLSearchParams({ limit: "200" });
  const query = els.conversationSearch.value.trim();
  if (query) params.set("q", query);
  if (state.projectId) params.set("project_id", state.projectId);
  try {
    state.conversations = await requestJson(`/api/conversations?${params.toString()}`);
    renderConversations();
  } catch (error) {
    toast(`读取对话列表失败：${getErrorMessage(error)}`, "error");
  }
}

let searchTimer = null;
function scheduleConversationSearch() {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(loadConversations, 280);
}

function normaliseMessage(message) {
  return {
    ...message,
    content: message.content || "",
    reasoning: message.reasoning || "",
    notices: message.notices || [],
    tool_runs: message.tool_runs || [],
    citations: message.citations || [],
    tool_calls: message.tool_calls || [],
  };
}

function applyConversation(detail) {
  state.activeConversation = detail;
  state.activeId = detail.id;
  state.messages = (detail.messages || []).map(normaliseMessage);
  state.selectedModel = detail.model || state.selectedModel;
  if (detail.model) localStorage.setItem(STORAGE_MODEL, detail.model);
  state.kbEnabled = Boolean(detail.use_knowledge_base);
  state.toolsEnabled = Boolean(detail.enable_tools);
  els.chatTitle.textContent = detail.title || "新对话";
  updateToggles();
  updateModelUi();
  renderMessages();
  renderConversations();
  scrollToBottom(true);
}

async function openConversation(conversationId) {
  if (state.streaming) stopStreaming();
  try {
    const detail = await requestJson(`/api/conversations/${conversationId}`);
    applyConversation(detail);
    closeSidebar();
  } catch (error) {
    toast(`打开对话失败：${getErrorMessage(error)}`, "error");
  }
}

async function syncActiveConversation() {
  if (!state.activeId || state.streaming) return;
  try {
    const detail = await requestJson(`/api/conversations/${state.activeId}`);
    applyConversation(detail);
  } catch {
    /* the conversation may have been deleted elsewhere */
  }
}

function newChat() {
  if (state.streaming) stopStreaming();
  state.activeId = null;
  state.activeConversation = null;
  state.messages = [];
  state.kbEnabled = state.config?.default_use_knowledge_base !== false;
  state.toolsEnabled = true;
  state.draftSystemPrompt = null;
  state.draftTemperature = null;
  els.chatTitle.textContent = "新对话";
  renderMessages();
  renderConversations();
  updateToggles();
  updateModelUi();
  closeSidebar();
  els.promptInput.focus();
}

async function ensureConversation() {
  if (state.activeId) return state.activeConversation;
  const payload = {
    model: state.selectedModel || null,
    system_prompt: state.draftSystemPrompt ?? null,
    temperature: state.draftTemperature ?? null,
    use_knowledge_base: state.kbEnabled,
    enable_tools: state.toolsEnabled,
    knowledge_base_id: KB_ID,
    project_id: state.projectId || null,
  };
  const detail = await requestJson("/api/conversations", { method: "POST", body: payload });
  state.activeConversation = detail;
  state.activeId = detail.id;
  return detail;
}

async function renameConversation(conversationId, currentTitle) {
  const title = window.prompt("重命名对话", currentTitle || "");
  if (title === null || !title.trim()) return;
  try {
    await requestJson(`/api/conversations/${conversationId}`, {
      method: "PATCH",
      body: { title: title.trim() },
    });
    if (conversationId === state.activeId) els.chatTitle.textContent = title.trim();
    await loadConversations();
  } catch (error) {
    toast(`重命名失败：${getErrorMessage(error)}`, "error");
  }
}

async function archiveConversation(conversationId) {
  try {
    await requestJson(`/api/conversations/${conversationId}`, {
      method: "PATCH",
      body: { archived: true },
    });
    if (conversationId === state.activeId) newChat();
    await loadConversations();
    toast("对话已归档（数据仍保留在 PostgreSQL）", "success");
  } catch (error) {
    toast(`归档失败：${getErrorMessage(error)}`, "error");
  }
}

async function deleteConversation(conversationId) {
  const row = state.conversations.find((item) => item.id === conversationId);
  if (!window.confirm(`删除对话「${row?.title || "新对话"}」？此操作不可撤销。`)) return;
  try {
    await requestJson(`/api/conversations/${conversationId}`, { method: "DELETE" });
    if (conversationId === state.activeId) {
      if (state.streaming) stopStreaming();
      newChat();
    }
    await loadConversations();
    toast("对话已删除", "success");
  } catch (error) {
    toast(`删除失败：${getErrorMessage(error)}`, "error");
  }
}

function exportActiveConversation() {
  if (!state.activeId) {
    toast("当前没有可导出的对话");
    return;
  }
  const anchor = document.createElement("a");
  anchor.href = `/api/conversations/${encodeURIComponent(state.activeId)}/export?format=markdown`;
  anchor.download = "";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

/* ------------------------------ Message rendering ------------------------- */

function isLastAssistant(index) {
  if (state.messages[index]?.role !== "assistant") return false;
  for (let i = index + 1; i < state.messages.length; i += 1) {
    if (state.messages[i].role === "assistant") return false;
  }
  return true;
}

function renderToolTraces(message) {
  const live = message.tool_runs || [];
  const stored = (message.tool_calls || []).map((call) => ({
    name: call.name,
    status: "done",
    preview: call.result,
  }));
  const traces = live.length ? live : stored;
  if (!traces.length) return "";
  const labels = {
    calculator: "计算器",
    get_current_time: "当前时间",
    unit_convert: "单位换算",
    web_search: "网页搜索",
    fetch_url: "读取网页",
    search_local_knowledge: "本地知识库",
    save_memory: "长期记忆",
    tools: "工具调用",
  };
  return `<div class="tool-traces">${traces
    .map((tool) => {
      const status = tool.status === "running" ? "running" : "done";
      const label = labels[tool.name] || tool.name || "工具";
      return `<span class="tool-chip ${status}" title="${escapeHtml(tool.arguments || tool.preview || label)}">${escapeHtml(label)}${status === "running" ? " · 运行中" : " · 已完成"}</span>`;
    })
    .join("")}</div>`;
}

function messageBodyHtml(message, index) {
  const assistant = message.role === "assistant";
  const raw = message.content || "";
  let contentHtml;
  if (message.status === "streaming" && !raw) {
    contentHtml = `<span class="typing-dots" aria-label="正在生成"><span></span><span></span><span></span></span>`;
  } else if (assistant) {
    contentHtml = renderMarkdown(raw);
  } else {
    contentHtml = escapeHtml(raw);
  }
  if (message.status === "streaming" && raw) {
    contentHtml = `<div class="streaming-caret">${contentHtml}</div>`;
  }
  const reasoning = message.reasoning
    ? `<details class="reasoning-box" ${message.status === "streaming" ? "open" : ""}><summary>思考过程</summary><div class="reasoning-content">${escapeHtml(message.reasoning).replace(/\n/g, "<br />")}</div></details>`
    : `<details class="reasoning-box hidden"><summary>思考过程</summary><div class="reasoning-content"></div></details>`;
  const notices = (message.notices || []).length
    ? `<div class="notice-list">${message.notices
        .map((notice) => `<div class="notice ${notice.level === "error" ? "error" : ""}">${escapeHtml(notice.text || notice.message || "")}</div>`)
        .join("")}</div>`
    : `<div class="notice-list"></div>`;
  const citations = (message.citations || []).length
    ? `<div class="citations">${message.citations
        .map((citation) => {
          const pages = citation.page_start
            ? ` · 第 ${citation.page_start}${citation.page_end && citation.page_end !== citation.page_start ? `-${citation.page_end}` : ""} 页`
            : "";
          const score = Number(citation.score || 0).toFixed(3);
          return `<span class="citation-chip" title="${escapeHtml(citation.snippet || "")}"><span class="citation-index">[${escapeHtml(citation.index ?? "?")}]</span>${escapeHtml(citation.filename || "文档")}${escapeHtml(pages)} · ${score}</span>`;
        })
        .join("")}</div>`
    : `<div class="citations"></div>`;
  const canRegenerate = assistant && isLastAssistant(index) && !state.streaming && raw.trim();
  const actions = [
    raw.trim()
      ? `<button class="msg-action" type="button" data-action="copy">复制</button>`
      : "",
    assistant && canRegenerate
      ? `<button class="msg-action" type="button" data-action="regenerate">重新生成</button>`
      : "",
    !assistant && !state.streaming
      ? `<button class="msg-action" type="button" data-action="edit">编辑并重发</button>`
      : "",
  ]
    .filter(Boolean)
    .join("");
  const author = assistant ? "AHub" : "你";
  const avatar = assistant ? "AH" : "你";
  const modelLabel = assistant && message.model ? `<span class="message-model">${escapeHtml(message.model)}</span>` : "";
  const statusLabel = message.status === "stopped" ? `<span class="message-model">已停止</span>` : "";
  const meta = `<div class="message-meta"><span class="message-author">${author}</span>${modelLabel}${statusLabel}</div>`;
  return `
    <div class="avatar">${avatar}</div>
    <div class="message-body">
      ${meta}
      ${assistant ? renderToolTraces(message) : ""}
      ${assistant ? reasoning : ""}
      <div class="message-content">${contentHtml}</div>
      ${notices}
      ${citations}
      <div class="message-actions">${actions}</div>
    </div>`;
}

function renderMessageElement(message, index) {
  const article = document.createElement("article");
  article.className = `message ${message.role}`;
  article.dataset.id = message.id;
  article.innerHTML = messageBodyHtml(message, index);
  return article;
}

function renderMessages() {
  els.welcome.classList.toggle("hidden", state.messages.length > 0);
  els.messages.innerHTML = "";
  state.messages.forEach((message, index) => {
    els.messages.appendChild(renderMessageElement(message, index));
  });
}

function updateMessageDom(message) {
  const index = state.messages.findIndex((item) => item.id === message.id);
  if (index < 0) return;
  let element = els.messages.querySelector(`[data-id="${CSS.escape(message.id)}"]`);
  if (!element) {
    renderMessages();
    return;
  }
  const wasEditing = element.querySelector(".reasoning-box[open]");
  element.className = `message ${message.role}`;
  element.innerHTML = messageBodyHtml(message, index);
  if (wasEditing && message.reasoning) {
    const details = element.querySelector(".reasoning-box");
    if (details) details.open = true;
  }
  scrollToBottom();
}

function scheduleMessageUpdate(message) {
  if (state.renderFrames.has(message.id)) return;
  const frame = window.requestAnimationFrame(() => {
    state.renderFrames.delete(message.id);
    updateMessageDom(message);
  });
  state.renderFrames.set(message.id, frame);
}

/* ------------------------------- SSE client ------------------------------ */

function makeAssistantPlaceholder() {
  return {
    id: `pending-assistant-${Date.now()}`,
    role: "assistant",
    content: "",
    status: "streaming",
    model: state.selectedModel || null,
    reasoning: "",
    notices: [],
    tool_runs: [],
    citations: [],
    tool_calls: [],
    usage: {},
  };
}

function updateComposerState() {
  els.sendBtn.classList.toggle("hidden", state.streaming);
  els.stopBtn.classList.toggle("hidden", !state.streaming);
  els.promptInput.disabled = state.streaming;
}

async function consumeSSE(response, onEvent) {
  if (!response.body) throw new Error("浏览器未收到流式响应体");
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  const dispatch = async (block) => {
    const dataLines = [];
    for (const line of block.replace(/\r/g, "").split("\n")) {
      if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
    }
    if (!dataLines.length) return;
    const raw = dataLines.join("\n").trim();
    if (!raw || raw === "[DONE]") return;
    let event;
    try {
      event = JSON.parse(raw);
    } catch {
      throw new Error("服务端发送了无法解析的流式事件");
    }
    await onEvent(event);
  };
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      await dispatch(block);
      boundary = buffer.indexOf("\n\n");
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) await dispatch(buffer);
}

function addNotice(assistant, text, level = "") {
  if (!text) return;
  if (!assistant.notices.some((item) => item.text === text)) assistant.notices.push({ text, level });
}

async function runAgentStream(url, payload, userMessage, assistant) {
  state.streaming = true;
  state.abortController = new AbortController();
  updateComposerState();
  let terminal = false;
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify(payload),
      signal: state.abortController.signal,
    });
    if (!response.ok) {
      let data = null;
      try {
        data = await response.json();
      } catch {
        /* ignore */
      }
      let detail = data?.detail ?? `请求失败（HTTP ${response.status}）`;
      if (Array.isArray(detail)) detail = detail.map((item) => item?.msg || "").join("；");
      throw new Error(String(detail));
    }
    await consumeSSE(response, async (event) => {
      switch (event.type) {
        case "start": {
          if (userMessage && event.user_message_id) userMessage.id = event.user_message_id;
          if (event.assistant_message_id) assistant.id = event.assistant_message_id;
          if (event.model) assistant.model = event.model;
          if (userMessage && els.chatTitle.textContent === "新对话") {
            els.chatTitle.textContent = makeTitle(userMessage.content);
          }
          renderMessages();
          break;
        }
        case "model": {
          assistant.model = event.model || assistant.model;
          if (state.activeConversation) state.activeConversation.model = assistant.model;
          updateModelUi();
          scheduleMessageUpdate(assistant);
          break;
        }
        case "delta": {
          assistant.content += event.content || "";
          scheduleMessageUpdate(assistant);
          break;
        }
        case "reasoning": {
          assistant.reasoning += event.content || "";
          scheduleMessageUpdate(assistant);
          break;
        }
        case "citations": {
          assistant.citations = event.citations || [];
          scheduleMessageUpdate(assistant);
          break;
        }
        case "kb_status":
        case "kb_warning": {
          addNotice(assistant, event.message || "", event.type === "kb_warning" ? "error" : "");
          scheduleMessageUpdate(assistant);
          break;
        }
        case "tool_status": {
          const callId = event.call_id || event.name || `call-${Date.now()}`;
          const existing = assistant.tool_runs.find((tool) => tool.call_id === callId);
          if (event.status === "running") {
            if (existing) Object.assign(existing, { status: "running", name: event.name, arguments: event.arguments || "" });
            else assistant.tool_runs.push({ call_id: callId, name: event.name, status: "running", arguments: event.arguments || "" });
          } else if (event.status === "fallback") {
            addNotice(assistant, event.message || "当前模型不支持工具调用，已降级为普通对话。");
          }
          scheduleMessageUpdate(assistant);
          break;
        }
        case "tool_result": {
          const callId = event.call_id || event.name || "";
          const existing = assistant.tool_runs.find((tool) => tool.call_id === callId);
          if (existing) {
            existing.status = "done";
            existing.preview = event.preview || existing.preview || "";
          } else if (event.name) {
            assistant.tool_runs.push({ call_id: callId, name: event.name, status: "done", preview: event.preview || "" });
          }
          scheduleMessageUpdate(assistant);
          break;
        }
        case "usage": {
          assistant.usage = event.usage || assistant.usage;
          break;
        }
        case "error": {
          terminal = true;
          assistant.status = "error";
          assistant.error = event.message || "生成失败";
          addNotice(assistant, assistant.error, "error");
          scheduleMessageUpdate(assistant);
          toast(assistant.error, "error");
          break;
        }
        case "done": {
          terminal = true;
          const finalMessage = event.message || {};
          const previousReasoning = assistant.reasoning;
          const previousNotices = assistant.notices;
          const previousTools = assistant.tool_runs;
          Object.assign(assistant, finalMessage);
          assistant.reasoning = previousReasoning || assistant.reasoning || "";
          assistant.notices = previousNotices.length ? previousNotices : assistant.notices || [];
          if (Array.isArray(assistant.tool_calls) && assistant.tool_calls.length && !previousTools.length) {
            assistant.tool_runs = assistant.tool_calls.map((call) => ({
              call_id: call.id,
              name: call.name,
              status: "done",
              preview: call.result,
            }));
          }
          assistant.status = assistant.status === "error" ? "error" : "completed";
          scheduleMessageUpdate(assistant);
          break;
        }
        default:
          break;
      }
    });
    if (!terminal) {
      assistant.status = assistant.status === "streaming" ? "error" : assistant.status;
      if (assistant.status === "error" && !assistant.error) addNotice(assistant, "流式连接提前结束，未收到完成事件。", "error");
      scheduleMessageUpdate(assistant);
    }
  } catch (error) {
    if (error?.name === "AbortError") {
      assistant.status = "stopped";
      assistant.finish_reason = "cancelled";
      updateMessageDom(assistant);
      toast("已停止生成");
      window.setTimeout(syncActiveConversation, 500);
    } else {
      assistant.status = "error";
      assistant.error = getErrorMessage(error);
      addNotice(assistant, assistant.error, "error");
      scheduleMessageUpdate(assistant);
      toast(`生成失败：${assistant.error}`, "error");
    }
  } finally {
    state.streaming = false;
    state.abortController = null;
    updateComposerState();
    await loadConversations();
    els.promptInput.focus();
  }
}

async function sendMessage(forcedText) {
  if (state.streaming) return;
  const text = String(forcedText ?? els.promptInput.value).trim();
  if (!text) return;
  if (!state.models.length) {
    showConfigWarning();
    toast("请先在 .env 中配置可用的 OPENAI_API_KEY，并重启后端", "error");
    return;
  }
  let conversation;
  try {
    conversation = await ensureConversation();
  } catch (error) {
    toast(`创建对话失败：${getErrorMessage(error)}`, "error");
    return;
  }
  if (!forcedText) {
    els.promptInput.value = "";
    autoResizeInput();
  }
  const now = new Date().toISOString();
  const userMessage = {
    id: `pending-user-${Date.now()}`,
    role: "user",
    content: text,
    status: "completed",
    created_at: now,
  };
  const assistant = makeAssistantPlaceholder();
  state.messages.push(userMessage, assistant);
  renderMessages();
  scrollToBottom(true);
  const payload = {
    conversation_id: conversation.id,
    message: text,
    model: state.selectedModel || null,
    use_knowledge_base: state.kbEnabled,
    enable_tools: state.toolsEnabled,
    knowledge_base_id: KB_ID,
  };
  if (conversation.temperature !== null && conversation.temperature !== undefined) {
    payload.temperature = conversation.temperature;
  }
  await runAgentStream("/api/chat", payload, userMessage, assistant);
}

async function regenerateLast() {
  if (state.streaming || !state.activeId) return;
  if (state.messages.length && state.messages[state.messages.length - 1].role === "assistant") {
    state.messages.pop();
  }
  const assistant = makeAssistantPlaceholder();
  state.messages.push(assistant);
  renderMessages();
  scrollToBottom(true);
  const payload = {
    model: state.selectedModel || null,
    use_knowledge_base: state.kbEnabled,
    enable_tools: state.toolsEnabled,
  };
  if (state.activeConversation?.temperature !== null && state.activeConversation?.temperature !== undefined) {
    payload.temperature = state.activeConversation.temperature;
  }
  await runAgentStream(
    `/api/conversations/${encodeURIComponent(state.activeId)}/regenerate`,
    payload,
    null,
    assistant,
  );
}

async function editAndResend(messageId, content) {
  if (state.streaming || !state.activeId) return;
  const index = state.messages.findIndex((message) => message.id === messageId);
  if (index < 0) return;
  state.messages = state.messages.slice(0, index + 1);
  state.messages[index].content = content;
  state.messages[index].status = "completed";
  const assistant = makeAssistantPlaceholder();
  state.messages.push(assistant);
  renderMessages();
  scrollToBottom(true);
  const payload = {
    content,
    model: state.selectedModel || null,
    use_knowledge_base: state.kbEnabled,
    enable_tools: state.toolsEnabled,
  };
  if (state.activeConversation?.temperature !== null && state.activeConversation?.temperature !== undefined) {
    payload.temperature = state.activeConversation.temperature;
  }
  await runAgentStream(
    `/api/conversations/${encodeURIComponent(state.activeId)}/messages/${encodeURIComponent(messageId)}/edit`,
    payload,
    state.messages[index],
    assistant,
  );
}

function stopStreaming() {
  if (state.abortController) state.abortController.abort();
}

/* --------------------------------- Toggles ------------------------------- */

function updateToggles() {
  els.kbToggle.classList.toggle("active", state.kbEnabled);
  els.kbToggle.setAttribute("aria-pressed", String(state.kbEnabled));
  els.kbToggle.querySelector("em").textContent = state.kbEnabled ? "开" : "关";
  els.toolsToggle.classList.toggle("active", state.toolsEnabled);
  els.toolsToggle.setAttribute("aria-pressed", String(state.toolsEnabled));
  els.toolsToggle.querySelector("em").textContent = state.toolsEnabled ? "开" : "关";
  els.kbSidebarBadge.textContent = state.kbEnabled ? "默认开启" : "已关闭";
  if (state.activeConversation) {
    state.activeConversation.use_knowledge_base = state.kbEnabled;
    state.activeConversation.enable_tools = state.toolsEnabled;
  }
}

async function persistConversationToggle() {
  if (!state.activeId) return;
  try {
    await requestJson(`/api/conversations/${state.activeId}`, {
      method: "PATCH",
      body: { use_knowledge_base: state.kbEnabled, enable_tools: state.toolsEnabled },
    });
  } catch (error) {
    toast(`保存对话选项失败：${getErrorMessage(error)}`, "error");
  }
}

/* ------------------------------- Knowledge base --------------------------- */

function componentIsOk(name) {
  return Boolean(state.health?.components?.[name]?.ok);
}

function renderKbBanner() {
  if (!state.health) {
    els.kbServiceBanner.textContent = "正在检查本地知识库服务…";
    return;
  }
  const names = ["postgresql", "redis", "milvus", "neo4j", "minio"];
  const down = names.filter((name) => !componentIsOk(name));
  const labels = { postgresql: "PostgreSQL", redis: "Redis/Celery", milvus: "Milvus", neo4j: "Neo4j", minio: "MinIO" };
  if (down.length) {
    els.kbServiceBanner.classList.remove("ok");
    els.kbServiceBanner.textContent = `部分基础设施离线：${down.map((name) => labels[name]).join("、")}。请在项目目录启动对应服务后重试。`;
    return;
  }
  if (!state.config?.bailian_configured) {
    els.kbServiceBanner.classList.remove("ok");
    els.kbServiceBanner.textContent = "PostgreSQL / Redis / Milvus / Neo4j / MinIO 均已在线；请填写 DASHSCOPE_API_KEY 并重启后端以启用百炼 Embedding、Rerank 与图谱抽取。";
    return;
  }
  els.kbServiceBanner.classList.add("ok");
  els.kbServiceBanner.textContent = "本地知识库已就绪：原始文件存入 MinIO，结构化信息存入 PostgreSQL，切片与向量存入 Milvus，实体关系存入 Neo4j，解析任务由 Redis + Celery 调度。";
}

function renderKbStats(stats) {
  const rows = [
    ["文档", stats.documents],
    ["切片", stats.chunks],
    ["实体", stats.entities],
    ["关系", stats.relations],
  ];
  els.kbStats.innerHTML = rows
    .map(([label, value]) => `<div class="stat-card"><strong>${Number(value || 0)}</strong><span>${label}</span></div>`)
    .join("");
}

async function loadKbStats() {
  try {
    renderKbStats(await requestJson(`/api/knowledge/stats?knowledge_base_id=${KB_ID}`));
  } catch (error) {
    renderKbBanner();
    toast(`读取知识库统计失败：${getErrorMessage(error)}`, "error");
  }
}

const DOC_STATUS_LABELS = {
  queued: "排队中",
  processing: "解析中",
  completed: "已完成",
  failed: "失败",
};

function renderDocuments() {
  if (!state.documents.length) {
    els.docList.innerHTML = `<div class="doc-empty">知识库中还没有文档。<br />上传原文后，系统会自动解析切片、向量化并抽取实体关系。</div>`;
    return;
  }
  els.docList.innerHTML = state.documents
    .map((doc) => {
      const suffix = (doc.filename.split(".").pop() || "doc").slice(0, 4).toUpperCase();
      const status = doc.status || "queued";
      const pending = status === "queued" || status === "processing";
      const progress = Math.max(0, Math.min(100, Number(doc.progress || 0)));
      return `
        <div class="doc-item" data-id="${escapeHtml(doc.id)}">
          <div class="doc-icon">${escapeHtml(suffix)}</div>
          <div class="doc-main">
            <div class="doc-name" title="${escapeHtml(doc.original_filename || doc.filename)}">${escapeHtml(doc.filename)}</div>
            <div class="doc-meta">
              <span class="status-badge ${escapeHtml(status)}">${escapeHtml(DOC_STATUS_LABELS[status] || status)}</span>
              ${formatBytes(doc.size_bytes)} · ${Number(doc.chunk_count || 0)} 切片 · ${Number(doc.entity_count || 0)} 实体 · ${Number(doc.relation_count || 0)} 关系
            </div>
            ${doc.error ? `<div class="doc-error">${escapeHtml(doc.error)}</div>` : ""}
            ${pending ? `<div class="doc-progress"><span style="width:${progress}%"></span></div>` : ""}
          </div>
          <div class="doc-actions">
            <button class="doc-action" type="button" data-action="download" title="下载原始文件">⇩</button>
            <button class="doc-action" type="button" data-action="reindex" title="重新解析">↻</button>
            <button class="doc-action danger" type="button" data-action="delete" title="删除文档">✕</button>
          </div>
        </div>`;
    })
    .join("");
}

async function loadDocuments() {
  try {
    state.documents = await requestJson(`/api/knowledge/documents?knowledge_base_id=${KB_ID}&limit=200`);
    renderDocuments();
    const pending = state.documents.some((doc) => ["queued", "processing"].includes(doc.status));
    window.clearTimeout(state.docPollTimer);
    if (pending) {
      state.docPollTimer = window.setTimeout(async () => {
        await Promise.all([loadDocuments(), loadKbStats(), loadHealth()]);
      }, 1800);
    }
  } catch (error) {
    toast(`读取文档列表失败：${getErrorMessage(error)}`, "error");
  }
}

function openKbDrawer() {
  els.kbDrawer.classList.remove("hidden");
  els.kbDrawer.setAttribute("aria-hidden", "false");
  renderKbBanner();
  Promise.all([loadDocuments(), loadKbStats(), loadHealth()]);
}

function closeKbDrawer() {
  els.kbDrawer.classList.add("hidden");
  els.kbDrawer.setAttribute("aria-hidden", "true");
}

function addUploadChip(name, status, detail = "") {
  const chip = document.createElement("span");
  chip.className = `upload-chip ${status}`;
  chip.textContent = status === "uploading" ? `${name} · 上传中…` : status === "success" ? `${name} · 已入队` : `${name} · ${detail || "上传失败"}`;
  els.uploadQueue.appendChild(chip);
  if (status !== "uploading") window.setTimeout(() => chip.remove(), 6500);
  return chip;
}

async function uploadFiles(files) {
  const list = Array.from(files || []);
  if (!list.length) return;
  const maxBytes = Number(state.config?.max_upload_bytes || 0);
  for (const file of list) {
    if (maxBytes && file.size > maxBytes) {
      toast(`${file.name} 超过 ${formatBytes(maxBytes)} 上限`, "error");
      continue;
    }
    addUploadChip(file.name, "uploading");
    const form = new FormData();
    form.append("file", file);
    form.append("knowledge_base_id", KB_ID);
    try {
      await requestJson("/api/knowledge/documents", { method: "POST", body: form });
      addUploadChip(file.name, "success");
      toast(`${file.name} 已上传并进入解析队列`, "success");
    } catch (error) {
      addUploadChip(file.name, "failed");
      toast(`${file.name} 上传失败：${getErrorMessage(error)}`, "error");
    }
  }
  openKbDrawer();
}

async function deleteDocument(documentId) {
  const doc = state.documents.find((item) => item.id === documentId);
  if (!window.confirm(`删除文档「${doc?.filename || documentId}」及其切片、向量和图谱数据？`)) return;
  try {
    const result = await requestJson(`/api/knowledge/documents/${documentId}`, { method: "DELETE" });
    if (result?.warnings?.length) toast(`已删除，但有警告：${result.warnings.join("；")}`, "error");
    else toast("文档及其索引数据已删除", "success");
    await Promise.all([loadDocuments(), loadKbStats(), loadHealth()]);
  } catch (error) {
    toast(`删除文档失败：${getErrorMessage(error)}`, "error");
  }
}

async function reindexDocument(documentId) {
  try {
    await requestJson(`/api/knowledge/documents/${documentId}/reindex`, { method: "POST" });
    toast("已重新提交解析任务", "success");
    await loadDocuments();
  } catch (error) {
    toast(`重新索引失败：${getErrorMessage(error)}`, "error");
  }
}

async function queryKnowledge(event) {
  event.preventDefault();
  const query = els.kbQueryInput.value.trim();
  if (!query) return;
  if (!state.config?.bailian_configured) {
    toast("请先在 .env 中填写 DASHSCOPE_API_KEY 并重启后端", "error");
    return;
  }
  els.kbQueryResults.innerHTML = `<div class="doc-empty">正在检索并重排…</div>`;
  try {
    const result = await requestJson("/api/knowledge/query", {
      method: "POST",
      body: { query, top_k: 5, use_rerank: true, knowledge_base_id: KB_ID },
    });
    if (!result.hits.length) {
      els.kbQueryResults.innerHTML = `<div class="doc-empty">没有检索到相关切片。</div>`;
      return;
    }
    els.kbQueryResults.innerHTML = result.hits
      .map(
        (hit) => `
        <div class="kb-result">
          <div class="kb-result-head"><span>${escapeHtml(hit.filename || "文档")}${hit.chunk_index !== null && hit.chunk_index !== undefined ? ` · #${escapeHtml(hit.chunk_index)}` : ""}</span><span>${Number(hit.score || 0).toFixed(3)} · ${escapeHtml(hit.score_type || "vector")}</span></div>
          <p>${escapeHtml(hit.content || "")}</p>
        </div>`,
      )
      .join("");
  } catch (error) {
    els.kbQueryResults.innerHTML = `<div class="doc-empty">检索失败：${escapeHtml(getErrorMessage(error))}</div>`;
    toast(`检索失败：${getErrorMessage(error)}`, "error");
  }
}

/* ---------------------------- Workspace / settings ------------------------ */

async function loadProjects() {
  try {
    state.projects = await requestJson("/api/projects");
    if (state.projectId && !state.projects.some((item) => item.id === state.projectId)) state.projectId = "";
    const options = [`<option value="">全部项目</option>`]
      .concat(state.projects.map((project) => `<option value="${escapeHtml(project.id)}">${escapeHtml(project.name)} (${project.conversation_count})</option>`))
      .join("");
    els.projectSelect.innerHTML = options;
    els.projectSelect.value = state.projectId;
    els.projectDeleteBtn.disabled = !state.projectId;
    updateProjectLabel();
  } catch (error) {
    toast(`读取项目失败：${getErrorMessage(error)}`, "error");
  }
}

function updateProjectLabel() {
  const project = state.projects.find((item) => item.id === state.projectId);
  els.projectLabel.textContent = project ? project.name : "未选择项目";
  els.projectInstructions.disabled = !project;
  els.projectInstructions.value = project?.instructions || "";
}

async function createProject() {
  const name = window.prompt("新建项目名称", "");
  if (name === null || !name.trim()) return;
  try {
    const project = await requestJson("/api/projects", {
      method: "POST",
      body: { name: name.trim(), instructions: "" },
    });
    state.projectId = project.id;
    await loadProjects();
    await loadConversations();
    toast(`项目「${project.name}」已创建，可点击「对话设置」填写项目指令`, "success");
  } catch (error) {
    toast(`创建项目失败：${getErrorMessage(error)}`, "error");
  }
}

async function deleteCurrentProject() {
  if (!state.projectId) return;
  const project = state.projects.find((item) => item.id === state.projectId);
  if (!window.confirm(`删除项目「${project?.name || ""}」？项目内对话会保留并移出项目。`)) return;
  try {
    await requestJson(`/api/projects/${state.projectId}`, { method: "DELETE" });
    state.projectId = "";
    await Promise.all([loadProjects(), loadConversations(), loadMemories()]);
    toast("项目已删除，相关对话已保留", "success");
  } catch (error) {
    toast(`删除项目失败：${getErrorMessage(error)}`, "error");
  }
}

function handleProjectChange() {
  state.projectId = els.projectSelect.value || "";
  els.projectDeleteBtn.disabled = !state.projectId;
  updateProjectLabel();
  loadConversations();
}

async function loadPreferences() {
  try {
    state.preferences = await requestJson("/api/workspace/preferences");
  } catch (error) {
    toast(`读取工作区偏好失败：${getErrorMessage(error)}`, "error");
  }
}

function renderMemories() {
  if (!state.memories.length) {
    els.memoryList.innerHTML = `<div class="doc-empty">还没有长期记忆。你可以在这里手动添加，或直接告诉助手“请记住……”让它调用记忆工具。</div>`;
    return;
  }
  els.memoryList.innerHTML = state.memories
    .map(
      (memory) => `
      <div class="memory-item" data-id="${escapeHtml(memory.id)}">
        <span class="memory-category">${escapeHtml(memory.category || "preference")}</span>
        <span class="memory-content">${escapeHtml(memory.content)}</span>
        <button class="doc-action danger" type="button" data-action="delete-memory" title="删除记忆">✕</button>
      </div>`,
    )
    .join("");
}

async function loadMemories() {
  try {
    state.memories = await requestJson("/api/memories");
    renderMemories();
  } catch (error) {
    toast(`读取记忆失败：${getErrorMessage(error)}`, "error");
  }
}

async function addMemory(event) {
  event.preventDefault();
  const content = els.memoryInput.value.trim();
  if (!content) return;
  try {
    await requestJson("/api/memories", {
      method: "POST",
      body: { content, category: "preference" },
    });
    els.memoryInput.value = "";
    await loadMemories();
    toast("已保存长期记忆", "success");
  } catch (error) {
    toast(`保存记忆失败：${getErrorMessage(error)}`, "error");
  }
}

async function deleteMemory(memoryId) {
  try {
    await requestJson(`/api/memories/${memoryId}`, { method: "DELETE" });
    await loadMemories();
  } catch (error) {
    toast(`删除记忆失败：${getErrorMessage(error)}`, "error");
  }
}

async function openSettings() {
  state.modalOpen = true;
  els.settingsModal.classList.remove("hidden");
  els.settingsModal.setAttribute("aria-hidden", "false");
  if (!state.preferences) await loadPreferences();
  await loadMemories();
  const conversation = state.activeConversation;
  els.systemPrompt.value = conversation?.system_prompt || state.draftSystemPrompt || "";
  const temperature = conversation?.temperature ?? state.draftTemperature ?? 0.7;
  els.temperature.value = String(Math.max(0, Math.min(1.5, Number(temperature))));
  els.temperatureOutput.textContent = Number(els.temperature.value).toFixed(1);
  els.globalInstructions.value = state.preferences?.custom_instructions || "";
  els.memoryEnabled.checked = state.preferences?.memory_enabled !== false;
  updateProjectLabel();
  updateModelUi();
}

function closeSettings() {
  state.modalOpen = false;
  els.settingsModal.classList.add("hidden");
  els.settingsModal.setAttribute("aria-hidden", "true");
}

async function saveSettings(event) {
  event.preventDefault();
  const temperature = Number(els.temperature.value);
  const systemPrompt = els.systemPrompt.value.trim();
  const globalInstructions = els.globalInstructions.value.trim();
  const memoryEnabled = els.memoryEnabled.checked;
  const project = state.projects.find((item) => item.id === state.projectId);
  const projectInstructions = project ? els.projectInstructions.value.trim() : "";
  try {
    const tasks = [
      requestJson("/api/workspace/preferences", {
        method: "PATCH",
        body: { custom_instructions: globalInstructions, memory_enabled: memoryEnabled },
      }),
    ];
    if (project) {
      tasks.push(
        requestJson(`/api/projects/${project.id}`, {
          method: "PATCH",
          body: { instructions: projectInstructions },
        }),
      );
    }
    if (state.activeId) {
      tasks.push(
        requestJson(`/api/conversations/${state.activeId}`, {
          method: "PATCH",
          body: { system_prompt: systemPrompt || null, temperature },
        }),
      );
      state.activeConversation = {
        ...state.activeConversation,
        system_prompt: systemPrompt || null,
        temperature,
      };
    } else {
      state.draftSystemPrompt = systemPrompt || null;
      state.draftTemperature = temperature;
    }
    const results = await Promise.all(tasks);
    state.preferences = results[0];
    if (project) project.instructions = projectInstructions;
    closeSettings();
    toast("对话设置与工作区偏好已保存", "success");
  } catch (error) {
    toast(`保存设置失败：${getErrorMessage(error)}`, "error");
  }
}

/* ---------------------------------- Health -------------------------------- */

async function loadHealth() {
  try {
    state.health = await requestJson("/api/health");
    const ok = state.health.status === "ok";
    els.healthDot.className = `health-dot ${ok ? "ok" : "degraded"}`;
    els.healthText.textContent = ok ? "全部服务在线" : "部分服务异常";
    const details = Object.entries(state.health.components || {})
      .map(([name, component]) => `${name}: ${component.ok ? "ok" : component.detail}`)
      .join("\n");
    els.healthPill.title = details;
    renderKbBanner();
  } catch (error) {
    els.healthDot.className = "health-dot degraded";
    els.healthText.textContent = "无法连接后端";
    els.healthPill.title = getErrorMessage(error);
  }
}

/* ---------------------------------- Events -------------------------------- */

function bindEvents() {
  $("theme-toggle").addEventListener("click", toggleTheme);
  $("new-chat-btn").addEventListener("click", newChat);
  $("menu-btn").addEventListener("click", openSidebar);
  $("sidebar-close").addEventListener("click", closeSidebar);
  els.sidebarOverlay.addEventListener("click", closeSidebar);
  $("refresh-conversations").addEventListener("click", loadConversations);
  els.conversationSearch.addEventListener("input", scheduleConversationSearch);
  $("refresh-models").addEventListener("click", () => loadModels(true));
  els.modelSelect.addEventListener("change", handleModelChange);
  els.kbToggle.addEventListener("click", async () => {
    state.kbEnabled = !state.kbEnabled;
    updateToggles();
    await persistConversationToggle();
  });
  els.toolsToggle.addEventListener("click", async () => {
    state.toolsEnabled = !state.toolsEnabled;
    updateToggles();
    await persistConversationToggle();
  });
  els.composer.addEventListener("submit", (event) => {
    event.preventDefault();
    sendMessage();
  });
  els.promptInput.addEventListener("input", autoResizeInput);
  els.promptInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  });
  els.stopBtn.addEventListener("click", stopStreaming);
  document.querySelectorAll(".suggestion-card").forEach((button) => {
    button.addEventListener("click", () => sendMessage(button.dataset.prompt || ""));
  });

  els.messages.addEventListener("click", async (event) => {
    const copyCode = event.target.closest(".copy-code");
    if (copyCode) {
      const code = copyCode.closest(".code-block")?.querySelector("code")?.textContent || "";
      try {
        await navigator.clipboard.writeText(code);
        copyCode.textContent = "已复制";
        window.setTimeout(() => (copyCode.textContent = "复制"), 1200);
      } catch {
        toast("复制失败，请手动选择代码", "error");
      }
      return;
    }
    const action = event.target.closest(".msg-action")?.dataset.action;
    if (!action) return;
    const article = event.target.closest(".message");
    const message = state.messages.find((item) => item.id === article?.dataset.id);
    if (!message) return;
    if (action === "copy") {
      try {
        await navigator.clipboard.writeText(message.content || "");
        toast("已复制消息内容", "success");
      } catch {
        toast("复制失败", "error");
      }
    } else if (action === "regenerate") {
      regenerateLast();
    } else if (action === "edit") {
      const edited = window.prompt("编辑消息后重新发送", message.content);
      if (edited !== null && edited.trim() && edited.trim() !== message.content) {
        editAndResend(message.id, edited.trim());
      }
    }
  });

  els.conversationList.addEventListener("click", (event) => {
    const item = event.target.closest(".conversation-item");
    if (!item) return;
    const actionButton = event.target.closest(".conv-action");
    if (actionButton) {
      const row = state.conversations.find((entry) => entry.id === item.dataset.id);
      if (actionButton.dataset.action === "rename") renameConversation(item.dataset.id, row?.title);
      if (actionButton.dataset.action === "archive") archiveConversation(item.dataset.id);
      if (actionButton.dataset.action === "delete") deleteConversation(item.dataset.id);
      return;
    }
    openConversation(item.dataset.id);
  });
  els.conversationList.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      const item = event.target.closest(".conversation-item");
      if (item) openConversation(item.dataset.id);
    }
  });

  $("open-kb-btn").addEventListener("click", openKbDrawer);
  document.querySelectorAll('[data-close="kb"]').forEach((element) => element.addEventListener("click", closeKbDrawer));
  $("refresh-docs").addEventListener("click", () => Promise.all([loadDocuments(), loadKbStats()]));
  const uploadTrigger = $("upload-trigger");
  uploadTrigger.addEventListener("click", () => els.fileInput.click());
  els.fileInput.addEventListener("change", () => {
    uploadFiles(els.fileInput.files);
    els.fileInput.value = "";
  });
  els.uploadZone.addEventListener("click", () => els.fileInput.click());
  els.uploadZone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      els.fileInput.click();
    }
  });
  for (const name of ["dragenter", "dragover"]) {
    els.uploadZone.addEventListener(name, (event) => {
      event.preventDefault();
      els.uploadZone.classList.add("dragover");
    });
  }
  for (const name of ["dragleave", "drop"]) {
    els.uploadZone.addEventListener(name, (event) => {
      event.preventDefault();
      els.uploadZone.classList.remove("dragover");
    });
  }
  els.uploadZone.addEventListener("drop", (event) => uploadFiles(event.dataTransfer?.files));
  document.addEventListener("dragover", (event) => event.preventDefault());
  document.addEventListener("drop", (event) => {
    event.preventDefault();
    if (event.dataTransfer?.files?.length && !event.target.closest("#upload-zone")) uploadFiles(event.dataTransfer.files);
  });
  els.docList.addEventListener("click", (event) => {
    const button = event.target.closest(".doc-action");
    if (!button) return;
    const item = button.closest(".doc-item");
    const documentId = item?.dataset.id;
    if (!documentId) return;
    if (button.dataset.action === "delete") deleteDocument(documentId);
    else if (button.dataset.action === "reindex") reindexDocument(documentId);
    else if (button.dataset.action === "download") {
      const anchor = document.createElement("a");
      anchor.href = `/api/knowledge/documents/${encodeURIComponent(documentId)}/download`;
      anchor.download = "";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
    }
  });
  els.kbQueryForm.addEventListener("submit", queryKnowledge);

  $("open-settings-btn").addEventListener("click", openSettings);
  $("chat-settings-btn").addEventListener("click", openSettings);
  document.querySelectorAll('[data-close="settings"]').forEach((element) => element.addEventListener("click", closeSettings));
  els.settingsForm.addEventListener("submit", saveSettings);
  els.temperature.addEventListener("input", () => {
    els.temperatureOutput.textContent = Number(els.temperature.value).toFixed(1);
  });
  els.memoryForm.addEventListener("submit", addMemory);
  els.memoryList.addEventListener("click", (event) => {
    const button = event.target.closest('[data-action="delete-memory"]');
    if (button) deleteMemory(button.closest(".memory-item")?.dataset.id);
  });
  els.projectSelect.addEventListener("change", handleProjectChange);
  els.projectCreateBtn.addEventListener("click", createProject);
  els.projectDeleteBtn.addEventListener("click", deleteCurrentProject);
  els.exportBtn.addEventListener("click", exportActiveConversation);

  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      newChat();
    }
    if (event.key === "Escape") {
      closeSidebar();
      closeKbDrawer();
      closeSettings();
    }
  });
}

/* ----------------------------------- Init --------------------------------- */

async function init() {
  initTheme();
  bindEvents();
  updateComposerState();
  updateToggles();
  els.modelSelect.disabled = true;
  els.modelSelect.innerHTML = `<option value="">正在加载配置…</option>`;
  try {
    state.config = await requestJson("/api/config");
    state.kbEnabled = state.config.default_use_knowledge_base !== false;
    state.toolsEnabled = true;
    updateToggles();
    showConfigWarning();
  } catch (error) {
    showConfigWarning();
    toast(`读取应用配置失败：${getErrorMessage(error)}`, "error");
  }
  await Promise.allSettled([
    loadProjects(),
    loadPreferences(),
    loadConversations(),
    loadModels(false),
    loadHealth(),
  ]);
  if (state.selectedModel) els.modelSelect.value = state.selectedModel;
  updateModelUi();
  updateComposerState();
  renderMessages();
  state.healthTimer = window.setInterval(loadHealth, 30_000);
  els.promptInput.focus();
}

init();
