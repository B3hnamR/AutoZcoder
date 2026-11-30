// Shared log colouring. One place decides what red/yellow/green/blue means so
// the live session log and every worker card agree with each other.

export function logTone(text = "") {
  const line = String(text || "");
  if (/captcha solved|success detected|status=200|qualified|start plan|verification link received|joined the pool|\bready\b|\bpassed\b/i.test(line)) return "ok";
  if (/http error|\b429\b|exception|traceback|\berror\b|\bdead\b|unauthorized|invalid|rate.limited/i.test(line)) return "err";
  if (/failed detected|\btimeout\b|timed out|retry|cooldown|\bpending\b|cooling|slow|\bwarn/i.test(line)) return "warn";
  if (/captcha|creep|vote|attempt|launch|waiting|starting|drag|driver|poll|progress/i.test(line)) return "info";
  return "";
}

export function logLineClass(text = "", extra = "") {
  const tone = logTone(text);
  return ["logpane__line", extra, tone ? "logpane__line--" + tone : ""]
    .filter(Boolean).join(" ");
}
