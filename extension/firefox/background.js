const APP_URL = "http://127.0.0.1:56900/";
const sentDownloadIds = new Set();
let lastReportedTabUrl = "";

async function appIsOnline() {
  try {
    const response = await fetch(APP_URL, { method: "GET", cache: "no-store" });
    return response.ok;
  } catch (_error) {
    return false;
  }
}

async function cookiesFor(url) {
  try {
    const cookies = await browser.cookies.getAll({ url });
    return cookies.map((cookie) => `${cookie.name}=${cookie.value}`).join("; ");
  } catch (_error) {
    return "";
  }
}

async function sendToApp(payload) {
  try {
    const response = await fetch(APP_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    return response.ok;
  } catch (error) {
    console.error("Tuxedo Download Manager: could not reach the running app bridge", error);
    return false;
  }
}

async function sendToNativeHost(payload) {
  try {
    const response = await browser.runtime.sendNativeMessage("org.tuxdlm.native_host", payload);
    if (response?.accepted !== true) {
      console.error("Tuxedo Download Manager: native host did not accept the request", response);
      return false;
    }
    return true;
  } catch (error) {
    console.error("Tuxedo Download Manager: Firefox could not start the native messaging host", error);
    return false;
  }
}

async function reportActiveTab(windowId = null) {
  try {
    const query = { active: true };
    if (windowId !== null && windowId !== browser.windows.WINDOW_ID_NONE) {
      query.windowId = windowId;
    } else {
      query.lastFocusedWindow = true;
    }
    const [tab] = await browser.tabs.query(query);
    const url = tab?.url || "";
    if (!/^https?:/i.test(url) || url === lastReportedTabUrl) return;
    const payload = { type: "active_tab", url };
    let accepted = false;
    if (await appIsOnline()) {
      accepted = await sendToApp(payload);
    } else {
      accepted = await sendToNativeHost(payload);
    }
    if (accepted) lastReportedTabUrl = url;
  } catch (error) {
    console.error("Tuxedo Download Manager: could not read the active Firefox tab", error);
  }
}

browser.tabs.onActivated.addListener(({ windowId }) => reportActiveTab(windowId));
browser.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (tab.active && (changeInfo.url || changeInfo.status === "complete")) {
    return reportActiveTab(tab.windowId);
  }
  return undefined;
});
browser.windows.onFocusChanged.addListener((windowId) => {
  // When focus moves from Firefox to Tux DLM, Firefox reports WINDOW_ID_NONE.
  // Query the last-focused browser window so the app receives the tab URL
  // immediately before its Media Downloader action is used.
  return reportActiveTab(
    windowId === browser.windows.WINDOW_ID_NONE ? null : windowId,
  );
});
browser.runtime.onStartup.addListener(() => reportActiveTab());

async function handoff(url, { action = "download", filename = "", referrer = "" } = {}) {
  if (!url || !/^(https?|ftp|magnet):/i.test(url)) return false;
  const cookies = /^https?:/i.test(url) ? await cookiesFor(url) : "";
  const payload = { url, action, filename, referrer, cookies, userAgent: navigator.userAgent };
  if (await appIsOnline() && await sendToApp(payload)) return true;
  return sendToNativeHost(payload);
}

browser.runtime.onInstalled.addListener(() => {
  return browser.menus.removeAll().then(() => {
    browser.menus.create({ id: "tux-dlm-download-link", title: "Download link with Tuxedo Download Manager", contexts: ["link", "image", "video", "audio"] });
    browser.menus.create({ id: "tux-dlm-download-page", title: "Download page with Tuxedo Download Manager", contexts: ["page"] });
    browser.menus.create({ id: "tux-dlm-media-page", title: "Analyze media with Tuxedo Download Manager", contexts: ["page", "video", "audio"] });
    return reportActiveTab();
  });
});

browser.menus.onClicked.addListener(async (info, tab) => {
  const pageUrl = (tab && tab.url) || info.pageUrl || "";
  if (info.menuItemId === "tux-dlm-download-link") {
    await handoff(info.linkUrl || info.srcUrl || pageUrl, { referrer: pageUrl });
  } else if (info.menuItemId === "tux-dlm-download-page") {
    await handoff(pageUrl, { referrer: pageUrl });
  } else if (info.menuItemId === "tux-dlm-media-page") {
    await handoff(info.srcUrl || pageUrl, { action: "media", referrer: pageUrl });
  }
});

browser.runtime.onMessage.addListener(async (message, sender) => {
  if (message?.type !== "tux-dlm-download-click" || !/^(https?|ftp|magnet):/i.test(message.url || "")) return undefined;
  return {
    accepted: await handoff(message.url, {
      referrer: message.referrer || (sender.tab && sender.tab.url) || "",
    }),
  };
});

browser.downloads.onCreated.addListener(async (item) => {
  if (!item || sentDownloadIds.has(item.id) || !/^(https?|ftp):/i.test(item.url || "")) return;
  sentDownloadIds.add(item.id);
  let paused = false;
  try {
    await browser.downloads.pause(item.id);
    paused = true;
  } catch (_error) {
    // If the transfer finished immediately, the handoff can still succeed.
  }
  const accepted = await handoff(item.url, {
    filename: item.filename ? item.filename.split(/[\\/]/).pop() : "",
    referrer: item.referrer || "",
  });
  if (accepted) {
    try {
      await browser.downloads.cancel(item.id);
    } catch (_error) {
      // A small file can finish before the browser receives the cancel request.
    }
  } else {
    sentDownloadIds.delete(item.id);
    if (paused) {
      try { await browser.downloads.resume(item.id); } catch (_error) {}
    }
  }
});
