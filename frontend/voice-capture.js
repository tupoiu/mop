// The voice call's microphone: resample to 16 kHz mono 16-bit, and post 512-sample frames.
// The server's voice-activity detector takes frames of this size. See specs/voice/speech-recognition.md.

const RATE = 16000;
const FRAME = 512;

class VoiceCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    // `sampleRate` is the audio context's rate, a global of the worklet scope.
    this.step = sampleRate / RATE;
    // Where the next output sample falls, in input samples from the start of the block.
    this.pos = 0;
    this.out = new Int16Array(FRAME);
    this.n = 0;
  }

  process(inputs) {
    const input = inputs[0] && inputs[0][0];
    if (!input) return true;
    while (this.pos < input.length) {
      const i = Math.floor(this.pos);
      const next = i + 1 < input.length ? input[i + 1] : input[i];
      const sample = input[i] + (next - input[i]) * (this.pos - i);
      this.out[this.n++] = Math.max(-32768, Math.min(32767, Math.round(sample * 32767)));
      if (this.n === FRAME) {
        this.port.postMessage(this.out.buffer, [this.out.buffer]);
        this.out = new Int16Array(FRAME);
        this.n = 0;
      }
      this.pos += this.step;
    }
    this.pos -= input.length;
    return true;
  }
}

registerProcessor("voice-capture", VoiceCapture);
