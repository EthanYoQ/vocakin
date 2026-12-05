declare module "@met4citizen/headaudio/dist/headaudio.min.mjs" {
  export class HeadAudio extends AudioWorkletNode {
    constructor(ctx: AudioContext, options?: { visemeMinMs?: number } | null);
    loadModel(url: string, reset?: boolean): Promise<void>;
    update(dtMs: number): void;
    onvalue: ((key: string, value: number) => void) | null;
  }
}
