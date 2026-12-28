"""Tests for the person matcher (standard library only; the head-count test needs numpy and is skipped without it)."""
import unittest

from aggregator import people

LEX = [
    {"id": "alpha", "bn": ["আলফা নাম"], "keys": ["alpha", "alfa+nam"]},
    {"id": "beta", "bn": ["বিটা নাম"], "keys": ["beta"]},
]


def art(outlet, img):
    return {"url": f"https://x.test/{outlet}", "outlet": outlet, "img": img}


def cluster(title, arts):
    return {"id": "c1", "title": title, "articles": arts, "lang": "bn", "n_outlets": len(arts)}


class MatchTests(unittest.TestCase):
    def test_two_outlets_naming_the_person_confirm(self):
        c = cluster("আলফা নাম গ্রেপ্তার", [art("a", "https://i.test/Alpha-01.jpg"), art("b", "https://i.test/x/alpha_2026.jpg"), art("c", "https://i.test/a.jpg")])
        r = people.confirm(c, LEX)
        self.assertTrue(r["ok"])
        self.assertEqual(r["outlets"], ["a", "b"])

    def test_one_outlet_is_not_enough(self):
        c = cluster("আলফা নাম গ্রেপ্তার", [art("a", "https://i.test/alpha.jpg"), art("b", "https://i.test/other.jpg")])
        r = people.confirm(c, LEX)
        self.assertFalse(r["ok"])
        self.assertIn("only 1", r["why"])

    def test_headline_must_name_a_known_person(self):
        c = cluster("সাধারণ খবর", [art("a", "https://i.test/alpha.jpg"), art("b", "https://i.test/alpha2.jpg")])
        self.assertFalse(people.confirm(c, LEX)["ok"])

    def test_two_people_in_headline_are_skipped(self):
        c = cluster("আলফা নাম ও বিটা নাম", [art("a", "https://i.test/alpha.jpg"), art("b", "https://i.test/beta.jpg")])
        r = people.confirm(c, LEX)
        self.assertFalse(r["ok"])
        self.assertIn("more than one", r["why"])

    def test_file_name_naming_someone_else_too_is_left_out(self):
        c = cluster("আলফা নাম", [art("a", "https://i.test/alpha-and-beta.jpg"), art("b", "https://i.test/alpha-and-beta-2.jpg")])
        self.assertFalse(people.confirm(c, LEX)["ok"])

    def test_short_keys_match_whole_words_only(self):
        lex = [{"id": "rob", "bn": ["রব"], "keys": ["rob"]}]
        c = cluster("রব", [art("a", "https://i.test/problem-1.jpg"), art("b", "https://i.test/Rob.jpg")])
        self.assertFalse(people.confirm(c, lex)["ok"])  # 'problem' must not count
        c = cluster("রব", [art("a", "https://i.test/rob-1798.jpg"), art("b", "https://i.test/Rab.jpg"), art("c", "https://i.test/Rob.jpg")])
        self.assertTrue(people.confirm(c, [{"id": "rob", "bn": ["রব"], "keys": ["rob", "rab"]}])["ok"])

    def test_long_key_may_sit_inside_a_word(self):
        c = cluster("আলফা নাম", [art("a", "https://i.test/alphaphotokk.jpg"), art("b", "https://i.test/alpha.jpg")])
        self.assertTrue(people.confirm(c, LEX)["ok"])

    def test_caption_can_confirm_when_file_names_are_blank(self):
        a1, a2 = "https://i.test/Techtaranga.com_1.jpg", "https://i.test/Techtaranga.com_2.jpg"
        c = cluster("আলফা নাম", [art("a", a1), art("b", a2)])
        self.assertFalse(people.confirm(c, LEX)["ok"])
        caps = {a1: "ছবি: আলফা নাম", a2: "Alpha speaking"}
        self.assertTrue(people.confirm(c, LEX, captions=caps)["ok"])

    def test_two_word_key_needs_both_words(self):
        c = cluster("আলফা নাম", [art("a", "https://i.test/alfa.jpg"), art("b", "https://i.test/nam.jpg")])
        self.assertFalse(people.confirm(c, LEX)["ok"])
        c = cluster("আলফা নাম", [art("a", "https://i.test/alfa-nam.jpg"), art("b", "https://i.test/nam-alfa-2.jpg")])
        self.assertTrue(people.confirm(c, LEX)["ok"])

    def test_name_is_found_in_the_headline(self):
        self.assertEqual(people.name_in_title("আলফা নামের বাড়িতে", LEX[0]), "আলফা নাম")

    def test_the_shipped_lexicon_loads(self):
        lex = people.load_lexicon()
        self.assertGreater(len(lex), 10)
        for p in lex:
            self.assertTrue(all(len(v) >= 3 for v in p["bn"]))


class SceneTests(unittest.TestCase):
    def test_scene_from_other_story_matches_topic(self):
        c = cluster("আলফা নাম বিমানবন্দরে", [art("a", "https://i.test/alpha.jpg"), art("b", "https://i.test/crowd.jpg")])
        other = {"id": "c2", "title": "অন্য খবর", "articles": [art("z", "https://i.test/immigration-center-1.jpg")]}
        got = people.scene_candidates(c, [c, other], LEX, LEX[0], static_dir="/nonexistent")
        urls = [s["url"] for s in got]
        self.assertIn("https://i.test/crowd.jpg", urls)             # other outlet's photo of the same story
        self.assertIn("https://i.test/immigration-center-1.jpg", urls)  # topic photo from another story
        self.assertNotIn("https://i.test/alpha.jpg", urls)          # the person's own photo is never the scene


class LearnTests(unittest.TestCase):
    def test_close_spelling_is_learned_far_one_is_only_suggested(self):
        cs = [cluster("আলফা নাম খবর", [art("a", "https://i.test/alpa-1.jpg"), art("b", "https://i.test/chief-2.jpg")]) for _ in range(3)]
        got = people.learn(cs, LEX)
        self.assertIn("alpa", got["spellings"].get("alpha", []))
        self.assertNotIn("chief", got["spellings"].get("alpha", []))


class CardTextTests(unittest.TestCase):
    def test_date_has_no_danda(self):
        from aggregator import cutcard
        label = cutcard.date_label("2026-12-28T10:30:00+00:00")
        self.assertEqual(label, "২৮ ডিসেম্বর ২০২৬")

    def test_undrawable_characters_are_found(self):
        from aggregator import cutcard
        self.assertEqual(cutcard.undrawable("ঠিক আছে। ‘উদ্ধৃতি’ র‍্যালি 12 .:"), "")
        self.assertIn("😀", cutcard.undrawable("মুখ 😀"))

    def test_danda_is_inside_the_bengali_font_range(self):
        from aggregator import cutcard
        self.assertIn("U+0964", cutcard._font_css() or "U+0964")  # css is empty only if the font files are missing

    def test_headline_size_shrinks_for_long_headlines(self):
        from aggregator import cutcard
        self.assertGreater(cutcard._h1_size("ছোট শিরোনাম"), cutcard._h1_size("শিরোনাম " * 20))
        self.assertGreaterEqual(cutcard._h1_size("শিরোনাম " * 60), 36)


try:
    import numpy as np
except ImportError:  # the head-count check is only used where the picture tools are installed
    np = None


@unittest.skipIf(np is None, "numpy not installed")
class HeadTests(unittest.TestCase):
    def test_one_head_and_two_heads(self):
        import cv2
        from aggregator import cutcard
        m = np.zeros((400, 340), np.uint8)
        cv2.circle(m, (110, 90), 60, 1, -1)
        m[140:, 40:210] = 1
        self.assertEqual(cutcard.count_heads(m), 1)
        m2 = m.copy()
        cv2.circle(m2, (260, 80), 45, 1, -1)
        m2[120:, 215:300] = 1
        self.assertEqual(cutcard.count_heads(m2), 2)


if __name__ == "__main__":
    unittest.main()
