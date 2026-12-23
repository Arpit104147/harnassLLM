import { afterEach, describe, expect, it, vi } from "vitest";
import { HarnassClient } from "../api/client";

const client = new HarnassClient({ url: "http://127.0.0.1:8765", token: "" });

describe("a page that cannot reach its server", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says to open the printed link when the password is missing or old", async () => {
    vi.stubGlobal("fetch", async () => new Response('{"detail":"Unauthorized"}', { status: 401 }));
    await expect(client.listSessions()).rejects.toThrow("http://127.0.0.1:5173/#token=");
  });

  it("says that the server is not running and how to start it", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("Failed to fetch");
    });
    await expect(client.health()).rejects.toThrow("is not running. Start it in a terminal with: harnassllm serve");
  });
});
