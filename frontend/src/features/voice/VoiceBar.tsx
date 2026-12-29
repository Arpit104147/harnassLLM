import { Square, X } from "lucide-react";
import type { VoiceState } from "./useVoice";

/** What voice mode does right now, above the message box. */
export function VoiceBar({ voice, busy }: { voice: VoiceState; busy: boolean }) {
  if (!voice.active) return null;
  const stage = voice.speaking ? "Speaking" : busy ? "Thinking" : voice.listens ? "Listening" : "Reads answers aloud";
  const hint = voice.listens
    ? "Say something. A pause sends it."
    : "To talk to the app as well, get a listening model under Models, Voice.";
  return (
    <div className={`voice-bar ${voice.speaking ? "speaking" : ""}`} role="region" aria-label="Voice mode">
      <span className="voice-dot" aria-hidden="true">
        <span style={{ transform: `scale(${1 + (voice.speaking ? 0.3 : voice.level * 0.8)})` }} />
      </span>
      <div className="voice-words">
        <strong role="status">{stage}</strong>
        {voice.problem ? (
          <small className="error-text" role="alert">
            {voice.problem}
          </small>
        ) : (
          <small className="muted">{voice.words || (busy ? "" : hint)}</small>
        )}
      </div>
      {voice.speaking && (
        <button type="button" className="btn small" onClick={voice.quiet}>
          <Square size={12} /> Stop speaking
        </button>
      )}
      <button type="button" className="ghost-btn" aria-label="Turn off voice mode" title="Turn off voice mode" onClick={voice.stop}>
        <X size={15} />
      </button>
    </div>
  );
}
