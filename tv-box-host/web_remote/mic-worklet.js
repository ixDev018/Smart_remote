class RemotePlusMicProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._chunkSize = 960; // ~20 ms at 48 kHz
    this._buf = new Int16Array(this._chunkSize);
    this._offset = 0;
    this._gain = 1.0;
    this._muted = false;

    this.port.onmessage = (event) => {
      const msg = event.data;
      if (!msg) return;
      if (typeof msg.gain === "number") this._gain = msg.gain;
      if (typeof msg.muted === "boolean") this._muted = msg.muted;
    };
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel || channel.length === 0) return true;

    for (let i = 0; i < channel.length; i++) {
      const s = this._muted ? 0 : Math.max(-1, Math.min(1, channel[i] * this._gain));
      this._buf[this._offset++] = s < 0 ? s * 0x8000 : s * 0x7fff;

      if (this._offset >= this._chunkSize) {
        let sumSq = 0;
        for (let k = 0; k < this._chunkSize; k++) {
          const n = this._buf[k] / 32768;
          sumSq += n * n;
        }
        const rms = Math.min(1, Math.sqrt(sumSq / this._chunkSize) * 3.5);
        const out = this._buf;
        this._buf = new Int16Array(this._chunkSize);
        this._offset = 0;
        this.port.postMessage({ pcm: out.buffer, rms }, [out.buffer]);
      }
    }
    return true;
  }
}

registerProcessor("remoteplus-mic-processor", RemotePlusMicProcessor);
