async function refreshPermStatus() {
  const el = document.getElementById("permStatus");
  try {
    const has = await chrome.permissions.contains({ permissions: ["tabs"] });
    el.textContent = has
      ? "Optional 'tabs' permission: GRANTED (active only during Study Mode)."
      : "Optional 'tabs' permission: NOT granted (click button above to enable).";
    el.style.color = has ? "#059669" : "#b45309";
  } catch (err) {
    el.textContent = "Permission check error: " + String(err);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  const data = await chrome.storage.local.get(["bridgeToken", "bridgePort"]);
  document.getElementById("token").value = data.bridgeToken || "";
  document.getElementById("port").value = data.bridgePort || 8765;

  document.getElementById("save").addEventListener("click", async () => {
    const bridgeToken = document.getElementById("token").value.trim();
    const bridgePort = Number(document.getElementById("port").value) || 8765;
    await chrome.storage.local.set({ bridgeToken, bridgePort });
    document.getElementById("status").textContent = "Saved! Bridge reconnecting...";
  });

  document.getElementById("grantTabs").addEventListener("click", async () => {
    try {
      const granted = await chrome.permissions.request({ permissions: ["tabs"] });
      document.getElementById("permStatus").textContent = granted
        ? "Optional 'tabs' permission GRANTED!"
        : "Permission request declined by user.";
      await refreshPermStatus();
    } catch (err) {
      document.getElementById("permStatus").textContent = "Error: " + String(err);
    }
  });

  await refreshPermStatus();
});
