/* AudioWorklet output stays silent locally. The input is sent as 20 ms PCM16 frames. */
class ElderCamMicrophone extends AudioWorkletProcessor {
  constructor({ processorOptions }) {
    super();
    this.rate = processorOptions.sampleRate;
    this.frame = new Int16Array(this.rate / 50);
    this.offset = 0;
    this.phase = 0;
    this.sum = 0;
    this.count = 0;
  }
  process(inputs) {
    const samples = inputs[0][0];
    if (!samples) return true;
    for (const sample of samples) {
      this.sum += sample;
      this.count++;
      this.phase += this.rate;
      if (this.phase >= sampleRate) {
        const clipped = Math.max(-1, Math.min(this.sum / this.count, 1));
        while (this.phase >= sampleRate) {
          this.phase -= sampleRate;
          this.frame[this.offset++] = clipped < 0 ? clipped * 32768 : clipped * 32767;
          if (this.offset === this.frame.length) {
            this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
            this.frame = new Int16Array(this.rate / 50);
            this.offset = 0;
          }
        }
        this.sum = 0;
        this.count = 0;
      }
    }
    return true;
  }
}
registerProcessor('eldercam-microphone', ElderCamMicrophone);
