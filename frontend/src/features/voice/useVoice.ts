import { useCallback, useEffect, useRef, useState } from "react";

export type VoiceStage = "idle" | "listening" | "thinking" | "speaking" | "working";
export type VoiceCaptureMode = "hands_free" | "push_to_talk";

export interface VoiceState {
  active: boolean;
  muted: boolean;
  captureMode: VoiceCaptureMode;
  stage: VoiceStage;
  partialText: string;
  level: number;
  error: string;
  start: () => void;
  stop: () => void;
  toggle: () => void;
  toggleMute: () => void;
  setCaptureMode: (mode: VoiceCaptureMode) => void;
  interrupt: () => void;
  feedDelta: (delta: string) => void;
  finishTurn: () => void;
  announceCue: (key: string, fallbackText?: string) => void;
}

function playPcmChime(base64: string, ctxRef: React.MutableRefObject<AudioContext | null>) {
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = ctxRef.current ?? new AudioCtx();
    ctxRef.current = ctx;
    const bin = atob(base64);
    const len = Math.floor(bin.length / 2);
    const buf = ctx.createBuffer(1, len, 16000);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < len; i++) {
      const lo = bin.charCodeAt(i * 2);
      const hi = bin.charCodeAt(i * 2 + 1);
      const s = (hi << 8) | lo;
      ch[i] = (s >= 0x8000 ? s - 0x10000 : s) / 32768;
    }
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    src.start();
  } catch {
    // Ignore audio decode restrictions in headless browsers
  }
}

export function useVoice({
  wsUrl,
  speed = 1.0,
  cuesEnabled = true,
  silenceMs = 400,
  onTranscriptFinal,
  onBargeIn,
}: {
  wsUrl: string | null;
  speed?: number;
  cuesEnabled?: boolean;
  silenceMs?: number;
  onTranscriptFinal: (text: string) => void;
  onBargeIn?: () => void;
}): VoiceState {
  const [active, setActive] = useState(false);
  const [muted, setMuted] = useState(false);
  const [captureMode, setCaptureMode] = useState<VoiceCaptureMode>("hands_free");
  const [stage, setStage] = useState<VoiceStage>("idle");
  const [partialText, setPartialText] = useState("");
  const [level, setLevel] = useState(0);
  const [error, setError] = useState("");

  const wsRef = useRef<WebSocket | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const speechGenRef = useRef(0);
  const speakQueueRef = useRef<string[]>([]);
  const speakingRef = useRef(false);
  const chimeRef = useRef<string>("");
  const recRef = useRef<{ stop: () => void } | null>(null);
  const silenceTimerRef = useRef<number | null>(null);
  const latestFinalRef = useRef("");
  const onFinalRef = useRef(onTranscriptFinal);
  const onBargeRef = useRef(onBargeIn);
  onFinalRef.current = onTranscriptFinal;
  onBargeRef.current = onBargeIn;

  const stopSpeaking = useCallback(() => {
    speechGenRef.current += 1;
    speakQueueRef.current = [];
    speakingRef.current = false;
    try {
      window.speechSynthesis?.cancel();
    } catch {
      // ignore
    }
  }, []);

  const pumpSpeech = useCallback(() => {
    if (speakingRef.current || muted || speakQueueRef.current.length === 0) return;
    if (typeof window === "undefined" || !("speechSynthesis" in window)) {
      speakQueueRef.current = [];
      return;
    }
    const text = speakQueueRef.current.shift();
    if (!text) return;
    const gen = speechGenRef.current;
    speakingRef.current = true;
    setStage("speaking");
    const utt = new SpeechSynthesisUtterance(text);
    utt.rate = Math.max(0.7, Math.min(1.5, speed));
    utt.onend = () => {
      if (speechGenRef.current !== gen) return;
      speakingRef.current = false;
      if (speakQueueRef.current.length > 0) {
        pumpSpeech();
      } else {
        setStage(active ? "listening" : "idle");
      }
    };
    utt.onerror = () => {
      if (speechGenRef.current !== gen) return;
      speakingRef.current = false;
      pumpSpeech();
    };
    window.speechSynthesis.speak(utt);
  }, [active, muted, speed]);

  const enqueueClause = useCallback(
    (text: string) => {
      const cleaned = text.trim();
      if (!cleaned || muted) return;
      speakQueueRef.current.push(cleaned);
      pumpSpeech();
    },
    [muted, pumpSpeech],
  );

  const interrupt = useCallback(() => {
    stopSpeaking();
    wsRef.current?.readyState === WebSocket.OPEN &&
      wsRef.current.send(JSON.stringify({ type: "barge_in" }));
    onBargeRef.current?.();
    if (active) setStage("listening");
  }, [active, stopSpeaking]);

  const dispatchFinal = useCallback((text: string) => {
    const trimmed = text.trim();
    if (!trimmed) return;
    latestFinalRef.current = "";
    setPartialText("");
    if (chimeRef.current) playPcmChime(chimeRef.current, audioCtxRef);
    setStage("thinking");
    onFinalRef.current(trimmed);
  }, []);

  const stop = useCallback(() => {
    setActive(false);
    setStage("idle");
    setPartialText("");
    setLevel(0);
    if (silenceTimerRef.current) {
      window.clearTimeout(silenceTimerRef.current);
      silenceTimerRef.current = null;
    }
    recRef.current?.stop();
    recRef.current = null;
    stopSpeaking();
    wsRef.current?.close();
    wsRef.current = null;
  }, [stopSpeaking]);

  const start = useCallback(() => {
    setError("");
    setActive(true);
    setStage("listening");

    if (wsUrl) {
      try {
        const ws = new WebSocket(wsUrl);
        ws.onmessage = (ev) => {
          try {
            const msg = JSON.parse(String(ev.data)) as Record<string, unknown>;
            if (msg.type === "ready" && typeof msg.chime_pcm_b64 === "string") {
              chimeRef.current = msg.chime_pcm_b64;
            } else if (msg.type === "speak_clause" && typeof msg.text === "string") {
              enqueueClause(msg.text);
            } else if (msg.type === "cue" && typeof msg.text === "string" && cuesEnabled) {
              if (typeof msg.pcm_b64 === "string") playPcmChime(msg.pcm_b64, audioCtxRef);
              enqueueClause(msg.text);
            } else if (msg.type === "speech_start") {
              if (speakingRef.current) interrupt();
            }
          } catch {
            // ignore malformed frame
          }
        };
        ws.onerror = () => setError("Voice WebSocket unavailable; using local browser voice.");
        wsRef.current = ws;
      } catch {
        setError("Could not connect to voice service.");
      }
    }

    // Live partial recognition via Web Speech API where available (instant feedback while speaking)
    const SpeechRec =
      (window as unknown as { SpeechRecognition?: new () => any; webkitSpeechRecognition?: new () => any })
        .SpeechRecognition ||
      (window as unknown as { webkitSpeechRecognition?: new () => any }).webkitSpeechRecognition;
    if (SpeechRec) {
      try {
        const rec = new SpeechRec();
        rec.continuous = true;
        rec.interimResults = true;
        rec.onresult = (event: any) => {
          if (speakingRef.current) interrupt();
          let interim = "";
          let finalized = "";
          for (let i = event.resultIndex; i < event.results.length; i++) {
            const res = event.results[i];
            const piece = res[0]?.transcript ?? "";
            if (res.isFinal) finalized += piece;
            else interim += piece;
          }
          if (finalized) {
            latestFinalRef.current = `${latestFinalRef.current} ${finalized}`.trim();
          }
          setPartialText(`${latestFinalRef.current} ${interim}`.trim());
          setLevel(0.75);
          if (silenceTimerRef.current) window.clearTimeout(silenceTimerRef.current);
          if (captureMode === "hands_free") {
            silenceTimerRef.current = window.setTimeout(() => {
              const combined = `${latestFinalRef.current} ${interim}`.trim();
              if (combined) dispatchFinal(combined);
              setLevel(0.1);
            }, silenceMs);
          }
        };
        rec.onerror = () => {
          // Keep voice bar active for simultaneous TTS replies even without browser mic
        };
        rec.start();
        recRef.current = rec;
      } catch {
        // Ignore unsupported browser speech recognition
      }
    }
  }, [captureMode, cuesEnabled, dispatchFinal, enqueueClause, interrupt, silenceMs, wsUrl]);

  const toggle = useCallback(() => {
    if (active) stop();
    else start();
  }, [active, start, stop]);

  const toggleMute = useCallback(() => {
    setMuted((prev) => {
      if (!prev) stopSpeaking();
      return !prev;
    });
  }, [stopSpeaking]);

  const feedDelta = useCallback(
    (delta: string) => {
      if (!active || !delta) return;
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: "llm_delta", text: delta, gen: speechGenRef.current }));
      }
    },
    [active],
  );

  const finishTurn = useCallback(() => {
    if (!active) return;
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "llm_end", gen: speechGenRef.current }));
    } else if (!speakingRef.current) {
      setStage("listening");
    }
  }, [active]);

  const announceCue = useCallback(
    (key: string, fallbackText?: string) => {
      if (!active || !cuesEnabled || muted) return;
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: "cue", key }));
      } else if (fallbackText) {
        enqueueClause(fallbackText);
      }
    },
    [active, cuesEnabled, enqueueClause, muted],
  );

  useEffect(() => () => stop(), [stop]);

  return {
    active,
    muted,
    captureMode,
    stage,
    partialText,
    level,
    error,
    start,
    stop,
    toggle,
    toggleMute,
    setCaptureMode,
    interrupt,
    feedDelta,
    finishTurn,
    announceCue,
  };
}
