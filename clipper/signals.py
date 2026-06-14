"""Audio-energy analysis: find loud/high-energy moments (action, hype, laughter).

Used alongside the transcript picker so we also catch viral moments that have
little or no speech — gunfire, clutch plays, crowd reactions, etc."""
import wave

import numpy as np


def load_rms(wav_path: str, win: float = 1.0):
    """Return (times, rms_values) at `win`-second resolution from a mono 16k wav."""
    with wave.open(wav_path, "rb") as wf:
        sr = wf.getframerate()
        n = wf.getnframes()
        raw = wf.readframes(n)
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if data.size == 0:
        return np.array([]), np.array([])
    step = max(1, int(sr * win))
    times, vals = [], []
    for i in range(0, len(data), step):
        chunk = data[i : i + step]
        if chunk.size == 0:
            continue
        times.append(i / sr)
        vals.append(float(np.sqrt(np.mean(chunk * chunk))))
    return np.array(times), np.array(vals)


def energy_peaks(wav_path: str, min_gap: float = 25.0, k: float = 1.3, max_peaks: int = 30):
    """Find the loudest, well-separated moments.

    Returns [{time, energy}] sorted loudest-first. energy is normalized 0..1.
    min_gap keeps peaks from clustering; k sets the loudness threshold in stddevs.
    """
    times, vals = load_rms(wav_path)
    if vals.size == 0:
        return []
    thr = vals.mean() + k * vals.std()
    lo, hi = float(vals.min()), float(vals.max())
    span = (hi - lo) or 1.0

    peaks = []
    for idx in np.argsort(vals)[::-1]:
        v = vals[idx]
        if v < thr:
            break
        t = float(times[idx])
        if all(abs(t - p["time"]) >= min_gap for p in peaks):
            peaks.append({"time": t, "energy": (v - lo) / span})
        if len(peaks) >= max_peaks:
            break
    return peaks
