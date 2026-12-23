import { useCallback, useEffect, useReducer, useRef } from "react";
import { type HarnassClient, Refused } from "../api/client";
import type { Schema } from "../api/client";
import { normalizeWorkspacePath } from "../utils/workspace";

export interface Doc {
  project: string;
  path: string;
  kind: "loading" | "text" | "image" | "binary" | "large" | "error";
  /** What the field holds */
  text: string;
  /** What the file held when it was last read or saved */
  base: string;
  version: string;
  encoding: string;
  lineEnding: "lf" | "crlf" | "mixed";
  writable: boolean;
  /** The address of a picture */
  picture?: string;
  /** Set while the file on disk is another one than the unsaved text started from */
  conflict?: "changed" | "deleted";
  /** The file was deleted and the user keeps the text: saving makes the file again */
  missing?: boolean;
  /** Why the last read or save did not work */
  problem?: string;
  /** Saving works when the file becomes UTF-8 */
  offerUtf8?: boolean;
  /** Text from before a reload that still has to be put over the content of the file */
  draft?: { text: string; version: string };
}

interface Stored {
  project: string | null;
  open: { project: string; path: string }[];
  /** By project, the tab in front */
  active: Record<string, string>;
  /** Unsaved text, by `project` and `path` */
  drafts: { project: string; path: string; text: string; version: string }[];
}

const KEY = "harnass_editor";
const POLL_MS = 4000;

export const isDirty = (doc: Doc) =>
  doc.draft !== undefined || (doc.kind === "text" && (doc.text !== doc.base || doc.missing === true));
export const docName = (path: string) => path.slice(path.lastIndexOf("/") + 1);
/** Is `path` the file or folder `of`, or inside that folder? */
export const within = (path: string, of: string) => path === of || path.startsWith(`${of}/`);

function stored(): Stored {
  try {
    const value = JSON.parse(window.localStorage.getItem(KEY) ?? "null");
    if (value && Array.isArray(value.open)) return value;
  } catch {
    // Nothing usable was kept
  }
  return { project: null, open: [], active: {}, drafts: [] };
}

const blank = (project: string, path: string): Doc => ({
  project, path, kind: "loading", text: "", base: "", version: "",
  encoding: "utf-8", lineEnding: "lf", writable: true,
});

const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

/**
 * The open files of the editor. The text changes with every key, so it is kept beside the state of
 * React: the screen is drawn again only when something that it shows changes.
 */
export function useEditor(client: HarnassClient | null, currentProject: string, visible: boolean) {
  const [, redraw] = useReducer((n: number) => n + 1, 0);
  const start = useRef<Stored | null>(null);
  start.current ??= stored();
  const state = useRef({
    project: start.current.project,
    active: { ...start.current.active },
    docs: start.current.open.map(({ project, path }) => {
      const draft = start.current!.drafts.find((d) => d.project === project && d.path === path);
      return { ...blank(project, path), draft: draft && { text: draft.text, version: draft.version } };
    }) as Doc[],
    /** Counts up whenever the tree should read its folders again */
    tree: 0,
  });
  const s = state.current;
  const project = s.project ?? currentProject;
  const api = useRef(client);
  api.current = client;
  const timer = useRef(0);
  const full = useRef(false);

  const keep = useCallback(() => {
    window.clearTimeout(timer.current);
    const { docs } = state.current;
    const data: Stored = {
      project: state.current.project,
      open: docs.map((d) => ({ project: d.project, path: d.path })),
      active: state.current.active,
      drafts: docs.filter(isDirty).map((d) => ({
        project: d.project, path: d.path, ...(d.draft ?? { text: d.text, version: d.version }),
      })),
    };
    try {
      window.localStorage.setItem(KEY, JSON.stringify(data));
      full.current = false;
    } catch {
      full.current = true;
      redraw();
    }
  }, []);
  const keepSoon = useCallback(() => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(keep, 400);
  }, [keep]);
  const changed = useCallback(() => {
    redraw();
    keepSoon();
  }, [keepSoon]);

  const find = useCallback(
    (project: string, path: string) => state.current.docs.find((d) => d.project === project && d.path === path),
    [],
  );

  const release = (doc: Doc) => {
    if (doc.picture) URL.revokeObjectURL(doc.picture);
  };

  const read = useCallback(async (doc: Doc) => {
    const client = api.current;
    if (!client) return;
    const before = doc.text;
    try {
      const file = await client.readFile(doc.project, doc.path);
      const picture = file.kind === "image"
        ? URL.createObjectURL(await client.readPicture(doc.project, doc.path))
        : undefined;
      // Typed while the file was read: that is not thrown away
      if (doc.text !== before && file.kind === "text") {
        doc.conflict = "changed";
        changed();
        return;
      }
      release(doc);
      const draft = doc.draft;
      Object.assign(doc, {
        kind: file.kind, version: file.version, base: file.text ?? "", text: file.text ?? "",
        encoding: file.encoding ?? "utf-8", lineEnding: file.line_ending ?? "lf",
        writable: file.writable ?? true, picture,
        conflict: undefined, missing: false, problem: undefined, offerUtf8: false, draft: undefined,
      });
      if (draft && file.kind === "text") {
        doc.text = draft.text;
        if (draft.version !== file.version && draft.text !== doc.base) {
          doc.conflict = "changed";
          doc.version = draft.version;
        }
      } else if (draft) {
        doc.draft = draft;
        doc.conflict = "changed";
        doc.kind = "error";
        doc.problem = "This file cannot be shown as text any more. Your unsaved text is kept.";
      }
    } catch (err) {
      if (doc.draft && err instanceof Refused && err.status === 404) {
        // Deleted meanwhile: the unsaved text is shown, with the question what to do
        Object.assign(doc, { kind: "text", text: doc.draft.text, base: "", version: doc.draft.version,
          conflict: "deleted", draft: undefined });
      } else {
        doc.kind = "error";
        doc.problem = message(err);
      }
    }
    changed();
  }, [changed]);

  /** Read a file from disk into its tab. Who asks while it is being read waits for that. */
  const reading = useRef(new Map<Doc, Promise<void>>());
  const load = useCallback(
    (doc: Doc) => {
      let running = reading.current.get(doc);
      if (!running) {
        running = read(doc).finally(() => reading.current.delete(doc));
        reading.current.set(doc, running);
      }
      return running;
    },
    [read],
  );

  // Tabs from before a reload are read when their project is shown
  useEffect(() => {
    if (!client || !visible) return;
    for (const doc of state.current.docs) {
      if (doc.project === project && doc.kind === "loading") void load(doc);
    }
  });

  const open = useCallback(
    (path: string) => {
      const where = state.current.project ?? project;
      if (!find(where, path)) state.current.docs.push(blank(where, path));
      state.current.active[where] = path;
      changed();
    },
    [project, find, changed],
  );

  const show = useCallback(
    (path: string) => {
      state.current.active[project] = path;
      changed();
    },
    [project, changed],
  );

  const close = useCallback(
    (doc: Doc) => {
      const all = state.current.docs;
      const mine = all.filter((d) => d.project === doc.project);
      const at = mine.indexOf(doc);
      if (at < 0) return;
      release(doc);
      all.splice(all.indexOf(doc), 1);
      if (state.current.active[doc.project] === doc.path) {
        const next = mine[at + 1] ?? mine[at - 1];
        if (next) state.current.active[doc.project] = next.path;
        else delete state.current.active[doc.project];
      }
      changed();
    },
    [changed],
  );

  const edit = useCallback(
    (doc: Doc, text: string) => {
      const before = isDirty(doc);
      doc.text = text;
      if (before !== isDirty(doc)) redraw();
      keepSoon();
    },
    [keepSoon],
  );

  /** One save of a file at a time: the next one starts from what the one before wrote */
  const saving = useRef(new Map<Doc, Promise<boolean>>());

  /** Look whether the files on disk are still the ones that were read */
  const check = useCallback(async () => {
    const client = api.current;
    const docs = state.current.docs.filter((d) => d.project === project && d.kind !== "loading");
    if (!client || docs.length === 0) return;
    const asked = new Map(docs.map((d) => [d, d.version]));
    let now: Record<string, string | null>;
    try {
      now = await client.fileVersions(project, docs.map((d) => d.path));
    } catch {
      return; // the next look will tell
    }
    for (const doc of docs) {
      const version = now[doc.path];
      if (version === undefined || !state.current.docs.includes(doc)) continue;
      // Saved while the answer was on its way: it says nothing about that any more
      if (saving.current.has(doc) || doc.version !== asked.get(doc)) continue;
      if (version === null) {
        if (!doc.missing && doc.conflict !== "deleted" && doc.kind !== "error") {
          doc.conflict = "deleted";
          changed();
        }
      } else if (version !== doc.version || doc.conflict) {
        if (version === doc.version) {
          doc.conflict = undefined; // it is back as it was
          changed();
        } else if (!isDirty(doc)) await load(doc);
        else if (doc.conflict !== "changed") {
          doc.conflict = "changed";
          changed();
        }
      }
    }
  }, [project, load, changed]);

  useEffect(() => {
    if (!visible || !client) return;
    const look = () => {
      if (document.visibilityState !== "hidden") void check();
    };
    const back = () => {
      state.current.tree += 1;
      redraw();
      look();
    };
    look();
    const every = window.setInterval(look, POLL_MS);
    window.addEventListener("focus", back);
    return () => {
      window.clearInterval(every);
      window.removeEventListener("focus", back);
    };
  }, [visible, client, check]);

  const write = useCallback(
    async (doc: Doc, utf8: boolean): Promise<boolean> => {
      const client = api.current;
      if (!client || doc.kind !== "text" || doc.conflict) return false;
      if (!isDirty(doc) && !utf8) return true;
      const text = doc.text;
      try {
        if (doc.missing) {
          await client.newFile(doc.project, doc.path, false).catch((err) => {
            if (!(err instanceof Refused && err.status === 409)) throw err;
          });
          doc.version = (await client.fileVersions(doc.project, [doc.path]))[doc.path] ?? "";
          doc.missing = false;
          doc.base = "";
        }
        const saved = await client.saveFile({
          workspace_root: doc.project, path: doc.path, text, version: doc.version, utf8,
        });
        Object.assign(doc, {
          base: text, version: saved.version, encoding: saved.encoding, problem: undefined, offerUtf8: false,
        });
        changed();
        return true;
      } catch (err) {
        if (err instanceof Refused && err.status === 409) {
          doc.conflict = "changed";
          void check();
        } else {
          doc.problem = message(err);
          doc.offerUtf8 = err instanceof Refused && err.status === 422;
        }
        changed();
        return false;
      }
    },
    [changed, check],
  );

  const save = useCallback(
    (doc: Doc, utf8 = false): Promise<boolean> => {
      const before = saving.current.get(doc) ?? Promise.resolve(true);
      const mine = before
        .then(() => write(doc, utf8))
        .finally(() => {
          if (saving.current.get(doc) === mine) saving.current.delete(doc);
        });
      saving.current.set(doc, mine);
      return mine;
    },
    [write],
  );

  /** "Keep mine": the unsaved text stays, and the next save replaces what is on disk */
  const keepMine = useCallback(
    async (doc: Doc) => {
      const client = api.current;
      if (!client) return;
      if (doc.conflict === "deleted") {
        Object.assign(doc, { conflict: undefined, missing: true, base: "" });
      } else {
        try {
          const file = await client.readFile(doc.project, doc.path);
          if (file.kind !== "text") return;
          Object.assign(doc, { conflict: undefined, version: file.version, base: file.text ?? "" });
        } catch (err) {
          doc.problem = message(err);
        }
      }
      changed();
    },
    [changed],
  );

  const loadNew = useCallback(
    async (doc: Doc) => {
      doc.draft = undefined;
      doc.text = doc.base;
      await load(doc);
    },
    [load],
  );

  const treeChanged = useCallback(() => {
    state.current.tree += 1;
    changed();
  }, [changed]);

  const renamed = useCallback(
    (from: string, to: string) => {
      for (const doc of state.current.docs) {
        if (doc.project !== project || !within(doc.path, from)) continue;
        const path = to + doc.path.slice(from.length);
        if (state.current.active[project] === doc.path) state.current.active[project] = path;
        doc.path = path;
      }
      treeChanged();
    },
    [project, treeChanged],
  );

  const deleted = useCallback(
    (path: string) => {
      for (const doc of state.current.docs.filter((d) => d.project === project && within(d.path, path))) {
        close(doc);
      }
      treeChanged();
    },
    [project, close, treeChanged],
  );

  const chooseProject = useCallback(
    (next: string) => {
      state.current.project = normalizeWorkspacePath(next);
      changed();
    },
    [changed],
  );

  /** Save every file with unsaved text. False if one of them could not be saved. */
  const saveAll = useCallback(async () => {
    let all = true;
    for (const doc of state.current.docs.filter(isDirty)) {
      if (doc.kind === "loading") await load(doc);
      all = (await save(doc)) && all;
    }
    return all;
  }, [save, load]);

  /** Forget all unsaved text, because the user said so */
  const dropAll = useCallback(() => {
    for (const doc of state.current.docs) {
      doc.draft = undefined;
      doc.text = doc.base;
      doc.missing = false;
    }
    keep();
  }, [keep]);

  useEffect(() => {
    window.addEventListener("pagehide", keep);
    return () => window.removeEventListener("pagehide", keep);
  }, [keep]);

  const dirty = s.docs.filter(isDirty);
  const docs = s.docs.filter((d) => d.project === project);
  const active = docs.find((d) => d.path === s.active[project]) ?? docs[0] ?? null;

  return {
    client, project, docs, allDocs: s.docs, active, dirty: dirty.length, tree: s.tree,
    storageFull: full.current,
    open, show, close, edit, save, saveAll, dropAll, keepMine, loadNew, renamed, deleted, treeChanged,
    chooseProject, keep,
  };
}

export type Editor = ReturnType<typeof useEditor>;
export type FolderEntry = Schema["FileEntry"];
