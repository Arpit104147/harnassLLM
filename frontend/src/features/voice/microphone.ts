const RATE = 16_000; // what the listening models want

/** Turn sound of any rate into 16 bit numbers, 16,000 a second. */
export function toPcm(samples: Float32Array, rate: number): ArrayBuffer {
  const step = rate / RATE;
  const out = new Int16Array(Math.floor(samples.length / step));
  for (let i = 0; i < out.length; i++) {
    const from = Math.floor(i * step);
    const to = Math.max(from + 1, Math.min(samples.length, Math.floor((i + 1) * step)));
    let sum = 0;
    for (let k = from; k < to; k++) sum += samples[k];
    out[i] = Math.max(-1, Math.min(1, sum / (to - from))) * 32767;
  }
  return out.buffer;
}

/**
 * Listen to the microphone through the window. Only for systems where the app has no program of the
 * system for it, which are Windows and macOS. Returns how to stop.
 */
export async function listen(onSound: (pcm: ArrayBuffer) => void): Promise<() => void> {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("This window cannot use a microphone.");
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
  });
  const context = new AudioContext();
  const source = context.createMediaStreamSource(stream);
  // Old, but it works in every window without a file of its own
  const taker = context.createScriptProcessor(4096, 1, 1);
  taker.onaudioprocess = (event) => onSound(toPcm(event.inputBuffer.getChannelData(0), context.sampleRate));
  source.connect(taker);
  taker.connect(context.destination);
  return () => {
    taker.disconnect();
    source.disconnect();
    for (const track of stream.getTracks()) track.stop();
    void context.close();
  };
}
