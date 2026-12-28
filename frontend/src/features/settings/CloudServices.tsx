import { useEffect, useMemo, useState } from "react";
import { ExternalLink, KeyRound, LoaderCircle, Search, Trash2 } from "lucide-react";
import type { CloudService, HarnassClient } from "../../api/client";
import { bareKey, whoseKey } from "../../utils/cloudKeys";
import { emptied } from "../../utils/typedOn";

const words = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** The first letters of a service, because its real sign belongs to the company. */
function Mark({ name }: { name: string }) {
  return (
    <span className="cloud-mark" aria-hidden="true">
      {name.replace(/[^A-Za-z]/g, "").slice(0, 2)}
    </span>
  );
}

/**
 * Connects services on the internet with the person's own keys. A pasted key is recognised here on the page, and
 * is only sent once the person confirmed whose it is.
 */
export function CloudServices({
  client,
  onChanged,
}: {
  client: HarnassClient;
  /** A service was connected or removed, and how many are left */
  onChanged: (connected: number) => void;
}) {
  const [services, setServices] = useState<CloudService[] | null>(null);
  const [pasted, setPasted] = useState("");
  const [chosen, setChosen] = useState("");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState("");
  const [removing, setRemoving] = useState("");
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    let gone = false;
    client.cloudServices().then(
      (all) => !gone && setServices(all),
      (err) => !gone && setStatus({ ok: false, text: words(err) }),
    );
    return () => {
      gone = true;
    };
  }, [client]);

  const all = services ?? [];
  const fitting = useMemo(() => whoseKey(pasted, services ?? []), [pasted, services]);
  const connected = all.filter((s) => s.connected);
  const service = all.find((s) => s.id === chosen) ?? (fitting.length === 1 ? fitting[0] : undefined);
  const enough = bareKey(pasted).length >= 8;
  const q = query.trim().toLowerCase();
  const shown = all.filter((s) => `${s.name} ${s.note}`.toLowerCase().includes(q));

  const put = (next: CloudService) => {
    const list = all.map((s) => (s.id === next.id ? next : s));
    setServices(list);
    onChanged(list.filter((s) => s.connected).length);
  };
  const connect = async () => {
    if (!service || !enough || busy) return;
    setBusy(service.id);
    setStatus(null);
    try {
      const done = await client.connectCloud(service.id, pasted);
      put(done);
      setPasted(emptied(pasted));
      setChosen("");
      setStatus({ ok: true, text: `${done.name} is connected. ${done.models === 1 ? "1 model is" : `${done.models} models are`} ready.` });
    } catch (err) {
      setStatus({ ok: false, text: words(err) });
    } finally {
      setBusy("");
    }
  };
  const remove = async (id: string) => {
    setBusy(id);
    try {
      put(await client.removeCloud(id));
      setStatus(null);
    } catch (err) {
      setStatus({ ok: false, text: words(err) });
    } finally {
      setBusy("");
      setRemoving("");
    }
  };
  const choose = (id: string) => {
    setChosen(id);
    setStatus(null);
    document.getElementById("cloud-key")?.focus();
  };

  return (
    <div className="cloud">
      {/* No form of its own: the page of the settings already is one */}
      <div className="cloud-connect">
        <label htmlFor="cloud-key">{service && !enough ? `Your key for ${service.name}` : "Paste a key of any service"}</label>
        <div className="cloud-field">
          <KeyRound size={16} aria-hidden="true" />
          <input
            id="cloud-key"
            type="password"
            autoComplete="off"
            spellCheck={false}
            placeholder={service?.starts[0] ? `${service.starts[0]}…` : "sk-…"}
            value={pasted}
            onChange={(e) => {
              setPasted(e.target.value);
              setStatus(null);
            }}
            onKeyDown={(e) => {
              if (e.key !== "Enter") return;
              e.preventDefault(); // or the settings would be saved
              void connect();
            }}
          />
          <button
            type="button"
            className="btn primary"
            disabled={!service || !enough || busy !== ""}
            onClick={() => void connect()}
          >
            {service ? `Connect ${service.name}` : "Connect"}
          </button>
        </div>
        <p className="cloud-status" role="status">
          {busy && !removing ? (
            <>
              <LoaderCircle size={14} className="spin" aria-hidden="true" /> Trying the key at {all.find((s) => s.id === busy)?.name}
            </>
          ) : status ? (
            <span className={status.ok ? "ok-text" : "error-text"}>{status.text}</span>
          ) : enough && service ? (
            chosen ? `The key goes to ${service.name} and to nobody else.` : `This looks like a key of ${service.name}. It goes there and to nobody else.`
          ) : enough ? (
            fitting.length > 1 ? "Whose key is it?" : "Choose below whose key it is."
          ) : service ? (
            <>
              {service.note}.{" "}
              <a href={service.keys_at} target="_blank" rel="noreferrer">
                Get a key at {service.name} <ExternalLink size={12} aria-hidden="true" />
              </a>
            </>
          ) : (
            "The app recognises whose key it is, and keeps it in the encrypted password store of this computer."
          )}
        </p>
        {enough && !chosen && fitting.length > 1 && (
          <div className="cloud-guess" role="group" aria-label="Whose key is it?">
            {fitting.map((s) => (
              <button key={s.id} type="button" className="chip" onClick={() => choose(s.id)}>
                {s.name}
              </button>
            ))}
          </div>
        )}
      </div>

      {connected.length > 0 && (
        <section aria-label="Connected services">
          <h3>Connected</h3>
          <ul className="cloud-list">
            {connected.map((s) => (
              <li key={s.id}>
                <Mark name={s.name} />
                <span className="cloud-name">
                  <strong>{s.name}</strong>
                  <small className={s.problem ? "error-text" : ""}>
                    {s.problem ||
                      [s.models === 1 ? "1 model" : `${s.models} models`, s.key_preview, s.encrypted ? "key encrypted" : ""].filter(Boolean).join(" · ")}
                  </small>
                </span>
                {removing === s.id ? (
                  <span className="row-confirm">
                    <button type="button" className="danger" autoFocus disabled={busy !== ""} onClick={() => void remove(s.id)}>
                      Remove the key
                    </button>
                    <button type="button" onClick={() => setRemoving("")}>
                      Keep it
                    </button>
                  </span>
                ) : (
                  <>
                    <button type="button" className="btn small" onClick={() => choose(s.id)} aria-label={`New key for ${s.name}`}>
                      New key
                    </button>
                    <button type="button" className="ghost-btn" aria-label={`Remove ${s.name}`} title="Remove" onClick={() => setRemoving(s.id)}>
                      <Trash2 size={15} />
                    </button>
                  </>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section aria-label="All services">
        <div className="cloud-head">
          <h3>All services</h3>
          <label className="search-box">
            <Search size={14} aria-hidden="true" />
            <input type="search" placeholder="Search" aria-label="Search services" value={query} onChange={(e) => setQuery(e.target.value)} />
          </label>
        </div>
        <div className="cloud-grid">
          {shown.map((s) => (
            <button
              key={s.id}
              type="button"
              className="cloud-tile"
              aria-pressed={service?.id === s.id}
              title={s.note}
              onClick={() => choose(s.id)}
            >
              <Mark name={s.name} />
              <span>
                <strong>{s.name}</strong>
                <small>{s.connected ? "Connected" : s.note}</small>
              </span>
            </button>
          ))}
          {services && shown.length === 0 && (
            <p className="hint">Not in the list? Use its address below: most services speak the OpenAI format.</p>
          )}
        </div>
      </section>
      <p className="cloud-note">
        With a service on the internet, your chats and the files the model reads are sent to that company, and it can cost
        money. Models on this computer stay private.
      </p>
    </div>
  );
}
