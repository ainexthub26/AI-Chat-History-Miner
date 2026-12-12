"use strict";

const byId = (id) => document.getElementById(id);
const notice = byId("notice");
const searchForm = byId("search-form");
const searchStatus = byId("search-status");
const results = byId("results");
const fileInput = byId("export-file");
const dropZone = byId("drop-zone");
const selectedFile = byId("selected-file");
const importButton = byId("import-button");
const importStatus = byId("import-status");
const importResult = byId("import-result");
const quitButton = byId("quit");
const sessionKey = "history-miner-token";
const launchToken = new URLSearchParams(location.hash.slice(1)).get("token");
const token = launchToken || sessionStorage.getItem(sessionKey);
if (launchToken) {
  sessionStorage.setItem(sessionKey, launchToken);
  history.replaceState(null, "", location.pathname);
}

let file;
let importing = false;
let searchRequest = 0;
let conversationRequest = 0;

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function showView(view, focus = true) {
  for (const name of ["search", "import", "conversation"]) {
    byId(`${name}-view`).hidden = view !== name;
  }
  for (const name of ["search", "import"]) {
    const nav = byId(`nav-${name}`);
    if (name === view || (name === "search" && view === "conversation")) {
      nav.setAttribute("aria-current", "page");
    } else {
      nav.removeAttribute("aria-current");
    }
  }
  if (view !== "conversation") conversationRequest++;
  if (view && focus) byId(`${view}-view`).querySelector("h1").focus();
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers: { ...options.headers, "X-HM-Token": token },
      mode: "same-origin",
    });
  } catch {
    throw new Error("Could not reach History Miner. If it has stopped, open it from its shortcut.");
  }
  if (!response.ok) throw new Error((await response.json()).error);
  return response;
}

function formatDate(value) {
  return value ? new Date(value).toLocaleString() : "Unknown date";
}

async function refreshDatabaseStatus() {
  const state = await (await api("/api/status")).json();
  byId("empty-database").hidden = state.has_database;
  searchForm.hidden = !state.has_database;
}

async function openConversation(hit) {
  const request = ++conversationRequest;
  const title = byId("conversation-title");
  const date = byId("conversation-date");
  const status = byId("conversation-status");
  const messages = byId("messages");
  const link = byId("open-chatgpt");
  title.textContent = "Conversation";
  date.textContent = "";
  status.textContent = "Loading conversation…";
  messages.replaceChildren();
  link.hidden = true;
  showView("conversation");
  try {
    const query = new URLSearchParams({ id: hit.id });
    const conversation = await (await api(`/api/conversation?${query}`)).json();
    if (request !== conversationRequest) return;
    title.textContent = conversation.title || "Untitled conversation";
    date.textContent = `Updated ${formatDate(conversation.updated)}`;
    status.textContent = conversation.messages.length ? "" : "No visible text messages on this branch.";
    for (const message of conversation.messages) {
      const article = element("article", "", "panel");
      article.append(
        element("h2", message.role === "user" ? "You" : "Assistant"),
        renderMarkdown(message.text),
      );
      messages.append(article);
    }
    if (hit.chatgpt_id) {
      link.href = `https://chatgpt.com/c/${hit.chatgpt_id}`;
      link.hidden = false;
    }
  } catch (error) {
    if (request === conversationRequest) status.textContent = error.message;
  }
}

searchForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = byId("query").value.trim();
  if (!query) return;
  const request = ++searchRequest;
  results.replaceChildren();
  searchStatus.textContent = "Searching…";
  try {
    const parameters = new URLSearchParams({ q: query });
    const data = await (await api(`/api/search?${parameters}`)).json();
    if (request !== searchRequest) return;
    searchStatus.textContent = data.results.length ? "" : "No matching conversations.";
    for (const hit of data.results) {
      const result = element("li", "", "panel");
      const button = element("button", hit.title || "Untitled conversation", "result-title");
      button.type = "button";
      button.addEventListener("click", () => openConversation(hit));
      const match = hit.match === "user-authored" ? "Your message" : "Assistant message";
      result.append(button, element("p", `${formatDate(hit.updated)} · Match in ${match}`, "result-meta muted"),
        element("p", hit.snippet, "snippet"));
      results.append(result);
    }
  } catch (error) {
    if (request === searchRequest) searchStatus.textContent = error.message;
  }
});

function sameFile(a, b) {
  return Boolean(a && b && a.name === b.name && a.size === b.size && a.lastModified === b.lastModified);
}

function chooseFile(candidate) {
  file = candidate && /\.zip$/i.test(candidate.name) ? candidate : undefined;
  // The file box already shows the name when it holds this file; show it here only after a drop it could not take.
  selectedFile.hidden = !file || sameFile(fileInput.files[0], file);
  selectedFile.textContent = file?.name || "";
  importButton.disabled = !file;
  importResult.hidden = true;
  importStatus.textContent = candidate && !file ? "Choose a ZIP file." : "";
}

fileInput.addEventListener("change", () => chooseFile(fileInput.files[0]));
dropZone.addEventListener("dragover", (event) => {
  event.preventDefault();
  if (!importing) dropZone.classList.add("dragging");
});
dropZone.addEventListener("dragleave", (event) => {
  if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove("dragging");
});
dropZone.addEventListener("drop", (event) => {
  event.preventDefault();
  dropZone.classList.remove("dragging");
  if (importing || !event.dataTransfer.files.length) return;
  try {
    fileInput.files = event.dataTransfer.files;
  } catch {
    fileInput.value = "";
  }
  chooseFile(event.dataTransfer.files[0]);
});

async function readImportProgress(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  let finished = false;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const lines = (pending + value).split("\n");
      pending = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.stage === "done") {
          finished = true;
          const passed = event.lines.at(-1) === "HM_UPDATE=PASS";
          importStatus.textContent = passed ? "Import complete. You can now search your history." : "Import did not complete successfully.";
        } else {
          importStatus.textContent = event.lines.at(-1);
        }
        importResult.textContent = event.stage === "done" ? event.lines.join("\n") : event.lines.slice(0, -1).join("\n");
        importResult.hidden = !importResult.textContent;
      }
    }
  } finally {
    reader.releaseLock();
  }
  if (!finished) throw new Error("The import ended without a final result.");
}

importButton.addEventListener("click", async () => {
  if (!file || importing) return;
  importing = importButton.disabled = fileInput.disabled = quitButton.disabled = true;
  importResult.hidden = true;
  importStatus.textContent = "Copying the ZIP into History Miner…";
  try {
    const response = await api("/api/import", {
      method: "POST", body: file, headers: { "Content-Type": "application/zip" },
    });
    await readImportProgress(response);
  } catch (error) {
    importStatus.textContent = error.message;
  } finally {
    importing = importButton.disabled = fileInput.disabled = quitButton.disabled = false;
  }
});

async function openSearch() {
  showView("search");
  try {
    await refreshDatabaseStatus();
  } catch (error) {
    searchStatus.textContent = error.message;
  }
}

byId("nav-search").addEventListener("click", openSearch);
byId("back").addEventListener("click", openSearch);
byId("nav-import").addEventListener("click", () => showView("import"));
byId("first-import").addEventListener("click", () => showView("import"));

quitButton.addEventListener("click", async () => {
  quitButton.disabled = true;
  notice.hidden = true;
  try {
    await api("/api/quit", { method: "POST" });
    sessionStorage.removeItem(sessionKey);
    byId("nav-search").disabled = byId("nav-import").disabled = true;
    showView(null);
    notice.textContent = "History Miner has stopped. You can close this tab.";
  } catch (error) {
    quitButton.disabled = false;
    notice.textContent = error.message;
  }
  notice.hidden = false;
});

async function start() {
  try {
    if (!token) throw new Error("Open History Miner from its shortcut to start a session.");
    await refreshDatabaseStatus();
    byId("nav-search").disabled = byId("nav-import").disabled = quitButton.disabled = false;
    showView("search", false);
  } catch (error) {
    notice.textContent = error.message;
    notice.hidden = false;
  }
}

start();
