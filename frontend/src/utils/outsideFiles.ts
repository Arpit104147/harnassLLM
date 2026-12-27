// Pictures and files that come from outside: pasted, dropped or picked, made ready for the message box.

const PICTURES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  bmp: "image/bmp",
  webp: "image/webp",
  avif: "image/avif",
  heic: "image/heic",
  tif: "image/tiff",
  tiff: "image/tiff",
};
/** What every engine and every service can read */
const EVERYWHERE = new Set(["image/png", "image/jpeg", "image/gif", "image/bmp"]);

/** What kind of picture a file is, or nothing. The window does not always say the type. An SVG counts as text. */
export function pictureType(file: File): string {
  const type = file.type || PICTURES[file.name.split(".").pop()!.toLowerCase()] || "";
  return type.startsWith("image/") && type !== "image/svg+xml" ? type : "";
}

async function asPng(file: File): Promise<File> {
  const address = URL.createObjectURL(file);
  try {
    const picture = new Image();
    picture.src = address;
    await picture.decode();
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = [picture.naturalWidth, picture.naturalHeight];
    canvas.getContext("2d")!.drawImage(picture, 0, 0);
    const png = await new Promise<Blob | null>((done) => canvas.toBlob(done, "image/png"));
    return png ? new File([png], `${file.name.replace(/\.\w+$/, "")}.png`, { type: "image/png" }) : file;
  } finally {
    URL.revokeObjectURL(address);
  }
}

/** Give every picture its type, and change one that not every model can read, such as WebP, into a PNG. */
export async function ready(file: File): Promise<File> {
  const type = pictureType(file);
  if (!type) return file;
  if (!EVERYWHERE.has(type)) return asPng(file).catch(() => file); // then the app says that it cannot read it
  return file.type === type ? file : new File([file], file.name, { type });
}

/** Files that arrived, and why one of them did not */
export interface Arrived {
  files: File[];
  problem: string;
}

const inTheApp = () => Boolean(window.__TAURI_INTERNALS__);

/** The desktop window keeps dropped files, and on Linux also pasted pictures, until the page asks for them. */
async function fromTheWindow(command: "pasted_files" | "dropped_files"): Promise<Arrived> {
  const { invoke } = await import("@tauri-apps/api/core");
  const list = await invoke<{ name: string; problem: string }[]>(command);
  const files: File[] = [];
  for (const [number, { name, problem }] of list.entries()) {
    if (!problem) files.push(new File([await invoke<ArrayBuffer>("file_content", { number })], name));
  }
  const refused = list.find((f) => f.problem);
  return { files, problem: refused ? `${refused.name}: ${refused.problem}` : "" };
}

/** The files in what is pasted, or null when it is text that goes into the message as usual. */
export function pastedFiles(data: DataTransfer): Promise<Arrived> | null {
  const has = (type: string) => [...data.types].includes(type);
  // A table from Excel or a text from Word brings a picture of itself along
  if (has("text/plain") && (has("text/html") || has("text/rtf"))) return null;
  if (data.files.length) return Promise.resolve({ files: [...data.files], problem: "" });
  return inTheApp() && !has("text/plain") ? fromTheWindow("pasted_files") : null;
}

/** Watch files that are dragged over the desktop window. Returns how to stop that. */
export function watchWindowDrops(over: (now: boolean) => void, dropped: (arrived: Arrived) => void): () => void {
  if (!inTheApp()) return () => {};
  let ended = false;
  let stop = () => {
    ended = true;
  };
  void import("@tauri-apps/api/webview").then(async ({ getCurrentWebview }) => {
    const end = await getCurrentWebview().onDragDropEvent(({ payload }) => {
      if (payload.type === "over") return;
      over(payload.type === "enter" && payload.paths.length > 0);
      if (payload.type !== "drop" || payload.paths.length === 0) return;
      void fromTheWindow("dropped_files").then(dropped, (err) => dropped({ files: [], problem: String(err) }));
    });
    if (ended) end();
    else stop = end;
  });
  return () => stop();
}
