// Keep channels separate until we have energy from both sides of the same
// audio block. The wire format remains one sample per input time step.
function rms(data: Float32Array, start: number, end: number) {
  let power = 0;
  for (let i = start; i < end; i++) power += data[i] * data[i];
  return Math.sqrt(power / (end - start));
}

function limit(value: number) {
  const magnitude = Math.abs(value);
  if (magnitude < 0.8) return value;
  return Math.sign(value) * (0.8 + 0.2 * Math.tanh((magnitude - 0.8) * 5));
}

export class DualSpeechMix {
  private room = 0.0015;
  private micEnvelope = 0;
  private desktopEnvelope = 0;
  private voiceHold = 0;
  private localGain = 1;
  private sharedGain = 1;

  constructor(private readonly rate: number) {}

  private targets(mic: number, desktop: number, seconds: number) {
    // Track steady room noise slowly. A pause or a quiet room must not
    // permanently duck the computer, even if the browser applies AGC.
    const rise = mic > this.room;
    this.room += (mic - this.room) * (1 - Math.exp(-seconds / (rise ? 3 : 0.07)));
    this.micEnvelope = Math.max(mic, this.micEnvelope * Math.exp(-seconds / 0.36));
    this.desktopEnvelope = Math.max(desktop, this.desktopEnvelope * Math.exp(-seconds / 0.28));
    const voiced = mic > Math.max(0.003, this.room * 2.3);
    this.voiceHold = voiced ? 0.20 : Math.max(0, this.voiceHold - seconds);
    if (!this.voiceHold) return [1, 1];

    // Raise soft near speech by at most 20 dB. Only reduce the competing
    // source while speaking, and keep it audible in the saved recording.
    const local = Math.max(1, Math.min(10, 0.10 / Math.max(this.micEnvelope, 0.001)));
    const shared = Math.min(1, Math.max(0.10, 0.016 / Math.max(this.desktopEnvelope, 0.001)));
    return [local, shared];
  }

  process(microphone: Float32Array, desktop: Float32Array) {
    const output = new Float32Array(microphone.length);
    // AudioWorklet and ScriptProcessor deliver different buffer sizes.
    const block = Math.max(1, Math.round(this.rate * 0.008));
    for (let offset = 0; offset < output.length; offset += block) {
      const end = Math.min(output.length, offset + block);
      const mic = rms(microphone, offset, end);
      const shared = rms(desktop, offset, end);
      const [localTarget, sharedTarget] = this.targets(mic, shared, (end - offset) / this.rate);
      const localStep = 1 - Math.exp(-1 / (this.rate * (localTarget < this.localGain ? 0.003 : 0.012)));
      const sharedStep = 1 - Math.exp(-1 / (this.rate * (sharedTarget < this.sharedGain ? 0.008 : 0.095)));
      for (let i = offset; i < end; i++) {
        this.localGain += (localTarget - this.localGain) * localStep;
        this.sharedGain += (sharedTarget - this.sharedGain) * sharedStep;
        output[i] = limit(microphone[i] * this.localGain + desktop[i] * this.sharedGain);
      }
    }
    return output;
  }
}
