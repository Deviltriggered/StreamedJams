const streamedjams = "http://127.0.0.1:8765/";
const title = "Open page in StreamedJams";
const targets = ["http://*/*", "https://*/*"];

function destination(address) {
  const source = new URL(address);
  if (!["http:", "https:"].includes(source.protocol) || source.username || source.password ||
      source.href.length > 8192 || ["localhost", "[::1]"].includes(source.hostname) ||
      /^127\.(?:\d+\.){2}\d+$/.test(source.hostname)) {
    throw new Error("Select a public HTTP or HTTPS link.");
  }
  const page = new URL(streamedjams);
  page.hash = new URLSearchParams({source: source.href}).toString();
  return page.href;
}

async function openSource(address, tab) {
  const state = Number.isInteger(tab?.id) ? {tabId: tab.id} : null;
  try {
    await chrome.tabs.create({url: destination(address)});
    if (state) {
      await chrome.action.setBadgeText({...state, text: ""});
      await chrome.action.setTitle({...state, title});
    }
  } catch {
    if (state) {
      await chrome.action.setBadgeText({...state, text: "!"});
      await chrome.action.setTitle({...state, title: "A public HTTP or HTTPS link is required"});
    }
  }
}

chrome.runtime.onInstalled.addListener(async () => {
  await chrome.contextMenus.removeAll();
  chrome.contextMenus.create({
    id: "streamedjams-link", title: "Open link in StreamedJams",
    contexts: ["link"], targetUrlPatterns: targets
  });
  chrome.contextMenus.create({
    id: "streamedjams-media", title: "Open media in StreamedJams",
    contexts: ["image", "video", "audio"], targetUrlPatterns: targets
  });
});

chrome.action.onClicked.addListener((tab) => openSource(tab.url, tab));
chrome.contextMenus.onClicked.addListener((event, tab) => {
  if (event.menuItemId === "streamedjams-link") return openSource(event.linkUrl, tab);
  if (event.menuItemId === "streamedjams-media") return openSource(event.srcUrl, tab);
});
