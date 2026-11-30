"""MJ's rule: no swearing in titles (not even censored)."""
from clipper import pick as P


def test_detects_swears_and_censored_forms():
    for t in ["What the Fuck", "WTF moment", "Kid's Going to Get His Ass Beat", "f*ck this", "Sh!t happens",
              "BULLSHIT CALL", "Damn that was close", "ASS Experience Goes Wrong"]:
        assert P.has_profanity(t), t


def test_clean_words_pass():
    for t in ["Classic Assist", "The Assistant", "Dickens Reading", "Hello Shiny Pokemon", "Scunthorpe United",
              "YouTuber Sued for Sabotage", "Hell Yeah Clutch"]:
        assert not P.has_profanity(t), t


def test_dedupe_titles_reasks_then_strips():
    clips = [{"title": "What the Fuck", "reason": "moistcr1tikal reacts to GTA 6 chaos"}]
    P.dedupe_titles(clips, "m", title_fn=lambda *a, **k: "GTA 6 Chaos Breaks Out")
    assert clips[0]["title"] == "GTA 6 Chaos Breaks Out"

    clips = [{"title": "Get His Ass Beat", "reason": "x"}]
    P.dedupe_titles(clips, "m", title_fn=lambda *a, **k: "Still Ass Title")
    assert not P.has_profanity(clips[0]["title"]) and clips[0]["title"]


def test_schedule_refuses_swear_title(tmp_path, monkeypatch):
    from clipper import ytstats as Y
    import pytest
    f = tmp_path / "c.mp4"
    f.write_bytes(b"x")
    monkeypatch.setattr(Y, "status", lambda: {"can_upload": True})
    with pytest.raises(Y.YTError, match="swear"):
        Y.schedule_short(str(f), "What the Fuck", "", "2099-01-01T00:00:00Z")
