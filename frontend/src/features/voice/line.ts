import type { HarnassClient } from "../../api/client";
import type { VoiceCommand } from "../../api/v049";

/** What the app tells the window. */
export type VoiceEvent =
  | { type: "ready"; id: string; speaks: boolean; listens: boolean; records: "computer" | "window" }
  | { type: "speaking"; text: string }
  | { type: "quiet" }
  | { type: "heard"; text: string; final: boolean }
  | { type: "level"; level: number; talking: boolean }
  | { type: "failed"; message: string };

function joined(pieces: ArrayBuffer[]): ArrayBuffer {
  const all = new Uint8Array(pieces.reduce((sum, piece) => sum + piece.byteLength, 0));
  let at = 0;
  for (const piece of pieces) {
    all.set(new Uint8Array(piece), at);
    at += piece.byteLength;
  }
  return all.buffer;
}

/**
 * The connection for voice. The app's events come in one long answer, like the text of a chat, and what the
 * window wants is sent in order: while one request is on its way, the next things wait and go together.
 */
export class VoiceLine {
  private id = "";
  private commands: VoiceCommand[] = [];
  private sounds: ArrayBuffer[] = [];
  private sending = false;
  private readonly hangUp = new AbortController();

  constructor(
    private readonly client: HarnassClient,
    private readonly onEvent: (event: VoiceEvent) => void,
    private readonly onGone: () => void,
  ) {
    void this.read();
  }

  send(command: VoiceCommand) {
    this.commands.push(command);
    void this.pass();
  }

  sound(pcm: ArrayBuffer) {
    this.sounds.push(pcm);
    void this.pass();
  }

  close() {
    this.hangUp.abort();
  }

  private async read() {
    try {
      const reader = (await this.client.openVoiceLine(this.hangUp.signal)).getReader();
      const decoder = new TextDecoder();
      let rest = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        const lines = (rest + decoder.decode(value, { stream: true })).split("\n");
        rest = lines.pop() ?? "";
        for (const line of lines) if (line) this.take(JSON.parse(line) as VoiceEvent);
      }
    } catch {
      // The app is gone, or the window hung up
    }
    if (!this.hangUp.signal.aborted) this.onGone();
  }

  private take(event: VoiceEvent) {
    if (this.hangUp.signal.aborted) return;
    if (event.type === "ready") this.id = event.id;
    this.onEvent(event);
    if (event.type === "ready") void this.pass();
  }

  private async pass() {
    if (this.sending || !this.id) return;
    this.sending = true;
    try {
      while (this.commands.length + this.sounds.length > 0 && !this.hangUp.signal.aborted) {
        const commands = this.commands.splice(0);
        if (commands.length > 0) await this.client.tellVoice(this.id, commands);
        const sounds = this.sounds.splice(0);
        if (sounds.length > 0) await this.client.soundForVoice(this.id, joined(sounds));
      }
    } catch {
      // The line is closed. Reading it ends too, and says so
    }
    this.sending = false;
  }
}
