"""DOM inspection, interaction scripts, and text formatters for local headless browser tools."""
from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

_SENSITIVE_QUERY_RE = re.compile(
    r"^(?:access_token|id_token|refresh_token|token|code|state|sig|signature|"
    r"secret|key|apikey|api_key|auth|session|session_id|jwt|password)$",
    re.IGNORECASE,
)


def sanitize_tab_url(raw_url: str) -> str:
    """Strip fragments and redact sensitive query params from tab URLs."""
    try:
        parsed = urllib.parse.urlsplit(raw_url)
    except ValueError:
        return raw_url
    if parsed.scheme not in {"http", "https"}:
        return raw_url
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    redacted = [
        (k, "REDACTED" if _SENSITIVE_QUERY_RE.match(k) else v)
        for k, v in pairs
    ]
    return urllib.parse.urlunsplit((
        parsed.scheme,
        netloc,
        parsed.path,
        urllib.parse.urlencode(redacted),
        "",
    ))


SNAPSHOT_JS = r"""(() => {
  const clean = (s, max = 140) => String(s || "").replace(/\s+/g, " ").trim().slice(0, max);
  const visible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden") return false;
    if (style.opacity === "0") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const labelFor = (el) => {
    const aria = el.getAttribute("aria-label");
    if (aria) return clean(aria, 80);
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) return clean(lbl.innerText || lbl.textContent, 80);
    }
    const parentLabel = el.closest("label");
    if (parentLabel) return clean(parentLabel.innerText || parentLabel.textContent, 80);
    const isPw = el.tagName.toLowerCase() === "input"
      && (el.type || el.getAttribute("type") || "").toLowerCase() === "password";
    const fallback = el.getAttribute("placeholder") || el.getAttribute("name");
    return clean(fallback || el.innerText || (isPw ? "" : el.value), 80);
  };
  const headings = Array.from(document.querySelectorAll("h1,h2,h3"))
    .filter(visible)
    .slice(0, 20)
    .map((h) => `${h.tagName.toLowerCase()}: ${clean(h.innerText, 120)}`);
  const controls = [];
  const controlQuery = "a[href],button,input,select,textarea,[role='button']";
  for (const el of document.querySelectorAll(controlQuery)) {
    if (!visible(el) || controls.length >= 60) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.type || el.getAttribute("type") || "").toLowerCase();
    const label = labelFor(el);
    const idPart = el.id ? `#${CSS.escape(el.id)}` : "";
    const rawName = el.getAttribute("name");
    const namePart = rawName ? `[name="${CSS.escape(rawName)}"]` : "";
    const isField = tag === "input" || tag === "textarea" || tag === "select";
    const val = (tag === "input" && type === "password")
      ? (el.value ? "***" : "")
      : isField ? clean(el.value, 60) : "";
    const invalid = typeof el.validity === "object" && el.validity && !el.validity.valid
      ? clean(el.validationMessage, 80) : "";
    controls.push({
      tag: type ? `${tag}[${type}]` : tag,
      selector: idPart || namePart || "",
      label,
      value: val,
      disabled: Boolean(el.disabled),
      invalid,
    });
  }
  const alerts = Array.from(document.querySelectorAll("[role='alert'],[aria-live],.error,.alert"))
    .filter(visible)
    .slice(0, 8)
    .map((el) => clean(el.innerText, 180))
    .filter(Boolean);
  const overflowX = document.documentElement.scrollWidth > window.innerWidth + 2;
  const text = clean(document.body ? document.body.innerText : "", 4500);
  return {
    url: window.location.href,
    title: clean(document.title, 160),
    viewport: { width: window.innerWidth, height: window.innerHeight, overflowX },
    headings,
    alerts,
    controls,
    text,
  };
})()"""


def click_js(selector: str | None, text: str | None) -> str:
    return f"""(() => {{
      const selector = {json.dumps(selector or "")};
      const text = {json.dumps(text or "")}.trim().toLowerCase();
      const visible = (el) => {{
        const s = window.getComputedStyle(el);
        const r = el.getBoundingClientRect();
        return s.display !== "none" && s.visibility !== "hidden" && r.width > 0 && r.height > 0;
      }};
      let target = null;
      if (selector) {{
        target = document.querySelector(selector);
      }} else if (text) {{
        const q = "button,a,[role='button'],input[type='submit'],input[type='button'],summary,label";
        const candidates = Array.from(document.querySelectorAll(q)).filter(visible);
        const norm = (el) => {{
          const raw = el.innerText || el.value || el.getAttribute("aria-label") || "";
          return raw.trim().toLowerCase();
        }};
        target = candidates.find((el) => norm(el) === text)
          || candidates.find((el) => norm(el).includes(text));
      }}
      if (!target) return {{ ok: false, error: "Element not found." }};
      target.scrollIntoView({{ block: "center", inline: "nearest" }});
      target.focus?.();
      target.click();
      const isPw = target.tagName.toLowerCase() === "input"
        && (target.type || target.getAttribute("type") || "").toLowerCase() === "password";
      const label = (target.innerText || (isPw ? "" : target.value) || "").trim().slice(0, 80);
      return {{ ok: true, tag: target.tagName.toLowerCase(), label }};
    }})()"""


def type_js(selector: str | None, text: str | None, value: str, press_enter: bool) -> str:
    return f"""(() => {{
      const selector = {json.dumps(selector or "")};
      const text = {json.dumps(text or "")}.trim().toLowerCase();
      const value = {json.dumps(value)};
      const pressEnter = {json.dumps(bool(press_enter))};
      const visible = (el) => {{
        const s = window.getComputedStyle(el);
        const r = el.getBoundingClientRect();
        return s.display !== "none" && s.visibility !== "hidden" && r.width > 0 && r.height > 0;
      }};
      const labelText = (el) => {{
        const aria = el.getAttribute("aria-label");
        if (aria) return aria.trim().toLowerCase();
        if (el.id) {{
          const lbl = document.querySelector(`label[for="${{CSS.escape(el.id)}}"]`);
          if (lbl) return (lbl.innerText || lbl.textContent || "").trim().toLowerCase();
        }}
        const p = el.closest("label");
        if (p) return (p.innerText || p.textContent || "").trim().toLowerCase();
        const fb = el.getAttribute("placeholder") || el.getAttribute("name") || "";
        return fb.trim().toLowerCase();
      }};
      let target = null;
      if (selector) {{
        target = document.querySelector(selector);
      }} else if (text) {{
        const q = "input,textarea,select,[contenteditable='true']";
        const fields = Array.from(document.querySelectorAll(q)).filter(visible);
        target = fields.find((el) => labelText(el) === text)
          || fields.find((el) => labelText(el).includes(text));
      }}
      if (!target) return {{ ok: false, error: "Input element not found." }};
      target.scrollIntoView({{ block: "center", inline: "nearest" }});
      target.focus?.();
      const tag = target.tagName.toLowerCase();
      if (tag === "select") {{
        const opts = Array.from(target.options);
        const lowerVal = value.trim().toLowerCase();
        const match = opts.find((o) => o.value === value || o.text.trim().toLowerCase() === lowerVal);
        if (!match) return {{ ok: false, error: "Option not found in select." }};
        target.value = match.value;
        target.dispatchEvent(new Event("input", {{ bubbles: true }}));
        target.dispatchEvent(new Event("change", {{ bubbles: true }}));
      }} else if (tag === "input" || tag === "textarea") {{
        const proto = tag === "textarea" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
        if (setter) setter.call(target, value);
        else target.value = value;
        target.dispatchEvent(new Event("input", {{ bubbles: true }}));
        target.dispatchEvent(new Event("change", {{ bubbles: true }}));
      }} else {{
        target.textContent = value;
        target.dispatchEvent(new Event("input", {{ bubbles: true }}));
      }}
      if (pressEnter) {{
        const evOpts = {{ key: "Enter", code: "Enter", bubbles: true, cancelable: true }};
        const downEvent = new KeyboardEvent("keydown", evOpts);
        target.dispatchEvent(downEvent);
        target.dispatchEvent(new KeyboardEvent("keypress", evOpts));
        target.dispatchEvent(new KeyboardEvent("keyup", evOpts));
        if (!downEvent.defaultPrevented && target.form) target.form.requestSubmit?.();
      }}
      return {{ ok: true, tag, validationMessage: target.validationMessage || "" }};
    }})()"""


def find_link_href_js(selector: str | None, text: str | None) -> str:
    return f"""(() => {{
      const sel = {json.dumps(selector or "")};
      const txt = {json.dumps(text or "")}.trim().toLowerCase();
      if (!sel && !txt) return "";
      const el = sel
        ? document.querySelector(sel)
        : Array.from(document.querySelectorAll("a[href]")).find(
            (a) => (a.innerText || "").trim().toLowerCase().includes(txt)
          );
      return el && el.href ? el.href : "";
    }})()"""


def format_tabs(targets: list[dict[str, Any]], active_id: str | None) -> str:
    if not targets:
        return "No open browser tabs."
    lines = ["Open browser tabs:"]
    for t in targets:
        tid = str(t.get("id") or "")
        marker = " (selected)" if tid == active_id else ""
        safe_url = sanitize_tab_url(str(t.get("url") or ""))
        lines.append(f"- {tid}{marker}: {t.get('title') or '(untitled)'} — {safe_url}")
    return "\n".join(lines)


def format_snapshot(snap: dict[str, Any]) -> str:
    vp = snap.get("viewport") or {}
    lines = [
        f"URL: {snap.get('url') or ''}",
        f"Title: {snap.get('title') or ''}",
        f"Viewport: {vp.get('width', '?')}x{vp.get('height', '?')}"
        + (" (HORIZONTAL OVERFLOW)" if vp.get("overflowX") else ""),
    ]
    headings = snap.get("headings") or []
    if headings:
        lines.append("Headings: " + " | ".join(headings[:12]))
    alerts = snap.get("alerts") or []
    if alerts:
        lines.append("Alerts/Messages: " + " | ".join(alerts))
    controls = snap.get("controls") or []
    if controls:
        lines.append("Interactive controls:")
        for c in controls[:40]:
            sel = f" ({c['selector']})" if c.get("selector") else ""
            val = f" value={c['value']!r}" if c.get("value") else ""
            inv = f" INVALID={c['invalid']!r}" if c.get("invalid") else ""
            dis = " [disabled]" if c.get("disabled") else ""
            lines.append(f"  - {c['tag']}{sel}: {c.get('label') or ''}{val}{dis}{inv}")
    text = str(snap.get("text") or "").strip()
    if text:
        lines.append("\nVisible text:\n" + text)
    return "\n".join(lines)
