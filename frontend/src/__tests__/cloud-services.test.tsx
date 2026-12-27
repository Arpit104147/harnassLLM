import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CloudService, HarnassClient, LoadedModelInfo } from "../api/client";
import { ModelMenu, shortlist } from "../features/composer/ModelMenu";
import { CloudServices } from "../features/settings/CloudServices";
import { ServersPage } from "../features/settings/ServersPage";
import type { Harness } from "../state/useHarness";
import { bareKey, costWords, priceWords, whoseKey } from "../utils/cloudKeys";

const service = (id: string, name: string, starts: string[] = [], more: Partial<CloudService> = {}): CloudService => ({
  id, name, starts, note: `Models of ${name}`, keys_at: `https://${id}.example/keys`, connected: false, key_preview: "", models: 0, problem: "", encrypted: false, ...more,
});
const ALL = [
  service("sarvam", "Sarvam", ["sk_"]),
  service("openai", "OpenAI", ["sk-proj-", "sk-svcacct-", "sk-"]),
  service("anthropic", "Anthropic", ["sk-ant-"]),
  service("groq", "Groq", ["gsk_"]),
  service("deepseek", "DeepSeek", ["sk-"]),
  service("google", "Google Gemini", ["AIza"]),
  service("zai", "Z.ai"),
  service("mistral", "Mistral"),
];
const ids = (pasted: string) => whoseKey(pasted, ALL).map((s) => s.id);

describe("whose key it is", () => {
  it("is told by the beginning of the key or the name of its variable", () => {
    expect(ids("gsk_abcdefgh1234")).toEqual(["groq"]);
    expect(ids("sk-ant-api03-abcdefgh")).toEqual(["anthropic"]);
    expect(ids("sk-proj-abcdefgh")).toEqual(["openai"]);
    expect(ids("sk_abcdefgh1234")).toEqual(["sarvam"]);
    expect(ids("sk-0123456789abcdef")).toEqual(["openai", "deepseek"]); // both begin like this
    expect(ids("0123456789abcdef0123456789abcdef.Ab12Cd34Ef56Gh78")).toEqual(["zai"]);
    expect(ids('export GEMINI_API_KEY="whatever-1234"')).toEqual(["google"]);
    expect(ids("DEEPSEEK_API_KEY=sk-0123456789abcdef")).toEqual(["deepseek"]);
    expect(ids("aBcD1234eFgH5678")).toEqual([]);
    expect(ids("sk-")).toEqual([]);
  });

  it("does not mind what was copied along with it", () => {
    for (const pasted of ["gsk_abcdefgh", " gsk_abcdefgh\n", 'export GROQ_API_KEY="gsk_abcdefgh"', "Bearer gsk_abcdefgh"]) {
      expect(bareKey(pasted)).toBe("gsk_abcdefgh");
    }
  });

  it("says prices the way they are written", () => {
    const price = (currency: string, read: number, write: number) => priceWords({ price: { currency, read, write } });
    expect(price("INR", 13.5, 45)).toBe("₹13.5 / ₹45");
    expect(price("USD", 0.3, 1.2)).toBe("$0.30 / $1.2");
    expect(price("USD", 0, 0)).toBe("free");
    expect(priceWords({ price: null })).toBe("");
  });

  it("says what was spent, in every currency", () => {
    const spent = (costs: Record<string, number>) =>
      costWords({ costs, read_tokens: 0, cached_tokens: 0, written_tokens: 0, unpriced: false });
    const sums: Record<string, number>[] = [{}, { INR: 0.386 }, { INR: 0.002 }, { INR: 1234.5 }, { INR: 12, USD: 0.5 }, { CHF: 2 }];
    expect(sums.map(spent)).toEqual([
      "", "₹0.39", "under ₹0.01", "₹1,235", "₹12.00 + $0.50", "CHF 2.00",
    ]);
    expect(costWords(undefined, "INR")).toBe("₹0");
  });
});

describe("connecting a service", () => {
  const setup = async (services = ALL, over: Partial<HarnassClient> = {}) => {
    const client = {
      cloudServices: vi.fn(async () => services),
      connectCloud: vi.fn(async (id: string) => ({ ...services.find((s) => s.id === id)!, connected: true, models: 9, key_preview: "gsk_...1234", encrypted: true })),
      removeCloud: vi.fn(async (id: string) => ({ ...services.find((s) => s.id === id)!, connected: false })),
      ...over,
    } as unknown as HarnassClient;
    const onChanged = vi.fn();
    render(<CloudServices client={client} onChanged={onChanged} />);
    await screen.findByRole("button", { name: /^Groq/ });
    return { client, onChanged };
  };
  const paste = (text: string) => fireEvent.change(document.getElementById("cloud-key")!, { target: { value: text } });

  it("recognises a key, says where it goes and sends it only on a click", async () => {
    const { client, onChanged } = await setup();
    paste("gsk_abcdefgh1234");
    expect(screen.getByText("This looks like a key of Groq. It goes there and to nobody else.")).toBeInTheDocument();
    expect(client.connectCloud).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Connect Groq" }));
    expect(await screen.findByText("Groq is connected. 9 models are ready.")).toBeInTheDocument();
    expect(client.connectCloud).toHaveBeenCalledExactlyOnceWith("groq", "gsk_abcdefgh1234");
    expect(onChanged).toHaveBeenCalledWith(1);
    const connected = within(screen.getByRole("region", { name: "Connected services" }));
    expect(connected.getByText("9 models · gsk_...1234 · key encrypted")).toBeInTheDocument();
    expect(document.getElementById("cloud-key")).toHaveValue("");
  });

  it("asks whose key it is when several fit, and never guesses", async () => {
    const { client } = await setup();
    paste("sk-0123456789abcdef");
    expect(screen.getByRole("button", { name: "Connect" })).toBeDisabled();
    fireEvent.click(within(screen.getByRole("group", { name: "Whose key is it?" })).getByRole("button", { name: "DeepSeek" }));
    fireEvent.click(screen.getByRole("button", { name: "Connect DeepSeek" }));
    await waitFor(() => expect(client.connectCloud).toHaveBeenCalledExactlyOnceWith("deepseek", "sk-0123456789abcdef"));
  });

  it("shows why a key was not taken and keeps it in the field", async () => {
    const refused = vi.fn(async () => Promise.reject(new Error("Mistral does not accept your key.")));
    await setup(ALL, { connectCloud: refused } as never);
    fireEvent.click(screen.getByRole("button", { name: /Mistral/ }));
    expect(screen.getByRole("link", { name: /Get a key at Mistral/ })).toHaveAttribute("href", "https://mistral.example/keys");
    paste("aBcD1234eFgH5678");
    fireEvent.click(screen.getByRole("button", { name: "Connect Mistral" }));
    expect(await screen.findByText("Mistral does not accept your key.")).toBeInTheDocument();
    expect(document.getElementById("cloud-key")).toHaveValue("aBcD1234eFgH5678");
  });

  it("asks once more before a key is removed, and shows a problem of a connected service", async () => {
    const mine = [service("groq", "Groq", ["gsk_"], { connected: true, models: 0, problem: "Groq cannot be reached." })];
    const { client, onChanged } = await setup(mine);
    expect(screen.getByText("Groq cannot be reached.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Remove Groq" }));
    expect(client.removeCloud).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Remove the key" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(0));
  });

  it("does not leave the present source before something is connected", async () => {
    const choose = vi.fn();
    const h = {
      provider: "llamacpp", models: [{ model_id: "a" }], modelsError: null, activeModelId: "a", settings: { cloud_connected: 0 },
      client: { cloudServices: async () => ALL, connectCloud: async () => ({ ...ALL[3], connected: true, models: 2 }) },
      refreshModels: vi.fn(),
    } as unknown as Harness;
    const draft = { custom_url: "http://127.0.0.1:8080", custom_api_key: "" } as never;
    render(<ServersPage h={h} draft={draft} set={vi.fn()} source="llamacpp" looking={false} choose={choose} onError={vi.fn()} onEnginePage={vi.fn()} />);
    fireEvent.click(screen.getByRole("radio", { name: "Cloud services" }));
    await screen.findByRole("button", { name: /^Groq/ });
    expect(choose).not.toHaveBeenCalled();
    paste("gsk_abcdefgh1234");
    fireEvent.click(screen.getByRole("button", { name: "Connect Groq" }));
    await waitFor(() => expect(choose).toHaveBeenCalledExactlyOnceWith("openai_compat"));
    cleanup();
    // From the first page somebody comes here only to enter a key
    render(<ServersPage withKey h={h} draft={draft} set={vi.fn()} source="llamacpp" looking={false} choose={choose} onError={vi.fn()} onEnginePage={vi.fn()} />);
    expect(screen.getByRole("radio", { name: "Cloud services" })).toBeChecked();
    expect(document.getElementById("cloud-key")).toBeInTheDocument();
    expect(choose).toHaveBeenCalledOnce(); // looking there changes nothing
  });
});

describe("models of services in the menu", () => {
  beforeEach(() => window.localStorage.clear());
  const model = (n: number, more = {}) =>
    ({ model_id: `cloud/sarvam/m${n}`, display_name: `Model ${n}`, provider: "openai_compat", is_loaded: true, service: "Sarvam",
       price: { currency: "INR", read: 14, write: 55 }, ...more }) as unknown as LoadedModelInfo;
  const many = Array.from({ length: 20 }, (_, n) => model(n));

  it("names the service and the price, finds one by its name and remembers it", () => {
    const onSelectModel = vi.fn();
    const onSource = vi.fn();
    render(
      <ModelMenu models={many} activeId="cloud/sarvam/m0" offline={false} effort={null} keepThinking={null} onSelectModel={onSelectModel}
        onSelectEffort={vi.fn()} onToggleKeepThinking={vi.fn()} onManageModels={vi.fn()} onLoadSettings={vi.fn()} source="openai_compat" onSource={onSource} />,
    );
    const button = screen.getByRole("button", { name: "Model: Model 0 at Sarvam, on the internet" });
    fireEvent.click(button);
    expect(screen.getAllByText("Sarvam · ₹14 / ₹55")).toHaveLength(4);
    fireEvent.click(screen.getByRole("menuitem", { name: "More models" }));
    fireEvent.change(screen.getByRole("searchbox", { name: "Search models" }), { target: { value: "model 17" } });
    fireEvent.click(screen.getByRole("menuitemradio", { name: /Model 17/ }));
    expect(onSelectModel).toHaveBeenCalledWith("cloud/sarvam/m17");
    fireEvent.click(button);
    expect(screen.getAllByRole("menuitemradio")[0]).toHaveTextContent("Model 17"); // used last, so on top
    fireEvent.click(screen.getByRole("menuitem", { name: /^Models from/ }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Built-in engine" }));
    expect(onSource).toHaveBeenCalledWith("llamacpp");
  });

  it("keeps the order of models on this computer", () => {
    const own = [1, 2, 3].map((n) => ({ model_id: `m${n}`, is_loaded: n === 3 }) as LoadedModelInfo);
    expect(shortlist(own, "m1").map((m) => m.model_id)).toEqual(["m3", "m1", "m2"]);
  });
});
