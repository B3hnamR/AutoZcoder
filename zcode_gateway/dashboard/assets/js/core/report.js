// Open an authenticated HTML report in a real tab.
//
// window.open() after an awaited fetch is treated as a popup and blocked by
// Chrome/Edge. Opening the blank tab synchronously (inside the click handler)
// keeps the user gesture, then we replace its location with the fetched blob.

import { getKey } from "./api.js";

export async function openReport(url, { signal } = {}) {
  const tab = window.open("", "_blank");
  if (!tab) {
    throw new Error("Popup blocked — allow popups for this page, then retry");
  }
  try {
    tab.document.write(
      "<!doctype html><meta charset='utf-8'><title>Loading report…</title>"
      + "<body style='margin:0;display:grid;place-items:center;height:100vh;"
      + "font:14px system-ui;background:#0b0d11;color:#aab'>Loading report…</body>");
    tab.document.close();
    const response = await fetch(url, {
      headers: { Authorization: "Bearer " + getKey() },
      signal,
    });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const blob = new Blob([await response.text()], { type: "text/html" });
    const objectUrl = URL.createObjectURL(blob);
    tab.location.replace(objectUrl);
    setTimeout(() => URL.revokeObjectURL(objectUrl), 120000);
  } catch (error) {
    try { tab.close(); } catch (_) { /* already gone */ }
    throw error;
  }
}
