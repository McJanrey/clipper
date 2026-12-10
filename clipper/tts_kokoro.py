"""Standalone TTS script, run BY PATH with the system Python that has kokoro-onnx (not the Clipper runtime):
    python tts_kokoro.py "text to say" out.wav
Writes a 24 kHz mono wav. Exit code 0 only when the file was written."""
import os
import sys

VOICE, SPEED = "am_michael", 1.05
MODELS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Clipper", "models")


def main(text, out_wav):
    from kokoro_onnx import Kokoro
    k = Kokoro(os.path.join(MODELS, "kokoro-v1.0.onnx"), os.path.join(MODELS, "voices-v1.0.bin"))
    samples, rate = k.create(text, voice=VOICE, speed=SPEED, lang="en-us")
    try:
        import soundfile as sf
        sf.write(out_wav, samples, rate)
    except ImportError:  # no soundfile: plain 16-bit wav
        import wave

        import numpy as np
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
        with wave.open(out_wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(rate))
            w.writeframes(pcm.tobytes())


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: tts_kokoro.py TEXT OUT_WAV")
    main(sys.argv[1], sys.argv[2])
