import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clipper import captions as C  # noqa: E402
from clipper import overlays as OV  # noqa: E402


def W(text, t0=0.0, step=0.4):
    return [{"word": w, "start": t0 + i * step, "end": t0 + i * step + 0.3} for i, w in enumerate(text.split())]


class Money(unittest.TestCase):
    def test_digits_with_dollar_and_context(self):
        m = OV.find_money(W("I make $1,500 a month and owe 800 dollars on my card", step=0.6))
        self.assertEqual([x["value"] for x in m], [1500.0, 800.0])

    def test_small_numbers_without_money_words_are_ignored(self):
        self.assertEqual(OV.find_money(W("I have 3 kids and work 2 shifts")), [])

    def test_spelled_out_amounts(self):
        m = OV.find_money(W("she spent a thousand five hundred on doordash"))
        self.assertEqual(m[0]["value"], 1500.0)
        self.assertEqual(OV.find_money(W("twelve hundred dollars"))[0]["value"], 1200.0)

    def test_k_suffix_and_gap(self):
        m = OV.find_money(W("$46 one week then 5k later", step=0.4))
        self.assertEqual(m[0]["value"], 46.0)            # 5k is 1.6 s later: closer than MIN_GAP, dropped
        far = OV.find_money(W("$46", 0.0) + W("5k", 3.0))
        self.assertEqual([x["value"] for x in far], [46.0, 5000.0])

    def test_range_filter(self):
        ws = W("$100 then $200", step=3.0)
        self.assertEqual([x["value"] for x in OV.find_money(ws, start=1.0)], [200.0])

    def test_split_thousands_are_joined(self):
        ws = [{"word": "they're", "start": 0, "end": 0.3}, {"word": "$50", "start": 0.4, "end": 0.6},
              {"word": ",000", "start": 0.6, "end": 0.9}, {"word": "in", "start": 1.0, "end": 1.1}]
        self.assertEqual(OV.find_money(ws)[0]["value"], 50000.0)

    def test_stat_never_under_verdict(self):
        ev = C.card_events("9:16", 20.0, stats=[{"start": 17.5, "label": "x", "text": "$1"}, {"start": 3, "label": "y", "text": "$2"}],
                           verdict={"verdict": "a b c"})
        self.assertEqual(sum("$1" in e for e in ev), 0)
        self.assertEqual(sum("$2" in e for e in ev), 1)

    def test_scale_words_after_digits_and_hyphens(self):
        v = lambda t: [x["value"] for x in OV.find_money(W(t, step=0.9))]  # noqa: E731
        self.assertEqual(v("he owes $2 million"), [2_000_000.0])
        self.assertEqual(v("makes 20 thousand a year"), [20000.0])
        self.assertEqual(v("twenty-five thousand dollars"), [25000.0])
        self.assertEqual(OV.fmt_money(2_000_000), "$2M")
        self.assertEqual(OV.fmt_money(1_500_000), "$1.5M")

    def test_story_bridges_stay_positional_and_bad_json(self):
        words = W(" ".join(f"w{i}" for i in range(200)), 0.0, 0.5)
        self.assertIsNone(OV.clean_story(["not", "a", "dict"], words))

    def test_fmt(self):
        self.assertEqual(OV.fmt_money(1500), "$1,500")
        self.assertEqual(OV.fmt_money(46.5), "$46.50")


class Story(unittest.TestCase):
    words = W(" ".join(f"w{i}" for i in range(200)), 0.0, 0.5)  # 100 s of speech

    def test_valid_story_snaps_to_words(self):
        raw = {"beats": [{"start": 10.1, "end": 18}, {"start": 30, "end": 40}, {"start": 60, "end": 70}],
               "bridges": ["Then he checks the bank statement", "And then it gets worse"], "title": "Her Budget Is CHAOS"}
        st = OV.clean_story(raw, self.words)
        self.assertEqual(len(st["segments"]), 3)
        self.assertEqual(st["segments"][0][0], 10.0)    # snapped back to the word being spoken at 10.1
        self.assertEqual(len(st["bridges"]), 2)

    def test_long_beats_are_trimmed(self):
        raw = {"beats": [{"start": 10, "end": 36}, {"start": 40, "end": 60}, {"start": 70, "end": 99}], "bridges": []}
        st = OV.clean_story(raw, self.words)
        self.assertEqual(len(st["segments"]), 3)
        self.assertTrue(all(e - s <= 18.0 for s, e in st["segments"]))
        self.assertLessEqual(sum(e - s for s, e in st["segments"]), OV.STORY_MAX)

    def test_bad_stories_rejected(self):
        out_of_order = {"beats": [{"start": 30, "end": 40}, {"start": 10, "end": 20}]}
        too_long = {"beats": [{"start": 0, "end": 17}, {"start": 20, "end": 37}, {"start": 40, "end": 57}, {"start": 60, "end": 77}]}
        one_beat = {"beats": [{"start": 0, "end": 10}]}
        for raw in (out_of_order, too_long, one_beat, {}, {"beats": [{"start": "x"}]}):
            self.assertIsNone(OV.clean_story(raw, self.words))


class Cards(unittest.TestCase):
    def test_card_events(self):
        ev = C.card_events("9:16", 20.0, stats=[{"start": 3.0, "label": "Monthly income", "text": "$1,500"}],
                           verdict={"verdict": "She needs a budget", "question": "Who's right?"},
                           bridges=[{"start": 8.0, "text": "Then he checks her bank statement"}])
        joined = "\n".join(ev)
        self.assertIn("MONTHLY INCOME", joined)
        self.assertIn("$1,500", joined)
        self.assertIn("OUR VERDICT", joined)
        self.assertIn("0:00:17.00", joined)              # verdict covers the last 3 s
        self.assertIn("Then he checks her bank statement", joined)

    def test_cards_skip_when_too_late_or_too_short(self):
        self.assertEqual(C.card_events("9:16", 5.0, stats=[{"start": 4.8, "label": "x", "text": "$1"}],
                                       verdict={"verdict": "a b c"}), [])

    def test_build_ass_includes_cards(self):
        ass = C.build_ass(W("hello there friend"), 0, 12, title="Hook", stats=[{"start": 1, "label": "Debt", "text": "$900"}])
        self.assertIn("DEBT", ass)
        self.assertNotIn("OUR VERDICT", C.build_ass(W("hello"), 0, 12))


if __name__ == "__main__":
    unittest.main()
