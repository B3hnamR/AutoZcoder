// ZCODEAUTO folder picker shared by the Generator and Proxy sections.

import { el } from "../../core/dom.js";
import { api } from "../../core/api.js";
import { toast } from "../../core/toast.js";
import { card, button } from "../../core/ui.js";

/** The card shown when the generator folder has not been located yet. */
export function locateCard(message, onConnected) {
  const status = el("p", { class: "field__help" });
  const input = el("input", {
    class: "input input--mono",
    type: "text",
    placeholder: "Path to the ZCODEAUTO folder",
    "aria-label": "ZCODEAUTO folder path",
  });

  async function locate(mode) {
    const body = mode === "path" ? { path: input.value.trim() } : {};
    if (mode === "path" && !body.path) { status.textContent = "Enter a folder path first."; return; }
    status.textContent = "Working…";
    try {
      const r = await api.post("/admin/dash/generator/locate", body);
      status.textContent = "Connected: " + r.path;
      toast("ZCODEAUTO connected", "ok");
      onConnected?.();
    } catch (e) {
      status.textContent = e.message;
      status.className = "field__error";
    }
  }

  input.addEventListener("keydown", (e) => { if (e.key === "Enter") locate("path"); });

  return card({
    title: "Connect ZCODEAUTO",
    desc: "The generator and proxy tools run the ZCODEAUTO scripts. Point the gateway at that folder once — no config editing, no restart.",
    body: el("div", { class: "stack" }, [
      message ? el("p", { class: "field__error", text: message }) : null,
      el("div", { class: "row" }, [
        button({ label: "Find it automatically", icon: "refresh", variant: "primary", onClick: () => locate("auto") }),
        el("span", { class: "field__help", text: "Searches beside the app, your home folder, Documents and common clone paths." }),
      ]),
      el("div", { class: "field" }, [
        el("label", { class: "field__label", text: "Or enter the folder path (the one containing gen/)" }),
        el("div", { class: "row" }, [
          input,
          button({ label: "Use this folder", onClick: () => locate("path") }),
        ]),
      ]),
      status,
    ]),
  });
}
