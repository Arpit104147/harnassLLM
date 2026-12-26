import { useEffect, useMemo, useRef, useState } from "react";
import { Download, Globe, Monitor, RefreshCw, Smartphone, Tablet, Wrench, X } from "lucide-react";
import { transform } from "sucrase";

export interface ArtifactInput {
  title: string;
  lang: string;
  code: string;
  /** Live local dev server URL (mutually exclusive with code srcDoc preview). */
  url?: string;
}

interface ConsoleEntry {
  level: "log" | "warn" | "error";
  text: string;
}

type Viewport = "desktop" | "tablet" | "mobile";
type PaneTab = "preview" | "code" | "console";

const VIEWPORT_WIDTHS: Record<Viewport, string> = {
  desktop: "100%",
  tablet: "768px",
  mobile: "390px",
};

function makeNonce(): string {
  const bytes = new Uint8Array(12);
  if (typeof crypto !== "undefined" && crypto.getRandomValues) {
    crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }
  return Math.random().toString(36).slice(2) + Date.now().toString(36);
}

const MINI_REACT_RUNTIME = `
var __root = null, __rootComp = null, __hooks = [], __idx = 0, __effects = [];
var Fragment = Symbol('Fragment');
function h(type, props) {
  var children = [];
  for (var i = 2; i < arguments.length; i++) {
    var c = arguments[i];
    if (Array.isArray(c)) { for (var j = 0; j < c.length; j++) children.push(c[j]); }
    else if (c !== null && c !== undefined && c !== false && c !== true) children.push(c);
  }
  return { type: type, props: props || {}, children: children };
}
function __renderNode(vnode) {
  if (vnode === null || vnode === undefined || vnode === false || vnode === true) return document.createTextNode('');
  if (typeof vnode !== 'object') return document.createTextNode(String(vnode));
  if (vnode.type === Fragment) {
    var frag = document.createDocumentFragment();
    (vnode.children || []).forEach(function(ch){ frag.appendChild(__renderNode(ch)); });
    return frag;
  }
  if (typeof vnode.type === 'function') {
    var p = Object.assign({}, vnode.props, { children: vnode.children });
    return __renderNode(vnode.type(p));
  }
  var el = document.createElement(vnode.type);
  Object.keys(vnode.props || {}).forEach(function(k){
    var v = vnode.props[k];
    if (k === 'className') el.setAttribute('class', v);
    else if (k === 'style' && v && typeof v === 'object') Object.assign(el.style, v);
    else if (k === 'value' && 'value' in el) el.value = v;
    else if (k === 'checked' && 'checked' in el) el.checked = Boolean(v);
    else if (k.indexOf('on') === 0 && typeof v === 'function') {
      var ev = k.slice(2).toLowerCase();
      if (ev === 'change' && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA')) el.addEventListener('input', v);
      else el.addEventListener(ev, v);
    } else if (v !== false && v !== null && v !== undefined && k !== 'key') {
      el.setAttribute(k, v === true ? '' : String(v));
    }
  });
  (vnode.children || []).forEach(function(ch){ el.appendChild(__renderNode(ch)); });
  return el;
}
function __flush() {
  if (!__root || !__rootComp) return;
  __idx = 0; __effects = [];
  var tree = __renderNode(h(__rootComp, null));
  __root.innerHTML = '';
  __root.appendChild(tree);
  var fns = __effects.slice();
  __effects = [];
  fns.forEach(function(fn){ try { fn(); } catch(e) { console.error(e); } });
}
function useState(init) {
  var i = __idx++;
  if (!(__hooks.length > i)) __hooks[i] = typeof init === 'function' ? init() : init;
  var setter = function(next) {
    __hooks[i] = typeof next === 'function' ? next(__hooks[i]) : next;
    __flush();
  };
  return [__hooks[i], setter];
}
function useRef(init) {
  var i = __idx++;
  if (!(__hooks.length > i)) __hooks[i] = { current: init };
  return __hooks[i];
}
function useMemo(fn, deps) {
  var i = __idx++;
  var prev = __hooks[i];
  var same = prev && deps && prev.deps && deps.length === prev.deps.length && deps.every(function(d, k){ return Object.is(d, prev.deps[k]); });
  if (!same) __hooks[i] = { val: fn(), deps: deps };
  return __hooks[i].val;
}
function useCallback(fn, deps) { return useMemo(function(){ return fn; }, deps); }
function useEffect(fn, deps) {
  var i = __idx++;
  var prev = __hooks[i];
  var same = prev && deps && prev.deps && deps.length === prev.deps.length && deps.every(function(d, k){ return Object.is(d, prev.deps[k]); });
  if (!same) { __hooks[i] = { deps: deps }; __effects.push(fn); }
}
var React = { createElement: h, Fragment: Fragment, useState: useState, useEffect: useEffect, useMemo: useMemo, useCallback: useCallback, useRef: useRef };
function __mount(comp, target) { __root = target; __rootComp = comp; __hooks = []; __flush(); }
`;

/** Prepare offline React/JSX/TSX code for sandboxed execution via sucrase. */
export function transpileJsxForPreview(code: string): string {
  const cleaned = code
    .replace(/^\s*import\s+[\s\S]*?from\s+['"]react(?:-dom(?:\/client)?)?['"];?\s*$/gm, "")
    .replace(/^\s*import\s+['"][^'"]+['"];?\s*$/gm, "")
    .replace(/export\s+default\s+function\s+([A-Za-z_$][\w$]*)/, "function $1")
    .replace(/export\s+default\s+function\s*\(/, "function __DefaultApp(")
    .replace(/export\s+default\s+([A-Za-z_$][\w$]*)\s*;?/, "var __DefaultApp = $1;")
    .replace(/^\s*export\s+/gm, "");
  const fnMatch = code.match(/export\s+default\s+function\s+([A-Za-z_$][\w$]*)/);
  const compName = fnMatch ? fnMatch[1] : "__DefaultApp";
  const js = transform(cleaned, {
    transforms: ["typescript", "jsx"],
    jsxPragma: "h",
    jsxFragmentPragma: "Fragment",
    production: true,
  }).code;
  return `${js}\n(function(){ var _c = typeof ${compName} !== 'undefined' ? ${compName} : (typeof App !== 'undefined' ? App : null); if (_c) __mount(_c, document.getElementById('root')); })();`;
}

/** Build a sandboxed HTML document with strict CSP and nonce-tagged console bridge. */
export function buildArtifactSrcDoc(
  lang: string,
  code: string,
  nonce: string,
  allowExternal: boolean,
): string {
  const csp = allowExternal
    ? "default-src 'self' https: data: blob:; script-src 'unsafe-inline' https: blob:; style-src 'unsafe-inline' https:; img-src https: data: blob:;"
    : "default-src 'none'; script-src 'unsafe-inline' blob:; style-src 'unsafe-inline'; img-src data: blob:; font-src data:;";
  const bridge = `<script>
(function(){
  var N = ${JSON.stringify(nonce)};
  function send(level, args){
    try {
      var text = Array.prototype.slice.call(args).map(function(a){
        if (typeof a === 'string') return a;
        try { return JSON.stringify(a); } catch(_) { return String(a); }
      }).join(' ').slice(0, 1000);
      parent.postMessage({ source: 'harnass-artifact', nonce: N, level: level, text: text }, '*');
    } catch(_) {}
  }
  ['log','warn','error'].forEach(function(lv){
    var orig = console[lv];
    console[lv] = function(){ send(lv, arguments); if (orig) return orig.apply(console, arguments); };
  });
  window.addEventListener('error', function(e){ send('error', [e.message || 'Runtime error']); });
  window.addEventListener('unhandledrejection', function(e){ send('error', ['Unhandled promise rejection: ' + (e.reason && e.reason.message || e.reason)]); });
})();
</script>`;

  const lower = lang.toLowerCase();
  if (lower === "svg") {
    return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"><style>body{margin:0;display:flex;align-items:center;justify-content:center;min-height:100vh;background:#fff;}</style>${bridge}</head><body>${code}</body></html>`;
  }
  if (lower === "jsx" || lower === "tsx") {
    try {
      const compiled = transpileJsxForPreview(code).replace(/<\/script/gi, "<\\/script");
      return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"><style>body{font-family:system-ui,sans-serif;padding:16px;margin:0;color:#18181b;background:#fafafa;}button{cursor:pointer;}</style>${bridge}</head><body><div id="root"></div><script>${MINI_REACT_RUNTIME}\n${compiled}</script></body></html>`;
    } catch (err) {
      const msg = (err instanceof Error ? err.message : String(err))
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
      return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"><style>body{font-family:system-ui,sans-serif;padding:16px;color:#b91c1c;background:#fef2f2;}pre{white-space:pre-wrap;}</style>${bridge}</head><body><strong>JSX/TSX compile error:</strong><pre>${msg}</pre><script>console.error(${JSON.stringify(err instanceof Error ? err.message : String(err))});</script></body></html>`;
    }
  }
  if (/<html[\s>]/i.test(code) || /<!doctype/i.test(code)) {
    const injected = `<meta http-equiv="Content-Security-Policy" content="${csp}">${bridge}`;
    if (/<head[^>]*>/i.test(code)) {
      return code.replace(/<head[^>]*>/i, (m) => `${m}${injected}`);
    }
    return `${injected}${code}`;
  }
  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"><style>body{font-family:system-ui,sans-serif;margin:0;padding:16px;}</style>${bridge}</head><body>${code}</body></html>`;
}

export function ArtifactPane({
  artifact,
  onClose,
  onSendError,
}: {
  artifact: ArtifactInput;
  onClose: () => void;
  onSendError?: (errorText: string) => void;
}) {
  const [tab, setTab] = useState<PaneTab>("preview");
  const [viewport, setViewport] = useState<Viewport>("desktop");
  const [allowExternal, setAllowExternal] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [logs, setLogs] = useState<ConsoleEntry[]>([]);
  const nonceRef = useRef<string>(makeNonce());

  const srcDoc = useMemo(() => {
    if (artifact.url) return "";
    nonceRef.current = makeNonce();
    return buildArtifactSrcDoc(artifact.lang, artifact.code, nonceRef.current, allowExternal);
  }, [artifact.url, artifact.lang, artifact.code, allowExternal, reloadKey]);

  useEffect(() => {
    setLogs([]);
  }, [artifact.code, artifact.url, reloadKey, allowExternal]);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const data = event.data as Record<string, unknown> | null;
      if (!data || data.source !== "harnass-artifact") return;
      if (data.nonce !== nonceRef.current) return;
      const level = data.level === "error" || data.level === "warn" ? data.level : "log";
      const text = String(data.text ?? "").slice(0, 1000);
      setLogs((prev) => [...prev.slice(-99), { level, text }]);
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  const errorLogs = logs.filter((l) => l.level === "error");

  const download = () => {
    const ext = artifact.lang.toLowerCase() === "svg" ? "svg" : "html";
    const blob = new Blob([artifact.code], { type: ext === "svg" ? "image/svg+xml" : "text/html" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${(artifact.title || "artifact").toLowerCase().replace(/[^a-z0-9]+/g, "-")}.${ext}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <aside className="v049-artifact-pane" aria-label="Artifact preview">
      <header className="v049-artifact-head">
        <strong className="v049-artifact-title" title={artifact.url || artifact.title}>
          {artifact.title}
        </strong>
        <div className="v049-artifact-tabs" role="tablist" aria-label="Artifact views">
          <button type="button" role="tab" aria-selected={tab === "preview"} onClick={() => setTab("preview")}>
            Preview
          </button>
          {!artifact.url && (
            <button type="button" role="tab" aria-selected={tab === "code"} onClick={() => setTab("code")}>
              Code
            </button>
          )}
          {!artifact.url && (
            <button type="button" role="tab" aria-selected={tab === "console"} onClick={() => setTab("console")}>
              Console{errorLogs.length > 0 ? ` (${errorLogs.length})` : ""}
            </button>
          )}
        </div>
        <button type="button" className="ghost-btn" aria-label="Close preview" onClick={onClose}>
          <X size={16} />
        </button>
      </header>

      <div className="v049-artifact-toolbar">
        <div className="v049-btn-group" role="group" aria-label="Viewport size">
          <button
            type="button"
            className={`ghost-btn ${viewport === "desktop" ? "active" : ""}`}
            aria-label="Desktop view"
            onClick={() => setViewport("desktop")}
          >
            <Monitor size={14} />
          </button>
          <button
            type="button"
            className={`ghost-btn ${viewport === "tablet" ? "active" : ""}`}
            aria-label="Tablet view"
            onClick={() => setViewport("tablet")}
          >
            <Tablet size={14} />
          </button>
          <button
            type="button"
            className={`ghost-btn ${viewport === "mobile" ? "active" : ""}`}
            aria-label="Mobile view"
            onClick={() => setViewport("mobile")}
          >
            <Smartphone size={14} />
          </button>
        </div>
        <button
          type="button"
          className="ghost-btn"
          aria-label="Refresh preview"
          onClick={() => setReloadKey((k) => k + 1)}
        >
          <RefreshCw size={14} />
        </button>
        {!artifact.url && (
          <>
            <button
              type="button"
              className={`ghost-btn ${allowExternal ? "active" : ""}`}
              aria-pressed={allowExternal}
              title="Allow external fonts, styles, and images"
              onClick={() => setAllowExternal((v) => !v)}
            >
              <Globe size={14} />
              <span>{allowExternal ? "External on" : "Offline"}</span>
            </button>
            <button type="button" className="ghost-btn" aria-label="Download artifact" onClick={download}>
              <Download size={14} />
            </button>
          </>
        )}
        <span className="grow" />
        {errorLogs.length > 0 && onSendError && (
          <button
            type="button"
            className="btn small"
            onClick={() => onSendError(errorLogs.map((e) => e.text).join("\n"))}
          >
            <Wrench size={13} /> Send error to chat
          </button>
        )}
      </div>

      <div className="v049-artifact-body">
        {tab === "preview" && (
          <div className="v049-artifact-stage">
            {artifact.url ? (
              <iframe
                key={`${artifact.url}-${reloadKey}`}
                src={artifact.url}
                title={artifact.title}
                sandbox="allow-scripts allow-forms"
                className="v049-artifact-frame"
                style={{ width: VIEWPORT_WIDTHS[viewport] }}
              />
            ) : (
              <iframe
                key={`doc-${reloadKey}-${allowExternal}`}
                srcDoc={srcDoc}
                title={artifact.title}
                sandbox="allow-scripts"
                className="v049-artifact-frame"
                style={{ width: VIEWPORT_WIDTHS[viewport] }}
              />
            )}
          </div>
        )}
        {tab === "code" && (
          <pre className="v049-artifact-code">
            <code>{artifact.code}</code>
          </pre>
        )}
        {tab === "console" && (
          <div className="v049-artifact-console" role="log" aria-label="Preview console">
            {logs.length === 0 ? (
              <p className="muted">No console output yet.</p>
            ) : (
              logs.map((entry, idx) => (
                <div key={idx} className={`v049-console-line ${entry.level}`}>
                  <span className="v049-console-level">{entry.level}</span>
                  <span>{entry.text}</span>
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </aside>
  );
}
