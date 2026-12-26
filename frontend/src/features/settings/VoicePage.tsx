import { useCallback, useEffect, useState } from "react";
import { Check, Download, Trash2, Volume2 } from "lucide-react";
import type { VoicePreset, VoiceStatus } from "../../api/v049";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import type { Harness } from "../../state/useHarness";
import { Switch } from "../models/load/controls";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

export function VoicePage({ h, draft, set }: PageProps & { h: Harness }) {
  const [status, setStatus] = useState<VoiceStatus | null>(null);
  const [testMsg, setTestMsg] = useState("");
  const [confirmUninstall, setConfirmUninstall] = useState(false);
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
    if (!h.client) return;
    setConfirmUninstall(false);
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
    <div className="voice-page">
      <SettingRow
        name="Voice engine (sherpa-onnx)"
        hint="Single offline CPU engine shared across Chat and Code modes (capped to ≤3 CPU threads, nice +5)."
      >
        <div className="field-row">
          <span className={`tag ${status?.installed ? "voice-ready-tag" : ""}`}>
            {status?.installed ? "Installed" : "On-demand"}
          </span>
          {status?.installed && (
            <button type="button" className="btn small plain" onClick={() => setConfirmUninstall(true)}>
              <Trash2 size={13} />
              <span>Uninstall</span>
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
          {status.presets.map((preset) => {
            const selected = draft.voice_preset === preset.id;
            return (
              <div key={preset.id} className={`v049-preset-card ${selected ? "selected" : ""}`}>
                <label className="v049-preset-label">
                  <input
                    type="radio"
                    name="voice_preset"
                    className="ui-radio voice-radio"
                    checked={selected}
                    onChange={() => set({ voice_preset: preset.id })}
                  />
                  <div>
                    <strong>{preset.name}</strong>
                    <p className="hint">{preset.description}</p>
                    <span className="muted voice-meta">
                      ~{preset.approx_mb} MB download · ~{preset.ram_mb} MB RAM
                    </span>
                  </div>
                </label>
                <button
                  type="button"
                  className={`btn small ${preset.installed ? "plain voice-ready-btn" : "primary"}`}
                  disabled={status.downloading}
                  onClick={() => void install(preset.id)}
                >
                  {preset.installed ? <Check size={13} /> : <Download size={13} />}
                  <span>{preset.installed ? "Ready" : "Download"}</span>
                </button>
              </div>
            );
          })}
        </div>
      )}

      <SettingRow name="Speech speed" hint={`Current: ${draft.voice_speed.toFixed(2)}×`}>
        <input
          type="range"
          className="ui-range"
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
          className="ui-range"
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
        <Switch
          label="Enable status cues"
          on={draft.voice_cues}
          onChange={(next) => set({ voice_cues: next })}
        />
      </SettingRow>

      <div className="field-row voice-test-row">
        <button type="button" className="btn small" onClick={() => void runTest()}>
          <Volume2 size={14} />
          <span>Test voice engine</span>
        </button>
        {testMsg && <span className="muted">{testMsg}</span>}
      </div>
      {(error || status?.error) && <p className="error-text">{error || status?.error}</p>}
      {confirmUninstall && (
        <ConfirmDialog
          title="Uninstall voice engine"
          message="Remove the downloaded sherpa-onnx voice runtime and models? You can download them again anytime."
          confirmLabel="Uninstall"
          danger
          onConfirm={() => void uninstall()}
          onCancel={() => setConfirmUninstall(false)}
        />
      )}
    </div>
  );
}
