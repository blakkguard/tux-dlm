const DOWNLOAD_FILE = /\.(?:7z|bz2|cab|deb|dmg|exe|flac|gz|img|iso|m4v|mkv|mov|mp3|mp4|msi|ogg|pkg|rar|rpm|tar|tgz|xz|zip)(?:$|[?#])/i;

document.addEventListener("click", (event) => {
  if (!event.isTrusted || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const link = event.composedPath().find((node) => node instanceof HTMLAnchorElement);
  const url = link?.href || "";
  if (!url) return;
  const isMagnet = /^magnet:/i.test(url);
  const isDownload = Boolean(link.hasAttribute("download")) || DOWNLOAD_FILE.test(url);
  if (!isMagnet && !isDownload) return;

  event.preventDefault();
  event.stopImmediatePropagation();
  const handoff = browser.runtime.sendMessage({
    type: "tux-dlm-download-click",
    url,
    referrer: window.location.href,
  });
  const timeout = new Promise((resolve) => {
    setTimeout(() => resolve({ accepted: false, timedOut: true }), 12000);
  });
  Promise.race([handoff, timeout]).then((result) => {
    if (!result?.accepted) {
      console.error("Tuxedo Download Manager: handoff failed; Firefox will handle this download", url);
      window.location.assign(url);
    }
  }).catch((error) => {
    console.error("Tuxedo Download Manager: could not contact the extension background", error);
    window.location.assign(url);
  });
}, true);
