"""The JavaScript that the `browser` tool runs in a page. Each one returns plain values only."""

from __future__ import annotations

import json

# Finds an element by the number that `dom` gave it, a CSS selector, or its visible text
_FIND = r"""(t) => {
  const refs = globalThis.__hRefs || [];
  if (/^\d+$/.test(t)) return refs[Number(t) - 1] || null;
  try { const el = document.querySelector(t); if (el) return el; } catch (e) {}
  const want = t.trim().toLowerCase();
  const seen = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const text = (el) => (el.getAttribute("aria-label") || el.innerText || el.value || el.placeholder || el.title || el.alt || "").trim().toLowerCase();
  const all = [...document.querySelectorAll("button,a,input,select,textarea,label,summary,option,[role],[onclick],[tabindex],h1,h2,h3,h4,h5,h6,li,td,th,img,span,p,div")];
  return all.find((el) => seen(el) && text(el) === want)
    || all.find((el) => seen(el) && text(el).includes(want) && text(el).length < want.length + 40) || null;
}"""

_NAME = r"""(el) => {
  const tag = el.tagName.toLowerCase();
  const id = el.id ? `#${el.id}` : "";
  const text = (el.getAttribute("aria-label") || el.innerText || el.value || el.alt || el.title || "").replace(/\s+/g, " ").trim().slice(0, 40);
  return `${tag}${id}${text ? ` "${text}"` : ""}`;
}"""


def find_call(target: str, body: str, want: object = None) -> str:
    """Code that finds `target` as `el` (or null), and runs `body` with it. `want` is there as WANT."""
    return (
        f"(() => {{ const el = ({_FIND})({json.dumps(target)}); const name = {_NAME}; "
        f"const WANT = {json.dumps(want)}; {body} }})()"
    )


# Where to click an element: it is scrolled into view first. Says what is on top of that point
POINT = """
if (!el) return null;
el.scrollIntoView({ block: "center", inline: "center" });
const r = el.getBoundingClientRect();
const x = r.left + r.width / 2, y = r.top + r.height / 2;
const top = document.elementFromPoint(x, y);
const covered = top && top !== el && !el.contains(top) && !top.contains(el) ? name(top) : "";
return { x, y, name: name(el), covered };
"""

FOCUS_ALL = """
if (!el) return null;
el.focus();
if (el.select) el.select();
else if (el.isContentEditable) document.execCommand("selectAll");
return name(el);
"""

SELECT = """
if (!el) return null;
if (el.tagName !== "SELECT") return { wrong: name(el) };
const want = WANT.toLowerCase();
const option = [...el.options].find((o) => o.value === WANT) || [...el.options].find((o) => o.text.trim().toLowerCase() === want)
  || [...el.options].find((o) => o.text.toLowerCase().includes(want));
if (!option) return { options: [...el.options].map((o) => o.text.trim()).slice(0, 20) };
el.value = option.value;
el.dispatchEvent(new Event("input", { bubbles: true }));
el.dispatchEvent(new Event("change", { bubbles: true }));
return { chosen: option.text.trim(), name: name(el) };
"""

SCROLL_TO = """
if (!el) return null;
el.scrollIntoView({ block: "center" });
return name(el);
"""

VISIBLE = """
if (!el) return false;
const r = el.getBoundingClientRect(), st = getComputedStyle(el);
return r.width > 0 && r.height > 0 && st.visibility !== "hidden" && st.display !== "none";
"""

STYLES = """
if (!el) return null;
const st = getComputedStyle(el), r = el.getBoundingClientRect();
const names = WANT.length ? WANT : ["display", "position", "top", "left", "width", "height", "margin", "padding",
  "border", "box-sizing", "color", "background-color", "background-image", "font-family", "font-size", "font-weight",
  "line-height", "text-align", "opacity", "visibility", "z-index", "overflow", "transform", "flex-direction",
  "justify-content", "align-items", "gap", "grid-template-columns", "cursor", "pointer-events"];
const usual = new Set(["none", "normal", "auto", "0px", "rgba(0, 0, 0, 0)", "visible", "static", "content-box", ""]);
const props = {};
for (const n of names) { const v = st.getPropertyValue(n); if (WANT.length || !usual.has(v)) props[n] = v.slice(0, 120); }
return { name: name(el), box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)], props };
"""

BOX = """
if (!el) return null;
el.scrollIntoView({ block: "center" });
const r = el.getBoundingClientRect();
return { x: r.left + scrollX, y: r.top + scrollY, width: r.width, height: r.height, name: name(el) };
"""

# A short outline of what is on the page, with a number for each element that can be used
OUTLINE = r"""((rootTarget, cap) => {
  const find = FIND;
  const root = rootTarget ? find(rootTarget) : document.body;
  if (!root) return null;
  const refs = globalThis.__hRefs = [];
  const out = [];
  let size = 0, cut = false;
  const ACT = "a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[role=switch],[role=radio],[role=option],[role=slider],[onclick],[contenteditable=''],[contenteditable=true],[tabindex]:not([tabindex='-1'])";
  const AREA = { NAV: "nav", MAIN: "main", HEADER: "header", FOOTER: "footer", ASIDE: "aside", FORM: "form", DIALOG: "dialog", SECTION: "section", UL: "list", OL: "list", TABLE: "table" };
  const ROLES = ["main", "navigation", "dialog", "alertdialog", "alert", "status", "banner", "region", "list", "grid", "tablist", "menu", "toolbar"];
  const short = (s, n = 80) => { s = String(s || "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n - 1) + "…" : s; };
  const shown = (el) => {
    const st = getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden" || st.opacity === "0") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0 || st.display === "contents" || el.children.length > 0;
  };
  const label = (el) => short(el.getAttribute("aria-label") || (el.labels && el.labels[0] && el.labels[0].innerText) || el.innerText || el.value || el.alt || el.title || el.placeholder || "");
  const own = (el) => short([...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(" "), 100);
  const add = (depth, line) => {
    if (cut) return;
    if (size + line.length > cap) { cut = true; return; }
    out.push("  ".repeat(depth) + line);
    size += line.length + 1 + depth * 2;
  };
  const size2 = (el) => { const r = el.getBoundingClientRect(); return `${Math.round(r.width)}x${Math.round(r.height)}`; };
  const walk = (el, depth) => {
    if (cut || !shown(el)) return;
    const tag = el.tagName.toUpperCase();
    if (["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "META", "LINK"].includes(tag)) return;
    let next = depth;
    if (el instanceof SVGElement) { if (tag === "SVG") add(depth, `svg ${size2(el)}${el.getAttribute("aria-label") ? ` "${short(el.getAttribute("aria-label"))}"` : ""}`); return; }
    if (el.matches(ACT)) {
      refs.push(el);
      const kind = el.getAttribute("role") || (tag === "INPUT" ? `input[${el.type}]` : tag.toLowerCase());
      let line = `[${refs.length}] ${kind}`;
      const typed = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
      const text = label(el);
      if (text && !typed) line += ` "${text}"`;
      if (typed && tag !== "SELECT") {
        const l = el.labels && el.labels[0];
        if (l) line += ` label="${short(l.innerText, 40)}"`;
        if (el.placeholder) line += ` placeholder="${short(el.placeholder, 40)}"`;
        if (el.type === "checkbox" || el.type === "radio") line += el.checked ? " checked" : "";
        else if (el.type !== "password") line += ` value="${short(el.value, 40)}"`;
      }
      if (tag === "SELECT" && el.labels && el.labels[0]) line += ` label="${short(el.labels[0].innerText, 40)}"`;
      if (tag === "SELECT") line += ` value="${short(el.selectedOptions[0] ? el.selectedOptions[0].text : el.value, 40)}" options=${el.options.length}`;
      if (tag === "A") line += ` -> ${short(el.getAttribute("href"), 60)}`;
      if (el.disabled || el.getAttribute("aria-disabled") === "true") line += " disabled";
      if (document.activeElement === el) line += " focused";
      add(depth, line);
      if (["SELECT", "INPUT", "TEXTAREA", "BUTTON", "A", "SUMMARY"].includes(tag)) return;
      next = depth + 1;
    } else if (/^H[1-6]$/.test(tag)) { add(depth, `${tag.toLowerCase()} "${label(el)}"`); return; }
    else if (tag === "IMG") { add(depth, `img "${short(el.alt, 60)}" ${size2(el)}${el.complete && !el.naturalWidth ? " broken" : ""}`); return; }
    else if (["CANVAS", "VIDEO", "IFRAME", "AUDIO"].includes(tag)) { add(depth, `${tag.toLowerCase()}${el.id ? `#${el.id}` : ""} ${size2(el)}`); return; }
    else if (AREA[tag] || ROLES.includes(el.getAttribute("role"))) {
      add(depth, (el.getAttribute("role") || AREA[tag]) + (el.id ? `#${el.id}` : "") + (el.getAttribute("aria-label") ? ` "${short(el.getAttribute("aria-label"))}"` : ""));
      next = depth + 1;
      const t = own(el); if (t) add(next, `"${t}"`);
    } else { const t = own(el); if (t) add(depth, `"${t}"`); }
    for (const child of el.children) walk(child, next);
    if (el.shadowRoot) for (const child of el.shadowRoot.children) walk(child, next);
  };
  walk(root, 0);
  return { lines: out, cut, refs: refs.length, title: document.title, scroll: [Math.round(scrollX), Math.round(scrollY), document.documentElement.scrollWidth, document.documentElement.scrollHeight], view: [innerWidth, innerHeight] };
})""".replace("FIND", _FIND)

# The large parts of the page and where they are, for a model that cannot see a picture
LAYOUT = r"""(() => {
  const name = NAME;
  const boxes = [];
  const look = (el, depth) => {
    for (const c of el.children) {
      const r = c.getBoundingClientRect(), st = getComputedStyle(c);
      if (st.display === "none" || st.visibility === "hidden" || r.width * r.height < 400) continue;
      if (["SCRIPT", "STYLE"].includes(c.tagName)) continue;
      boxes.push(`${"  ".repeat(depth)}${name(c)} at ${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)}` + (st.backgroundColor !== "rgba(0, 0, 0, 0)" ? ` bg ${st.backgroundColor}` : ""));
      if (depth < 1 && boxes.length < 24) look(c, depth + 1);
      if (boxes.length >= 24) return;
    }
  };
  look(document.body, 0);
  return { title: document.title, view: [innerWidth, innerHeight], scroll: [Math.round(scrollX), Math.round(scrollY)], boxes };
})()""".replace("NAME", _NAME)

FULL_SIZE = "[document.documentElement.scrollWidth, document.documentElement.scrollHeight]"

# Runs before the page's own code in every page: long tasks, and the WebGL contexts the page makes
WATCH = r"""(() => {
  if (window.__h) return;
  const h = window.__h = { long: [], gl: [] };
  try {
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) { h.long.push([e.startTime, e.duration]); if (h.long.length > 500) h.long.shift(); }
    }).observe({ type: "longtask", buffered: true });
  } catch (e) {}
  const get = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind, ...rest) {
    const made = get.call(this, kind, ...rest);
    if (made && /webgl/i.test(String(kind)) && !h.gl.includes(made)) h.gl.push(made);
    return made;
  };
})();"""

# Samples the frames for `ms` milliseconds. Returns the raw numbers; Python works them out
MEASURE = r"""(async (ms) => {
  const h = window.__h || { long: [], gl: [] };
  const nav = performance.getEntriesByType("navigation")[0];
  const paint = Object.fromEntries(performance.getEntriesByType("paint").map((p) => [p.name, p.startTime]));
  const start = performance.now();
  const frames = [], gl = {};
  let last = null;
  await new Promise((done) => {
    const step = (now) => {
      if (last !== null) frames.push(now - last);
      last = now;
      for (const c of h.gl) { let e, n = 0; while ((e = c.getError()) && n++ < 8) gl[e] = (gl[e] || 0) + 1; }
      if (now - start < ms) requestAnimationFrame(step); else done();
    };
    requestAnimationFrame(step);
    setTimeout(done, ms + 1500);
  });
  const mem = performance.memory;
  let renderer = null;
  try {  // what really draws: a graphics card, or software such as SwiftShader. Not a canvas of the page's own
    const gl = new OffscreenCanvas(1, 1).getContext("webgl");
    const info = gl && gl.getExtension("WEBGL_debug_renderer_info");
    renderer = gl ? String(gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER)) : null;
    if (gl) gl.getExtension("WEBGL_lose_context")?.loseContext();
  } catch (e) {}
  return {
    renderer,
    nav: nav ? { dom: nav.domContentLoadedEventEnd, load: nav.loadEventEnd, response: nav.responseEnd, bytes: nav.transferSize || 0 } : null,
    paint, frames, start,
    long: h.long, glContexts: h.gl.length, glErrors: gl, lost: h.gl.filter((c) => c.isContextLost()).length,
    heap: mem ? [mem.usedJSHeapSize, mem.totalJSHeapSize, mem.jsHeapSizeLimit] : null,
    resources: performance.getEntriesByType("resource").length,
  };
})"""
