import { useState } from "react";
import { Download, Volume2 } from "lucide-react";
import type { VoiceModelRow } from "../../api/v049";
import type { Harness } from "../../state/useHarness";
import { Switch } from "../models/load/controls";
import { formatMegabytes } from "../models/parts";
import { isGetting, useVoiceOverview } from "../models/useVoiceOverview";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

/** The languages that Whisper is told most often. It knows many more, and finds them out by itself. */
const LANGUAGES: [string, string][] = [
  ["", "Find out by itself"],
  ["en", "English"],
  ["hi", "Hindi"],
  ["bn", "Bengali"],
  ["ta", "Tamil"],
  ["te", "Telugu"],
  ["mr", "Marathi"],
  ["ur", "Urdu"],
  ["de", "German"],
  ["es", "Spanish"],
  ["fr", "French"],
  ["it", "Italian"],
  ["pt", "Portuguese"],
  ["ru", "Russian"],
  ["zh", "Chinese"],
  ["ja", "Japanese"],
  ["ko", "Korean"],
  ["ar", "Arabic"],
];

/** The voices of one model, under their languages. */
function People({ model }: { model: VoiceModelRow }) {
  const languages = [...new Set(model.people.map((p) => p.language))];
  return languages.map((language) => (
    <optgroup key={language} label={language}>
      {model.people
        .filter((p) => p.language === language)
        .map((p) => (
          <option key={p.id} value={p.id}>
            {p.name}
          </option>
        ))}
    </optgroup>
  ));
}

/** Who reads answers aloud, how fast, and what the app listens with. */
export function VoicePage({ h, draft, set, onModels }: PageProps & { h: Harness; onModels: () => void }) {
  const { voice, error, act } = useVoiceOverview(h.client);
  const [trying, setTrying] = useState(false);
  const [problem, setProblem] = useState("");
  if (!voice) return error ? <p className="error-text">{error}</p> : null;

  const here = (does: VoiceModelRow["does"]) => voice.models.filter((m) => m.does === does && m.installed && m.engine_ready && !m.missing);
  const speakers = here("speak");
  const listeners = here("listen");
  const speaker = speakers.find((m) => m.id === draft.voice_speaker) ?? speakers[0];
  const listener = listeners.find((m) => m.id === draft.voice_listener) ?? listeners[0];
  // Not every computer has what Kokoro needs, and there the next one speaks
  const first = voice.models.find((m) => m.does === "speak" && !m.missing);
  const engine = voice.engines.find((e) => e.name === "audio.cpp");
  const size = (first?.size ?? 0) + (engine?.ready ? 0 : (engine?.builds.find((b) => b.recommended)?.size_bytes ?? 0));
  const getting = isGetting(voice);
  const got = voice.getting["audio.cpp"];
  const received = (first?.download?.received ?? 0) + (got?.received ?? 0);
  const all = (first?.download?.size ?? 0) + (got?.size ?? 0);

  const tryIt = async () => {
    setTrying(true);
    setProblem("");
    try {
      await h.client?.tryVoice({ speaker: speaker?.id, person: draft.voice_person, speed: draft.voice_speed });
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    } finally {
      setTrying(false);
    }
  };

  return (
    <div className="voice-page">
      {!speaker && first && (
        <SettingRow
          name="Read answers aloud"
          hint={
            getting
              ? `${formatMegabytes(received)} of ${formatMegabytes(all)}. You can go on working meanwhile.`
              : `Gets the engine audio.cpp and the voice ${first.name}. After that, everything works without the internet.`
          }
        >
          <button
            type="button"
            className="btn primary"
            disabled={getting}
            onClick={() => void act(h.client?.changeVoiceModel(first.id, "get"))}
          >
            <Download size={14} /> {getting ? "Downloading…" : `Set it up, ${formatMegabytes(size)}`}
          </button>
        </SettingRow>
      )}
      {speaker && (
        <>
          <SettingRow wide name="Voice" hint="Reads the answers aloud. Hindi text gets a Hindi voice by itself.">
            {(id) => (
              <div className="field-row wrap">
                {speakers.length > 1 && (
                  <select
                    className="input-line"
                    aria-label="Voice model"
                    value={speaker.id}
                    onChange={(e) => set({ voice_speaker: e.target.value, voice_person: "" })}
                  >
                    {speakers.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name}
                      </option>
                    ))}
                  </select>
                )}
                <select
                  id={id}
                  className="input-line"
                  value={speaker.people.some((p) => p.id === draft.voice_person) ? draft.voice_person : speaker.people[0]?.id}
                  onChange={(e) => set({ voice_person: e.target.value })}
                >
                  <People model={speaker} />
                </select>
                <button type="button" className="btn" disabled={trying} onClick={() => void tryIt()}>
                  <Volume2 size={14} /> {trying ? "Speaking…" : "Listen to it"}
                </button>
              </div>
            )}
          </SettingRow>
          {problem && (
            <p className="error-text" role="alert">
              {problem}
            </p>
          )}
          <SettingRow name="Speed" hint={`${draft.voice_speed.toFixed(2)}×`}>
            {(id) => (
              <input
                id={id}
                type="range"
                className="ui-range"
                min={0.7}
                max={1.5}
                step={0.05}
                value={draft.voice_speed}
                onChange={(e) => set({ voice_speed: Number(e.target.value) })}
              />
            )}
          </SettingRow>
          <SettingRow name="Say when the app needs you" hint="In voice mode, it says aloud when a permission or an answer is needed.">
            <Switch label="Say when the app needs you" on={draft.voice_cues} onChange={(on) => set({ voice_cues: on })} />
          </SettingRow>
        </>
      )}
      <SettingRow
        name="Listening"
        hint={
          listener
            ? listener.about
            : "To talk to the app, get a listening model. Moonshine Tiny (60 MB) is quick in English, Whisper knows 99 languages."
        }
      >
        {listeners.length > 0 && listener ? (
          <select
            className="input-line"
            aria-label="Listening model"
            value={listener.id}
            onChange={(e) => set({ voice_listener: e.target.value })}
          >
            {listeners.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
              </option>
            ))}
          </select>
        ) : (
          <button type="button" className="btn" onClick={onModels}>
            Get a model
          </button>
        )}
      </SettingRow>
      {listener && (
        <>
          {listener.engine === "whisper.cpp" && (
            <SettingRow name="You speak" hint="It is quicker and more exact when it knows the language.">
              {(id) => (
                <select
                  id={id}
                  className="input-line"
                  value={draft.voice_language}
                  onChange={(e) => set({ voice_language: e.target.value })}
                >
                  {LANGUAGES.map(([code, name]) => (
                    <option key={code} value={code}>
                      {name}
                    </option>
                  ))}
                </select>
              )}
            </SettingRow>
          )}
          <SettingRow name="Pause before sending" hint={`After ${(draft.voice_pause_ms / 1000).toFixed(1)} seconds of silence, your words are sent.`}>
            {(id) => (
              <input
                id={id}
                type="range"
                className="ui-range"
                min={500}
                max={3000}
                step={100}
                value={draft.voice_pause_ms}
                onChange={(e) => set({ voice_pause_ms: Number(e.target.value) })}
              />
            )}
          </SettingRow>
        </>
      )}
      <SettingRow name="Voices, listening models and engines" hint="Download more, delete, and update them under Models, Voice.">
        <button type="button" className="btn" onClick={onModels}>
          Open Models, Voice
        </button>
      </SettingRow>
    </div>
  );
}
