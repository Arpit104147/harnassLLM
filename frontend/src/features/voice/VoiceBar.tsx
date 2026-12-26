import { MicOff, Square, Volume2, VolumeX, X } from "lucide-react";
import type { VoiceState } from "./useVoice";

const STAGE_LABELS = {
  idle: "Ready",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
  working: "Working",
} as const;

export function VoiceBar({ voice }: { voice: VoiceState }) {
  if (!voice.active) return null;

  return (
    <div className={`v049-voice-bar stage-${voice.stage}`} role="region" aria-label="Voice mode">
      <div className="v049-voice-orb" aria-hidden="true">
        <span style={{ transform: `scale(${1 + voice.level * 0.45})` }} />
      </div>
      <div className="v049-voice-meta">
        <div className="field-row">
          <strong className="v049-voice-stage">{STAGE_LABELS[voice.stage]}</strong>
          <button
            type="button"
            className="ghost-btn v049-pill-btn"
            onClick={() =>
              voice.setCaptureMode(voice.captureMode === "hands_free" ? "push_to_talk" : "hands_free")
            }
          >
            {voice.captureMode === "hands_free" ? "Hands-free" : "Push-to-talk"}
          </button>
        </div>
        <span className="v049-voice-transcript muted">
          {voice.error || voice.partialText || "Speak anytime — answers type and speak simultaneously."}
        </span>
      </div>
      <div className="v049-voice-actions">
        {voice.stage === "speaking" && (
          <button type="button" className="btn small" onClick={voice.interrupt} aria-label="Interrupt speech">
            <Square size={12} /> Interrupt
          </button>
        )}
        <button
          type="button"
          className="ghost-btn"
          aria-label={voice.muted ? "Unmute voice output" : "Mute voice output"}
          onClick={voice.toggleMute}
        >
          {voice.muted ? <VolumeX size={15} /> : <Volume2 size={15} />}
        </button>
        <button type="button" className="ghost-btn" aria-label="Turn off voice mode" onClick={voice.stop}>
          {voice.stage === "listening" ? <X size={15} /> : <MicOff size={15} />}
        </button>
      </div>
    </div>
  );
}
