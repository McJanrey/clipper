"""Creator context in prompts, duplicate-title guard, predicted_score tracker column, calibration."""
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import detect, pick  # noqa: E402
from clipper import sources as S  # noqa: E402


# ---------- context string ----------
def test_context_live():
    c = pick.build_context(login="caseoh_", creator="CaseOh", game="Just Chatting",
                           title="LOSING MY MIND", notes="big dude\nfunny")
    assert c == ('Creator: CaseOh (twitch.tv/caseoh_). Category: Just Chatting. '
                 'Stream title: "LOSING MY MIND". Notes: big dude funny.')


def test_context_live_login_only():
    assert pick.build_context(login="caseoh_").startswith("Creator: caseoh_ (twitch.tv/caseoh_)")


def test_context_url_job_and_local():
    c = pick.build_context(creator="Some Channel", title="My video", title_label="Video title")
    assert c == 'Creator: Some Channel. Video title: "My video".'
    assert pick.build_context(creator="local file") == ""
    assert pick.build_context() == ""


def _capture(monkeypatch, response):
    seen = []

    def fake(prompt, *a, **k):
        seen.append(prompt)
        return response
    monkeypatch.setattr(pick, "_llm_json", fake)
    return seen


def test_prompts_include_creator_name(monkeypatch):
    seen = _capture(monkeypatch, {"title": "X Y Z", "score": 60})
    ctx = pick.build_context(creator="CaseOh", login="caseoh_", game="Just Chatting")
    pick.title_for("m", "one two three four five six seven", context=ctx)
    pick.judge_clip("m", "one two three four five six seven", context=ctx)
    assert len(seen) == 2
    for p in seen:
        assert "CaseOh" in p and "never say" in p
    assert "90-100" in seen[1]  # rubric reaches the judge prompt


def test_system_prompt_has_rubric_and_ask_has_context(monkeypatch):
    sent = {}

    class R:
        def read(self):
            return b'{"response": "{\\"clips\\": []}"}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(req, timeout=0):
        import json
        sent["prompt"] = json.loads(req.data)["prompt"]
        return R()
    monkeypatch.setattr(pick.urllib.request, "urlopen", fake_open)
    pick._ask("m", "[0.0] hi", 18, 60, 0.4, context="Creator: CaseOh.", avoid=["Old Title"])
    p = sent["prompt"]
    assert "1 in 20" in p and "below 60 = skip" in p and "most moments are 40-70" in p.lower()
    assert "Creator: CaseOh." in p and "Avoid these existing titles" in p and "Old Title" in p
    # no context -> prompt still fine
    pick._ask("m", "[0.0] hi", 18, 60, 0.4)
    assert "ABOUT THIS VIDEO" not in sent["prompt"]


def test_judge_spikes_passes_context_only_when_given():
    calls = []

    def j(model, snippet, context=None):
        calls.append(context)
        return None
    c = {"energy": 1.0, "_snippet": "a b c d e"}
    detect.judge_spikes([dict(c)], "m", judge=j, context="Creator: X.")
    assert calls == ["Creator: X."]


# ---------- duplicate titles ----------
def test_is_dupe_title():
    ex = ["He Rage Quits The Game"]
    assert pick.is_dupe_title("He Rage Quits The Game", ex)              # exact
    assert pick.is_dupe_title("he rage-quits the game!!! 😂", ex)         # case/punct/emoji
    assert pick.is_dupe_title("He Rage Quit The Game", ex)               # near dupe
    assert not pick.is_dupe_title("Chat Destroys His Lunch Order", ex)   # different
    assert not pick.is_dupe_title("", ex) and not pick.is_dupe_title("x", [])


def test_reask_then_ok():
    asked = []

    def fake(model, text, seed=0, context="", avoid=None, strong=False):
        asked.append((strong, list(avoid)))
        return "Totally Different Angle Here"
    clips = [{"title": "Old Title Here", "reason": "r"}]
    pick.dedupe_titles(clips, "m", existing=["Old Title Here"], context="c", title_fn=fake)
    assert clips[0]["title"] == "Totally Different Angle Here"
    assert asked == [(True, ["Old Title Here"])]


def test_fallback_from_clip_text_when_reask_still_dupe():
    fake = lambda *a, **k: "Old Title Here"  # noqa: E731
    clips = [{"title": "Old Title Here", "reason": "he finds a hidden basement behind the fridge"}]
    pick.dedupe_titles(clips, "m", existing=["Old Title Here"], title_fn=fake)
    t = clips[0]["title"]
    assert t != "Old Title Here" and "BASEMENT" in t.upper()
    assert not any(ch.isdigit() for ch in t)


def test_titles_unique_within_one_run_and_best_keeps_title():
    fake = lambda *a, **k: "Fresh Different Words Today"  # noqa: E731
    clips = [{"title": "Same Topic Moment"}, {"title": "Same Topic Moment!"}]
    pick.dedupe_titles(clips, "m", title_fn=fake)
    assert clips[0]["title"] == "Same Topic Moment"
    assert clips[1]["title"] == "Fresh Different Words Today"


def test_avoid_list_capped_at_30():
    block = pick._avoid_block([f"T{i}" for i in range(50)])
    assert "T49" in block and "T20" in block and "T19" not in block


# ---------- tracker predicted_score ----------
def test_old_tracker_csv_without_predicted_score_loads(tmp_path):
    with open(tmp_path / "tracker.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["clip_file", "source", "posted_url", "posted_date", "views", "likes", "subs_gained"])
        w.writerow(["j/01.mp4", "s", "https://y.com/s/1", "2026-01-01", "10", "1", "0"])
    rows = S.load_tracker(str(tmp_path))
    assert rows[0]["predicted_score"] == "" and rows[0]["views"] == "10"
    S._ensure_tracker_row(str(tmp_path), "j/02.mp4", "s", 83)
    rows = S.load_tracker(str(tmp_path))
    assert [r["predicted_score"] for r in rows] == ["", "83"]
    assert list(rows[0].keys())[:7] == S.TRACKER_FIELDS[:7]
    row, errs = S.update_tracker_row(str(tmp_path), {"clip_file": "j/01.mp4", "source": "s", "views": "50"})
    assert not errs and S.load_tracker(str(tmp_path))[1]["predicted_score"] == "83"


# ---------- calibration ----------
def _row(score, views, posted=True):
    return {"posted_url": "https://y.com/s/x" if posted else "", "views": str(views), "predicted_score": str(score)}


def test_spearman_ties_and_perfect():
    assert S.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1.0
    assert S.spearman([1, 2, 3, 4], [40, 30, 20, 10]) == -1.0
    assert S.spearman([1, 1, 2, 2], [5, 5, 9, 9]) == 1.0          # ties, still perfect
    assert S.spearman([1, 1, 1], [1, 2, 3]) is None               # no variation
    r = S.spearman([1, 2, 2, 3], [1, 3, 2, 4])                    # tie in x only
    assert 0.9 < r < 1.0


def test_calibration_bands_and_median():
    rows = [_row(95, 1000), _row(92, 3000), _row(80, 500), _row(76, 700), _row(78, 100),
            _row(65, 50), _row(40, 10), _row(30, 30), _row(55, 20), _row(61, 40),
            _row(99, 5, posted=False), {"posted_url": "u", "views": "", "predicted_score": "90"}]
    c = S.calibration(rows)
    by = {b["band"]: b for b in c["bands"]}
    assert c["posted"] == 10
    assert (by["90+"]["count"], by["90+"]["median_views"], by["90+"]["mean_views"]) == (2, 2000, 2000)
    assert (by["75-89"]["count"], by["75-89"]["median_views"]) == (3, 500)
    assert by["60-74"]["count"] == 2 and by["60-74"]["median_views"] == 45
    assert by["<60"]["count"] == 3
    assert c["rho"] is not None and c["rho"] > 0.5
    assert "did get more views" in c["verdict"]


def test_calibration_verdict_thresholds():
    few = S.calibration([_row(80, 10), _row(70, 5), _row(90, 20)])
    assert few["verdict"].startswith("Too few posted Shorts to judge yet (3 of 10 needed)")
    assert S.calibration([_row(80, 10)] * 3)["rho"] is None
    back = S.calibration([_row(100 - i * 5, 100 + i * 50) for i in range(10)])
    assert "backwards" in back["verdict"]
    flat = S.calibration([_row(50 + i, 100) for i in range(10)])
    assert "no pattern" in flat["verdict"]
    assert S.calibration([])["posted"] == 0


def test_score_title_prefers_specific_grounded_hooks():
    text = "she has had 27 jobs in the last year and her partner pays for everything"
    good = pick.score_title("Her Partner Had 27 JOBS!", text)
    assert good > pick.score_title("Crazy on the Bus", text)            # vague label
    assert good > pick.score_title("Her Partner Had 40 JOBS!", text)    # number not in the clip
    assert good > pick.score_title("Single Income Household BARELY Surviving", text)  # example echo
    assert good > pick.score_title("Partner", text)                     # too short


def test_title_for_picks_best_candidate(monkeypatch):
    _capture(monkeypatch, {"what": "x", "titles": ["Crazy Moment", "Her Partner Had 27 JOBS!"]})
    t = pick.title_for("m", "she has had 27 jobs in the last year and her partner pays", extra=["Wild Moment"])
    assert t == "Her Partner Had 27 JOBS!"
    _capture(monkeypatch, {})  # LLM gave nothing: the old title stands in
    t = pick.title_for("m", "she has had 27 jobs in the last year and her partner pays", extra=["Wild Moment"])
    assert t == "Wild Moment"


def test_ad_reads_are_detected():
    plug = ("we're continuing to do that with the Caleb Hammer Financial Services. Listen, now you got "
            "personal loans that you can get the best rates on forever")
    assert pick.is_ad_read(plug)
    assert pick.is_ad_read("this video is brought to you by NordVPN, use code CALEB")
    assert not pick.is_ad_read("she has had 27 jobs in the last year and he pays for everything")
    assert not pick.is_ad_read("you should check it out, the loan was a mistake")  # one hit is not an ad
    assert not pick.is_ad_read("their approach in april was a sign of trouble")  # 'apr' only as a word


def test_score_title_penalises_reused_caps_word():
    text = "her nagging every day and his job history"
    assert pick.score_title("Her Nagging Is EVERY Day", text, avoid=["His Job Is TERRIBLE"]) > \
        pick.score_title("Her Nagging Is TERRIBLE", text, avoid=["His Job Is TERRIBLE"])


def test_title_model_falls_back_when_not_installed(monkeypatch):
    monkeypatch.setattr(pick, "_TITLE_MODEL_OK", False)
    assert pick.title_model("llama3.1:8b") == "llama3.1:8b"
    monkeypatch.setattr(pick, "_TITLE_MODEL_OK", True)
    assert pick.title_model("llama3.1:8b") == pick.TITLE_MODEL
