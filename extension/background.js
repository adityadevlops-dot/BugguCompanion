const DEFAULT_PORT = 8765;
let ws = null;
let backoffMs = 1000;
let pingTimer = null;
let studyActive = false;

async function getConfig() {
  const data = await chrome.storage.local.get(["bridgeToken", "bridgePort"]);
  return {
    token: (data.bridgeToken || "").trim(),
    port: Number(data.bridgePort) || DEFAULT_PORT,
  };
}

function stopPing() {
  if (pingTimer) {
    clearInterval(pingTimer);
    pingTimer = null;
  }
}

async function hasTabsPermission() {
  try {
    return await chrome.permissions.contains({ permissions: ["tabs"] });
  } catch (_) {
    return false;
  }
}

function extractSafeTabPayload(tab) {
  if (!tab || !tab.url) return null;
  let parsed;
  try {
    parsed = new URL(tab.url);
  } catch (_) {
    return null;
  }
  if (!/^https?:$/i.test(parsed.protocol)) return null;

  const domain = parsed.hostname.toLowerCase().replace(/^www\./, "");
  const path = parsed.pathname || "/";
  const isShorts = domain.includes("youtube.com") && path.startsWith("/shorts/");

  let videoId = "";
  if (domain.includes("youtube.com")) {
    if (path === "/watch") {
      videoId = parsed.searchParams.get("v") || "";
    } else if (isShorts) {
      videoId = path.split("/")[2] || "";
    }
  } else if (domain === "youtu.be") {
    videoId = path.replace(/^\//, "").split("/")[0] || "";
  }

  let category = "page";
  if (isShorts) category = "shorts";
  else if (videoId) category = "watch";
  else if (path.startsWith("/@") || path.startsWith("/channel/")) category = "channel";
  else if (path === "/" || path.startsWith("/feed")) category = "feed";

  // Privacy: never include query string or full URL
  return {
    type: "tab_event",
    domain,
    category,
    videoId,
    isShorts,
    audible: Boolean(tab.audible),
  };
}

async function emitTabSignal(tabId) {
  if (!studyActive || !ws || ws.readyState !== WebSocket.OPEN) return;
  try {
    const canRead = await hasTabsPermission();
    const tab = await chrome.tabs.get(tabId);
    if (!tab || !tab.active) return;
    if (!canRead && !tab.url) return;
    const payload = extractSafeTabPayload(tab);
    if (payload) {
      ws.send(JSON.stringify(payload));
    }
  } catch (_) {}
}

chrome.tabs.onActivated.addListener((info) => {
  if (studyActive && info && info.tabId) emitTabSignal(info.tabId);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (!studyActive) return;
  if (changeInfo.url || changeInfo.title || changeInfo.audible !== undefined) {
    if (tab && tab.active) emitTabSignal(tabId);
  }
});

if (chrome.webNavigation && chrome.webNavigation.onHistoryStateUpdated) {
  chrome.webNavigation.onHistoryStateUpdated.addListener((details) => {
    if (studyActive && details && details.frameId === 0 && details.tabId) {
      emitTabSignal(details.tabId);
    }
  });
}

chrome.windows.onFocusChanged.addListener(async (windowId) => {
  if (!studyActive || windowId === chrome.windows.WINDOW_ID_NONE) return;
  try {
    const [tab] = await chrome.tabs.query({ active: true, windowId });
    if (tab && tab.id) emitTabSignal(tab.id);
  } catch (_) {}
});

async function findTargetTab(siteHint) {
  const patterns =
    siteHint === "spotify"
      ? ["https://open.spotify.com/*"]
      : siteHint === "youtube"
      ? ["https://www.youtube.com/*"]
      : ["https://www.youtube.com/*", "https://open.spotify.com/*"];

  const tabs = await chrome.tabs.query({ url: patterns });
  if (!tabs.length) return null;
  return tabs.find((t) => t.active && t.audible) || tabs.find((t) => t.audible) || tabs.find((t) => t.active) || tabs[0];
}

async function handleBridgeCommand(msg) {
  const { id, cmd, params = {} } = msg;
  const reply = (ok, result = null, error = "") => {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ id, ok, result, error }));
    }
  };

  try {
    if (cmd === "set_study_active") {
      studyActive = Boolean(params.study_active);
      return reply(true, { study_active: studyActive });
    }
    const tab = await findTargetTab(params.site || "");
    if (!tab) {
      return reply(false, null, "No matching YouTube or Spotify tab/PWA open.");
    }
    if (cmd === "navigate") {
      if (!params.url || !/^https:\/\/(www\.youtube\.com|open\.spotify\.com)\//i.test(params.url)) {
        return reply(false, null, "Blocked navigation URL outside allowlist.");
      }
      await chrome.tabs.update(tab.id, { url: params.url });
      return reply(true, { navigated: params.url, tabId: tab.id });
    }
    const res = await chrome.tabs.sendMessage(tab.id, { cmd, params });
    return reply(Boolean(res && res.ok !== false), res, res && res.error ? res.error : "");
  } catch (err) {
    return reply(false, null, String(err));
  }
}

async function connectBridge() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const { token, port } = await getConfig();
  if (!token) {
    return;
  }

  try {
    ws = new WebSocket(`ws://127.0.0.1:${port}`);
  } catch (err) {
    scheduleReconnect();
    return;
  }

  ws.onopen = () => {
    backoffMs = 1000;
    ws.send(JSON.stringify({ type: "auth", token }));
    stopPing();
    pingTimer = setInterval(() => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "ping" }));
      }
    }, 20000);
  };

  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "pong" || msg.type === "auth_ok") return;
      if (msg.type === "study_state") {
        studyActive = Boolean(msg.study_active);
        return;
      }
      if (msg.cmd) handleBridgeCommand(msg);
    } catch (_) {}
  };

  ws.onclose = () => {
    stopPing();
    ws = null;
    scheduleReconnect();
  };

  ws.onerror = () => {
    try {
      ws.close();
    } catch (_) {}
  };
}

function scheduleReconnect() {
  const delay = backoffMs;
  backoffMs = Math.min(15000, backoffMs * 2);
  setTimeout(connectBridge, delay);
}

chrome.alarms.create("bugguKeepalive", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "bugguKeepalive") connectBridge();
});
chrome.storage.onChanged.addListener(() => {
  if (ws) {
    try { ws.close(); } catch (_) {}
  }
  connectBridge();
});

connectBridge();
