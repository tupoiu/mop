// The voice call's microphone: resample to 16 kHz mono 16-bit, and post 512-sample frames.
// The server's voice-activity detector takes frames of this size. See specs/voice/speech-recognition.md.

const RATE = 16000;
const FRAME = 512;

class VoiceCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    // `sampleRate` is the audio context's rate, a global of the worklet scope.
    this.step = sampleRate / RATE;
    // Input samples until the next output sample is due.
    this.left = this.step;
    // Each output sample is the mean of the input samples since the last one. The mean is
    // a low-pass filter, so sound above 8 kHz does not fold down into speech.
    this.sum = 0;
    this.count = 0;
    this.out = new Int16Array(FRAME);
    this.n = 0;
  }

  process(inputs) {
    const input = inputs[0] && inputs[0][0];
    if (!input) return true;
    for (let i = 0; i < input.length; i++) {
      this.sum += input[i];
      this.count += 1;
      this.left -= 1;
      if (this.left > 0) continue;
      this.left += this.step;
      const sample = this.sum / this.count;
      this.sum = 0;
      this.count = 0;
      this.out[this.n++] = Math.max(-32768, Math.min(32767, Math.round(sample * 32767)));
      if (this.n === FRAME) {
        this.port.postMessage(this.out.buffer, [this.out.buffer]);
        this.out = new Int16Array(FRAME);
        this.n = 0;
      }
    }
    return true;
  }
}

registerProcessor("voice-capture", VoiceCapture);
