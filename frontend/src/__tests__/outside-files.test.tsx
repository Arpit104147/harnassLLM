import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Composer } from "../features/composer/Composer";
import { pictureType, ready } from "../utils/outsideFiles";

const window_ = vi.hoisted(() => ({ clipboard: [] as { name: string; problem: string }[], asked: [] as string[] }));
vi.mock("@tauri-apps/api/core", () => ({
  invoke: vi.fn(async (command: string) => {
    window_.asked.push(command);
    return command === "file_content" ? new Uint8Array([137, 80, 78, 71]).buffer : window_.clipboard;
  }),
}));

const picture = (name = "cat.png", type = "image/png") => new File(["x"], name, { type });

function box() {
  const calls = { onSend: vi.fn(), onProblem: vi.fn() };
  const nothing = () => {};
  render(
    <Composer
      mode="chat" busy={false} placeholder="" modelMenu={null} webEnabled={false} terminalMode="advanced" canSeeImages jobProblem={null}
      draft={null} unsent={{ current: { text: "", draftId: 0 } }} skills={[]} onFindSkill={async () => null} onFindFiles={async () => []}
      onToggleWeb={nothing} onChangeTerminalMode={nothing} onStop={nothing} onSlash={nothing} {...calls}
    />,
  );
  const area = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
  /** Returns whether the page would still put the text in by itself */
  const paste = (types: string[], files: File[] = [], words: Record<string, string> = {}) =>
    fireEvent.paste(area, { clipboardData: { types, files, getData: (type: string) => words[type] ?? "" } });
  return { ...calls, area, paste };
}

beforeEach(() => void Object.assign(window_, { clipboard: [], asked: [] }));
afterEach(() => void delete window.__TAURI_INTERNALS__);

describe("pictures and files from outside", () => {
  it("takes a pasted picture and shows it", async () => {
    const { paste, onSend, area } = box();
    expect(paste(["Files"], [picture()])).toBe(false);
    expect(await screen.findByRole("img", { name: "cat.png" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
    fireEvent.keyDown(area, { key: "Enter" });
    expect(onSend.mock.calls[0][1].files.map((f: File) => f.name)).toEqual(["cat.png"]);
  });

  it("pastes a table from Excel as text, although it brings a picture of itself", () => {
    const { paste } = box();
    expect(paste(["text/plain", "text/html", "text/rtf", "Files"], [picture("image.png")])).toBe(true);
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("asks the desktop window for a screenshot that the page does not get", async () => {
    window.__TAURI_INTERNALS__ = {};
    window_.clipboard = [{ name: "Pasted picture.png", problem: "" }];
    const { paste, onSend, area } = box();
    fireEvent.change(area, { target: { value: "what is this" } });
    paste([]);
    expect(screen.getByRole("status")).toHaveTextContent("Adding");
    fireEvent.keyDown(area, { key: "Enter" });
    expect(onSend).not.toHaveBeenCalled(); // or it would go without the picture
    expect(await screen.findByRole("img", { name: "Pasted picture.png" })).toBeInTheDocument();
    expect(window_.asked).toEqual(["pasted_files", "file_content"]);
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
    fireEvent.keyDown(area, { key: "Enter" });
    const [sent] = onSend.mock.calls[0][1].files as File[];
    expect([sent.type, sent.size]).toEqual(["image/png", 4]);
  });

  it("attaches a file that was copied in the file manager, and does not paste its path", async () => {
    window.__TAURI_INTERNALS__ = {};
    window_.clipboard = [{ name: "notes.txt", problem: "" }, { name: "music", problem: "This is a folder." }];
    const { paste, area, onProblem } = box();
    expect(paste(["text/uri-list"])).toBe(false);
    expect(await screen.findByText("notes.txt")).toBeInTheDocument();
    expect(area).toHaveValue("");
    expect(onProblem).toHaveBeenCalledWith("music: This is a folder.");
  });

  it("pastes text and addresses as before", async () => {
    window.__TAURI_INTERNALS__ = {};
    const { paste, area } = box();
    expect(paste(["text/plain"], [], { "text/plain": "hello" })).toBe(true);
    expect(window_.asked).toEqual([]);
    fireEvent.change(area, { target: { value: "see  please" } });
    area.setSelectionRange(4, 4);
    paste(["text/uri-list"], [], { "text/uri-list": "https://example.com" });
    await waitFor(() => expect(area).toHaveValue("see https://example.com please"));
  });

  it("knows a picture without a type by its name, and an SVG is text", async () => {
    expect([picture("a.JPG", ""), picture("b.svg", "image/svg+xml"), picture("c.txt", "")].map(pictureType)).toEqual(["image/jpeg", "", ""]);
    expect((await ready(picture("a.JPG", ""))).type).toBe("image/jpeg");
    const text = picture("c.txt", "");
    expect(await ready(text)).toBe(text);
  });

  it("changes a WebP picture into a PNG, because not every model can read it", async () => {
    const decode = vi.fn(async () => {});
    vi.stubGlobal("Image", class { src = ""; naturalWidth = 3; naturalHeight = 2; decode = decode; });
    const context = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage: vi.fn() } as never);
    const blob = vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((done) => done(new Blob(["png"], { type: "image/png" })));
    const made = await ready(picture("holiday.webp", "image/webp"));
    expect([made.name, made.type]).toEqual(["holiday.png", "image/png"]);
    decode.mockRejectedValueOnce(new Error("broken"));
    const broken = picture("x.heic", "image/heic");
    expect(await ready(broken)).toBe(broken); // the app then says what works
    for (const spy of [context, blob]) spy.mockRestore();
    vi.unstubAllGlobals();
  });
});
