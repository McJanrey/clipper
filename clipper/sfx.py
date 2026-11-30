"""Generated sound-effect pack: synthesised with ffmpeg lavfi on first use, cached as WAV.

No downloads. A generator failure returns None from path_for, so a render skips that sfx."""
import os
import re
import subprocess
import tempfile

SR = 48000
PEAK_DB = -3.0

# id -> (name, category, duration s, filter_complex producing [out])
_N = f"r={SR}"
SOUNDS = {
    "whoosh": ("Whoosh", "whoosh", 0.5,
               f"anoisesrc=d=0.5:c=pink:{_N}:a=0.9,highpass=f=250,lowpass=f=1800,"
               "afade=t=in:d=0.3:curve=qsin,afade=t=out:st=0.25:d=0.25:curve=qsin[lo];"
               f"anoisesrc=d=0.5:c=white:{_N}:a=0.5:seed=3,highpass=f=2500,lowpass=f=9000,"
               "afade=t=in:d=0.4,afade=t=out:st=0.35:d=0.15[hi];"
               "[lo][hi]amix=inputs=2:normalize=0[out]"),
    "boom": ("Boom", "impact", 0.8,
             f"aevalsrc='0.9*exp(-4*t)*sin(2*PI*(45*t+5*(1-exp(-12*t))))':d=0.8:s={SR}[tone];"
             f"anoisesrc=d=0.8:c=brown:{_N}:a=0.8,lowpass=f=150,afade=t=out:d=0.3[nz];"
             "[tone][nz]amix=inputs=2:normalize=0[out]"),
    "pop": ("Pop", "pop", 0.1,
            f"aevalsrc='sin(2*PI*(700+1500*exp(-60*t))*t)*exp(-45*t)':d=0.1:s={SR}[out]"),
    "ding": ("Ding", "ding", 0.9,
             f"aevalsrc='0.6*exp(-4*t)*sin(2*PI*880*t)+0.3*exp(-7*t)*sin(2*PI*2429*t)"
             f"+0.15*exp(-11*t)*sin(2*PI*4752*t)':d=0.9:s={SR}[out]"),
    "riser": ("Riser", "riser", 1.5,
              f"aevalsrc='0.5*(t/1.5)*sin(2*PI*(200*t+400*t*t))':d=1.5:s={SR}[tone];"
              f"anoisesrc=d=1.5:c=white:{_N}:a=0.5:seed=5,highpass=f=1500,afade=t=in:d=1.4[nz];"
              "[tone][nz]amix=inputs=2:normalize=0[out]"),
    "record_scratch": ("Record scratch", "impact", 0.4,
                       f"aevalsrc='0.5*(2*mod(200*(1-exp(-6*t))+80*t,1)-1)+0.4*(random(0)*2-1)':d=0.4:s={SR},"
                       "bandpass=f=1800:width_type=h:w=3000[out]"),
}


def list_sounds():
    return [{"id": k, "name": v[0], "category": v[1], "dur": v[2]} for k, v in SOUNDS.items()]


def sfx_dir():
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, "Clipper", "sfx") if base else os.path.join(os.path.expanduser("~"), ".clipper", "sfx")


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def _generate(sid, out):
    _, _, dur, graph = SOUNDS[sid]
    fo = min(0.15, dur * 0.3)
    post = (f"[out]aformat=channel_layouts=stereo,afade=t=in:d=0.004,"
            f"afade=t=out:st={dur - fo:.3f}:d={fo:.3f}[post]")
    tmp = tempfile.mkdtemp(prefix="sfx_")
    raw = os.path.join(tmp, "raw.wav")
    try:
        r = _run(["ffmpeg", "-y", "-filter_complex", f"{graph};{post}", "-map", "[post]",
                  "-t", f"{dur:.3f}", "-ar", str(SR), "-c:a", "pcm_s16le", raw])
        if r.returncode:
            raise RuntimeError(r.stderr[-300:])
        # peak-normalise to PEAK_DB with a measured gain
        v = _run(["ffmpeg", "-i", raw, "-af", "volumedetect", "-f", "null", "-"])
        m = re.search(r"max_volume:\s*(-?[\d.]+) dB", v.stderr)
        gain = PEAK_DB - float(m.group(1)) if m else 0.0
        r = _run(["ffmpeg", "-y", "-i", raw, "-af", f"volume={gain:.2f}dB", "-c:a", "pcm_s16le", out + ".tmp.wav"])
        if r.returncode:
            raise RuntimeError(r.stderr[-300:])
        os.replace(out + ".tmp.wav", out)
    finally:
        for f in os.listdir(tmp):
            os.remove(os.path.join(tmp, f))
        os.rmdir(tmp)


def path_for(sid):
    """Path of the sound's WAV (generated on first use), or None if unknown or generation failed."""
    if sid not in SOUNDS:
        return None
    out = os.path.join(sfx_dir(), sid + ".wav")
    if os.path.isfile(out):
        return out
    try:
        os.makedirs(sfx_dir(), exist_ok=True)
        _generate(sid, out)
        return out
    except Exception as e:  # noqa: BLE001 - a missing sound must never kill a render
        print(f"[sfx] could not generate {sid}: {e}", flush=True)
        return None
