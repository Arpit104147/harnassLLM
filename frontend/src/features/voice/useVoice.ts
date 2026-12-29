import { useCallback, useEffect, useRef, useState } from "react";
import type { HarnassClient } from "../../api/client";
import type { VoiceCommand } from "../../api/v049";
import { VoiceLine, type VoiceEvent } from "./line";
import { listen } from "./microphone";

export interface VoiceState {
  /** Voice mode: answers are read out while they are written, and the app listens when it can. */
  active: boolean;
  /** Which answer from earlier is being read out. */
  reading: string | null;
  speaking: boolean;
  listens: boolean;
  talking: boolean;
  /** What is being said, by the user or by the app. */
  words: string;
  level: number;
  problem: string;
  toggle: () => void;
  stop: () => void;
  /** Stop speaking, but stay in voice mode. */
  quiet: () => void;
  read: (id: string, text: string) => void;
  /** The next piece of the answer that is being written. */
  answer: (text: string, first: boolean) => void;
  endAnswer: () => void;
  notice: (text: string) => void;
}

/** The line to the app, which speaks and listens. The window only shows it. */
export function useVoice({
  client,
  onSaid,
  onMissing,
}: {
  client: HarnassClient | null;
  onSaid: (text: string) => void;
  /** There is no voice on this computer yet. */
  onMissing: () => void;
}): VoiceState {
  const [active, setActive] = useState(false);
  const [reading, setReading] = useState<string | null>(null);
  const [speaking, setSpeaking] = useState(false);
  const [listens, setListens] = useState(false);
  const [talking, setTalking] = useState(false);
  const [words, setWords] = useState("");
  const [level, setLevel] = useState(0);
  const [problem, setProblem] = useState("");

  const line = useRef<VoiceLine | null>(null);
  const microphone = useRef<(() => void) | null>(null);
  const now = useRef({ active: false, onSaid, onMissing });
  now.current.onSaid = onSaid;
  now.current.onMissing = onMissing;

  const hangUp = useCallback(() => {
    microphone.current?.();
    microphone.current = null;
    const open = line.current;
    line.current = null;
    open?.close();
    now.current.active = false;
    setActive(false);
    setReading(null);
    setSpeaking(false);
    setTalking(false);
    setLevel(0);
    setWords("");
  }, []);

  const send = useCallback((what: VoiceCommand) => line.current?.send(what), []);

  const fromWindow = useCallback(async (open: VoiceLine) => {
    try {
      const stop = await listen((pcm) => open.sound(pcm));
      if (line.current === open && now.current.active) microphone.current = stop;
      else stop();
    } catch {
      setProblem("The microphone cannot be used. Allow it for this app in the settings of your system.");
    }
  }, []);

  /** Open the line if it is closed, and go on when the app has said what it can do. */
  const withLine = useCallback(
    (go: (ready: Extract<VoiceEvent, { type: "ready" }>, open: VoiceLine) => void) => {
      if (!client) return;
      setProblem("");
      line.current?.close();
      const take = (event: VoiceEvent) => {
        if (line.current !== open) return;
        if (event.type === "ready") go(event, open);
        else if (event.type === "speaking") {
          setSpeaking(true);
          setWords(event.text);
        } else if (event.type === "quiet") {
          setSpeaking(false);
          setReading(null);
          setWords("");
          if (!now.current.active) hangUp();
        } else if (event.type === "level") {
          setLevel(event.level);
          setTalking(event.talking);
        } else if (event.type === "failed") setProblem(event.message);
        else if (event.type === "heard") {
          setProblem("");
          setWords(event.final ? "" : event.text);
          if (event.final) now.current.onSaid(event.text);
        }
      };
      const open = new VoiceLine(client, take, () => line.current === open && hangUp());
      line.current = open;
    },
    [client, hangUp],
  );

  const toggle = useCallback(() => {
    if (now.current.active) return hangUp();
    withLine((ready, open) => {
      if (!ready.speaks && !ready.listens) {
        hangUp();
        now.current.onMissing();
        return;
      }
      now.current.active = true;
      setActive(true);
      setListens(ready.listens);
      if (!ready.listens) return;
      open.send({ type: "listen", on: true });
      if (ready.records === "window") void fromWindow(open);
    });
  }, [fromWindow, hangUp, withLine]);

  const read = useCallback(
    (id: string, text: string) => {
      const say = () => {
        setReading(id);
        send({ type: "say", text });
      };
      if (now.current.active) return say();
      withLine((ready) => {
        if (ready.speaks) return say();
        hangUp();
        now.current.onMissing();
      });
    },
    [hangUp, send, withLine],
  );

  const quiet = useCallback(() => send({ type: "stop" }), [send]);
  const answer = useCallback((text: string, first: boolean) => send({ type: "answer", text, first }), [send]);
  const endAnswer = useCallback(() => send({ type: "answer_end" }), [send]);
  const notice = useCallback((text: string) => send({ type: "notice", text }), [send]);

  useEffect(() => hangUp, [hangUp]);

  return {
    active, reading, speaking, listens, talking, words, level, problem,
    toggle, stop: hangUp, quiet, read, answer, endAnswer, notice,
  };
}
