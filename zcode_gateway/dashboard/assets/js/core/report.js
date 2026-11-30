// Open a report in the real default browser.
//
// The dashboard can run inside WebView2, which hands blob: URLs to the OS
// ("Get an app to open this 'blob' link"). We instead ask the local gateway
// for a short-lived http URL and let the server call webbrowser.open(), so
// Chrome/Edge/Firefox is used directly. If that fails, a normal tab is the
// fallback — still a real URL, never a blob.

import { api } from "./api.js";

export async function openReport(name, { signal } = {}) {
  const opened = await api.post(
    "/admin/dash/reports/open/" + encodeURIComponent(name), {}, { signal });
  if (opened?.ok) return opened;
  const link = await api.get(
    "/admin/dash/reports/link/" + encodeURIComponent(name), { signal });
  const tab = window.open(link.url, "_blank");
  if (!tab) {
    throw new Error("مرورگر باز نشد — یک مرورگر پیش‌فرض انتخاب کن و دوباره امتحان کن");
  }
  return link;
}
