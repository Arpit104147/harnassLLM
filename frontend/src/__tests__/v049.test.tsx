import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ArtifactPane, buildArtifactSrcDoc, transpileJsxForPreview } from "../features/artifacts/ArtifactPane";
import { GroundingStrip } from "../features/conversation/Conversation";
import { SpaceDialog } from "../features/spaces/SpaceDialog";
import { VoiceBar } from "../features/voice/VoiceBar";
import type { Harness } from "../state/useHarness";
import type { VoiceState } from "../features/voice/useVoice";

describe("v0.4.9 ArtifactPane security and controls", () => {
  it("renders sandboxed iframe without allow-same-origin and defaults to offline CSP", () => {
    const onClose = vi.fn();
    const { container } = render(
      <ArtifactPane
        artifact={{ title: "Demo HTML", lang: "html", code: "<h1>Hello</h1>" }}
        onClose={onClose}
      />,
    );
    const iframe = container.querySelector("iframe");
    expect(iframe).not.toBeNull();
    expect(iframe?.getAttribute("sandbox")).toBe("allow-scripts");
    expect(iframe?.getAttribute("sandbox")).not.toContain("allow-same-origin");
    expect(iframe?.getAttribute("srcdoc")).toContain("default-src 'none'");

    fireEvent.click(screen.getByRole("button", { name: "Tablet view" }));
    expect(iframe?.style.width).toBe("768px");
    fireEvent.click(screen.getByRole("button", { name: "Mobile view" }));
    expect(iframe?.style.width).toBe("390px");
  });

  it("validates postMessage nonce and surfaces errors with Send error to chat", async () => {
    const onSendError = vi.fn();
    render(
      <ArtifactPane
        artifact={{ title: "App", lang: "html", code: "<script>console.log(1)</script>" }}
        onClose={() => {}}
        onSendError={onSendError}
      />,
    );
    // Spoofed message with wrong nonce must be ignored
    window.dispatchEvent(
      new MessageEvent("message", {
        data: { source: "harnass-artifact", nonce: "wrong-nonce", level: "error", text: "spoofed" },
      }),
    );
    fireEvent.click(screen.getByRole("tab", { name: /Console/i }));
    await waitFor(() => expect(screen.queryByText("spoofed")).toBeNull());
    expect(buildArtifactSrcDoc("svg", "<svg></svg>", "abc", false)).toContain("default-src 'none'");
    expect(buildArtifactSrcDoc("html", "<p>x</p>", "abc", true)).toContain("https:");
  });

  it("transpiles TSX/JSX offline via sucrase inside the sandboxed srcDoc", () => {
    const tsx = `
import { useState } from "react";
interface Props { label?: string }
export default function Counter({ label = "Count" }: Props) {
  const [n, setN] = useState<number>(0);
  return <button onClick={() => setN(n + 1)}>{label}: {n}</button>;
}`;
    const js = transpileJsxForPreview(tsx);
    expect(js).toContain("function Counter");
    expect(js).toContain("h('button'");
    expect(js).not.toContain("interface Props");
    expect(js).toContain("typeof Counter !== 'undefined'");
    expect(js).toContain("__mount(");
    const doc = buildArtifactSrcDoc("tsx", tsx, "nonce123", false);
    expect(doc).toContain("default-src 'none'");
    expect(doc).toContain("function useState");
    expect(doc).not.toContain("JSX/TSX compile error");
  });
});

describe("v0.4.9 VoiceBar", () => {
  it("shows live stage, transcript, capture toggle, and interrupt button while speaking", () => {
    const interrupt = vi.fn();
    const setCaptureMode = vi.fn();
    const stop = vi.fn();
    const voice: VoiceState = {
      active: true,
      muted: false,
      captureMode: "hands_free",
      stage: "speaking",
      partialText: "Checking your RAM now",
      level: 0.6,
      error: "",
      start: vi.fn(),
      stop,
      toggle: vi.fn(),
      toggleMute: vi.fn(),
      setCaptureMode,
      interrupt,
      feedDelta: vi.fn(),
      finishTurn: vi.fn(),
      announceCue: vi.fn(),
    };
    render(<VoiceBar voice={voice} />);
    expect(screen.getByText("Speaking")).toBeInTheDocument();
    expect(screen.getByText("Checking your RAM now")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Interrupt speech" }));
    expect(interrupt).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Hands-free" }));
    expect(setCaptureMode).toHaveBeenCalledWith("push_to_talk");
    fireEvent.click(screen.getByRole("button", { name: "Turn off voice mode" }));
    expect(stop).toHaveBeenCalledTimes(1);
  });
});

describe("v0.4.9 Chat GroundingStrip", () => {
  it("renders verified math, grounded badge, unverified URL warning, and Check on Web button", () => {
    const onCheckOnWeb = vi.fn();
    render(
      <GroundingStrip
        grounding={{
          status: "check_sources",
          calc_note: "18.5% of 43,250 = 8,001.25",
          unverified_urls: ["https://invented.example.io/doc"],
          unverified_quotes: 1,
          freshness_nudge: true,
        }}
        onCheckOnWeb={onCheckOnWeb}
      />,
    );
    expect(screen.getByText(/Verified math: 18\.5% of 43,250 = 8,001\.25/)).toBeInTheDocument();
    expect(screen.getByText(/Unverified link: https:\/\/invented\.example\.io\/doc/)).toBeInTheDocument();
    expect(screen.getByText(/1 quote not matched verbatim/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Web was off · Check on Web/i }));
    expect(onCheckOnWeb).toHaveBeenCalledTimes(1);
  });
});

describe("v0.4.10 SpaceDialog UI", () => {
  it("uses native dialog layout, applies starter templates, and creates cleanly", async () => {
    const createSpace = vi.fn().mockResolvedValue({
      id: "sp_123",
      name: "Exam Prep",
      description: "Syllabi, lecture PDFs, and past papers",
      instructions: "Explain concepts step by step and cite page numbers or sheet names from my files.",
      doc_count: 0,
      created_at: "",
      updated_at: "",
    });
    const onClose = vi.fn();
    const onChanged = vi.fn();
    const fakeHarness = { client: { createSpace } } as unknown as Harness;

    render(<SpaceDialog h={fakeHarness} space={null} onClose={onClose} onChanged={onChanged} />);

    expect(document.querySelector(".dialog-body")).not.toBeNull();
    expect(document.querySelector(".dialog-foot")).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Exam Prep" }));
    expect(screen.getByDisplayValue("Exam Prep")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Create space" }));
    await waitFor(() => expect(createSpace).toHaveBeenCalledTimes(1));
    expect(createSpace).toHaveBeenCalledWith(
      expect.objectContaining({ name: "Exam Prep" }),
    );
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
