/* AudioWorklet output stays silent locally. The input is sent as 20 ms PCM16 frames. */
class ElderCamMicrophone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Int16Array(sampleRate / 50);
    this.offset = 0;
  }
  process(inputs) {
    const samples = inputs[0][0];
    if (!samples) return true;
    for (const sample of samples) {
      const clipped = Math.max(-1, Math.min(sample, 1));
      this.frame[this.offset++] = clipped < 0 ? clipped * 32768 : clipped * 32767;
      if (this.offset === this.frame.length) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
        this.frame = new Int16Array(sampleRate / 50);
        this.offset = 0;
      }
    }
    return true;
  }
}
registerProcessor('eldercam-microphone', ElderCamMicrophone);
