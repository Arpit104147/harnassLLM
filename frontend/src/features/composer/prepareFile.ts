const MAX_SIDE = 1280;

/** Size that keeps the shape and fits both sides into the limit. */
export function fitInside(width: number, height: number, limit = MAX_SIDE): [number, number] {
  const scale = Math.min(1, limit / Math.max(width, height));
  return [Math.max(1, Math.round(width * scale)), Math.max(1, Math.round(height * scale))];
}

/**
 * Get a file ready to send. Pictures are scaled down, because a model needs seconds for every
 * extra bit of a large one, and saved in a format every engine can open.
 */
export async function prepareFile(file: File): Promise<File> {
  if (!file.type.startsWith("image/")) return file;
  const bitmap = await createImageBitmap(file).catch(() => null);
  if (!bitmap) return file; // the server explains which formats work
  const [width, height] = fitInside(bitmap.width, bitmap.height);
  const readable = file.type === "image/png" || file.type === "image/jpeg";
  if (readable && width === bitmap.width && height === bitmap.height) return file;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  canvas.getContext("2d")?.drawImage(bitmap, 0, 0, width, height);
  bitmap.close();
  const type = file.type === "image/png" ? "image/png" : "image/jpeg";
  const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, type, 0.92));
  return blob ? new File([blob], file.name, { type }) : file;
}
