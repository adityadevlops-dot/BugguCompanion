function getScreenRect(el) {
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const chromeLeft = window.screenX + (window.outerWidth - window.innerWidth) / 2;
  const chromeTop = window.screenY + (window.outerHeight - window.innerHeight);
  return {
    x: Math.round((chromeLeft + r.left + r.width / 2) * dpr),
    y: Math.round((chromeTop + r.top + r.height / 2) * dpr),
    width: Math.round(r.width * dpr),
    height: Math.round(r.height * dpr),
  };
}

function getVideo() {
  return document.querySelector("video");
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  const { cmd, params = {} } = msg || {};

  if (cmd === "get_state") {
    const v = getVideo();
    const adShowing = Boolean(document.querySelector(".html5-video-player.ad-showing"));
    return sendResponse({
      ok: true,
      title: String(document.title || "").slice(0, 200),
      url: String(location.href || "").slice(0, 300),
      currentTime: v ? Number(v.currentTime.toFixed(2)) : 0,
      paused: v ? Boolean(v.paused) : true,
      playbackRate: v ? Number(v.playbackRate) : 1,
      ad_showing: adShowing,
    });
  }

  if (cmd === "play") {
    const v = getVideo();
    if (!v) return sendResponse({ ok: false, error: "No <video> element found." });
    v.play()
      .then(() => sendResponse({ ok: true, paused: v.paused }))
      .catch((err) =>
        sendResponse({
          ok: false,
          autoplay_blocked: true,
          error: String(err && err.name ? err.name : err),
          rect: getScreenRect(v),
        })
      );
    return true;
  }

  if (cmd === "pause") {
    const v = getVideo();
    if (!v) return sendResponse({ ok: false, error: "No <video> element found." });
    v.pause();
    return sendResponse({ ok: true, paused: v.paused });
  }

  if (cmd === "seek") {
    const v = getVideo();
    if (!v) return sendResponse({ ok: false, error: "No <video> element found." });
    if (typeof params.seconds === "number") {
      v.currentTime = Math.max(0, v.currentTime + params.seconds);
    }
    return sendResponse({ ok: true, currentTime: Number(v.currentTime.toFixed(2)) });
  }

  if (cmd === "set_speed") {
    const v = getVideo();
    if (!v) return sendResponse({ ok: false, error: "No <video> element found." });
    const spd = Math.max(0.25, Math.min(4.0, Number(params.speed) || 1.0));
    v.playbackRate = spd;
    return sendResponse({ ok: true, playbackRate: v.playbackRate });
  }

  if (cmd === "skip_ad") {
    const btn = document.querySelector(".ytp-skip-ad-button, .ytp-ad-skip-button-modern, .ytp-ad-skip-button");
    if (!btn) return sendResponse({ ok: false, error: "Skip ad button not present." });
    btn.click();
    return sendResponse({ ok: true, skipped: true });
  }

  if (cmd === "click_first_result") {
    const ytSelectors = [
      "ytd-video-renderer a#video-title",
      "ytd-rich-item-renderer a#video-title-link",
      "ytd-compact-video-renderer a#video-title",
    ];
    const spSelectors = [
      'button[data-testid="play-button"]',
      'div[data-testid="tracklist-row"] button',
    ];
    const selectors = location.hostname.includes("spotify") ? spSelectors : ytSelectors;
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el) {
        el.click();
        return sendResponse({ ok: true, selector: sel, text: String(el.innerText || "").slice(0, 120) });
      }
    }
    return sendResponse({ ok: false, error: "No matching first result selector found." });
  }

  if (cmd === "get_element_screen_rect") {
    const sel = String(params.selector || "");
    const el = sel ? document.querySelector(sel) : null;
    if (!el) return sendResponse({ ok: false, error: "Element not found." });
    return sendResponse({ ok: true, rect: getScreenRect(el) });
  }

  return sendResponse({ ok: false, error: `Unknown command: ${cmd}` });
});
