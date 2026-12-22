// The AudioContext resamples to 16 kHz. The node has a silent output.
class VoiceCapture extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0]?.[0];
    if (channel) {
      const pcm = new Int16Array(channel.length);
      for (let i = 0; i < channel.length; i++) {
        pcm[i] = Math.max(-32768, Math.min(32767, Math.round(channel[i] * 32768)));
      }
      this.port.postMessage(pcm, [pcm.buffer]);
    }
    return true;
  }
}
registerProcessor("voice-capture", VoiceCapture);
