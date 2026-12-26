import { useCallback, useEffect, useState } from "react";
import { Download, Trash2, Volume2 } from "lucide-react";
import type { VoicePreset, VoiceStatus } from "../../api/v049";
import type { Harness } from "../../state/useHarness";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

export function VoicePage({ h, draft, set }: PageProps & { h: Harness }) {
  const [status, setStatus] = useState<VoiceStatus | null>(null);
  const [testMsg, setTestMsg] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!h.client) return;
    try {
      setStatus(await h.client.voiceStatus());
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [h.client]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!status?.downloading) return;
    const timer = window.setInterval(() => void load(), 800);
    return () => window.clearInterval(timer);
  }, [status?.downloading, load]);

  const install = async (preset: VoicePreset) => {
    if (!h.client) return;
    set({ voice_preset: preset });
    try {
      setStatus(await h.client.voiceInstall(preset));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const uninstall = async () => {
    if (!h.client || !window.confirm("Remove downloaded voice engine and models?")) return;
    try {
      setStatus(await h.client.voiceUninstall());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const runTest = async () => {
    if (!h.client) return;
    try {
      const res = await h.client.voiceTest();
      setTestMsg(res.message);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <>
      <SettingRow
        name="Voice engine (sherpa-onnx)"
        hint="Single offline CPU engine shared across Chat and Code modes (capped to <=3 CPU threads, nice +5)."
      >
        <div className="field-row">
          <span className="tag">{status?.installed ? "Installed" : "On-demand"}</span>
          {status?.installed && (
            <button type="button" className="btn small plain" onClick={() => void uninstall()}>
              <Trash2 size={13} /> Uninstall
            </button>
          )}
        </div>
      </SettingRow>

      {status?.downloading && (
        <div className="v049-voice-progress" role="status">
          <div className="progress-track">
            <div className="progress-fill" style={{ width: `${Math.round(status.progress * 100)}%` }} />
          </div>
          <span className="muted">{status.progress_label}</span>
        </div>
      )}

      {status?.presets && (
        <div className="v049-voice-presets" role="radiogroup" aria-label="Voice presets">
          {status.presets.map((preset) => (
            <div key={preset.id} className={`v049-preset-card ${draft.voice_preset === preset.id ? "selected" : ""}`}>
              <label className="v049-preset-label">
                <input
                  type="radio"
                  name="voice_preset"
                  checked={draft.voice_preset === preset.id}
                  onChange={() => set({ voice_preset: preset.id })}
                />
                <div>
                  <strong>{preset.name}</strong>
                  <p className="hint">{preset.description}</p>
                  <span className="muted">
                    ~{preset.approx_mb} MB download · ~{preset.ram_mb} MB RAM
                  </span>
                </div>
              </label>
              <button
                type="button"
                className="btn small"
                disabled={status.downloading}
                onClick={() => void install(preset.id)}
              >
                <Download size={13} /> {preset.installed ? "Ready" : "Download"}
              </button>
            </div>
          ))}
        </div>
      )}

      <SettingRow name="Speech speed" hint={`Current: ${draft.voice_speed.toFixed(2)}×`}>
        <input
          type="range"
          min={0.7}
          max={1.5}
          step={0.05}
          aria-label="Speech speed"
          value={draft.voice_speed}
          onChange={(e) => set({ voice_speed: Number(e.target.value) })}
        />
      </SettingRow>

      <SettingRow
        name="Silence pause before sending"
        hint={`${draft.voice_silence_ms} ms trailing pause ends your turn in Hands-free mode.`}
      >
        <input
          type="range"
          min={250}
          max={1500}
          step={50}
          aria-label="Silence pause"
          value={draft.voice_silence_ms}
          onChange={(e) => set({ voice_silence_ms: Number(e.target.value) })}
        />
      </SettingRow>

      <SettingRow
        name="Instant status cues"
        hint="Plays soft 0ms cues during slow prefill or tool calls so Voice Mode never feels stuck."
      >
        <input
          type="checkbox"
          aria-label="Enable status cues"
          checked={draft.voice_cues}
          onChange={(e) => set({ voice_cues: e.target.checked })}
        />
      </SettingRow>

      <div className="field-row">
        <button type="button" className="btn small" onClick={() => void runTest()}>
          <Volume2 size={13} /> Test voice engine
        </button>
        {testMsg && <span className="muted">{testMsg}</span>}
      </div>
      {(error || status?.error) && <p className="error-text">{error || status?.error}</p>}
    </>
  );
}
