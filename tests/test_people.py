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


def _tiny_png(w=1200, h=800):
    import struct
    import zlib

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + b"\x80\x80\x80" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class FakeDesigner:
    """Stands in for cutcard.Designer, so make_cards can be tested without any picture library."""

    def __init__(self, cut=None, band=True, cut_raises=False, drawable=True):
        self.cut, self.band_ok, self.cut_raises, self.ok = cut, band, cut_raises, drawable

    def drawable(self, title):
        return self.ok

    padded_urls = ()

    def padded(self, photo):
        return photo[0] in self.padded_urls

    def cutout(self, c):
        if self.cut_raises:
            raise RuntimeError("model missing")
        return self.cut

    def band(self, c, photo, credit):
        if not self.band_ok:
            raise RuntimeError("band broke")
        return f"<band {credit}>"


class DesignTests(unittest.TestCase):
    NOW = None

    def setUp(self):
        import json
        from datetime import datetime
        from pathlib import Path
        from aggregator import render as rnd, social, topics
        root = Path(__file__).resolve().parent.parent
        self.cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
        self.NOW = datetime.fromisoformat("2026-12-24T09:00:00+00:00")
        self.ctx = rnd.Ctx(self.cfg, [{"id": f"o{i}", "name": f"Paper {i}"} for i in range(12)], self.NOW)
        self.lex = topics.Lexicon.load(root / "lexicon.json")
        self.social = social

    def story(self, title="বড় একটি খবর"):
        from datetime import timedelta
        latest = (self.NOW - timedelta(minutes=30)).isoformat()
        arts = [{"outlet": f"o{i}", "title": title, "url": f"https://a.example/1-{i}", "pub": latest, "lang": "bn"} for i in range(6)]
        arts[0]["img"] = "https://img.example/a.jpg"
        return {"id": "s1", "lang": "bn", "title": title, "articles": arts, "outlets": [a["outlet"] for a in arts], "n_outlets": 6,
                "first": latest, "latest": latest, "cat": "politics"}

    def run_cards(self, designer):
        import shutil
        import tempfile
        from pathlib import Path
        tmp = Path(tempfile.mkdtemp())
        pages = []
        try:
            q, skipped = self.social.make_cards([self.story()], self.ctx, self.lex, {f"o{i}" for i in range(12)}, {}, self.NOW, self.cfg, tmp,
                                                None, lambda url, ua: (_tiny_png(), "png"), lambda page, path: pages.append(page), designer)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return q, skipped, pages

    def test_a_confirmed_person_gets_the_cutout_card(self):
        cut = {"page": "<cutout>", "credit": "Paper 3", "photo_url": "https://img.example/p.jpg"}
        q, skipped, pages = self.run_cards(FakeDesigner(cut=cut))
        self.assertEqual((q[0]["design"], q[0]["photo_credit"], pages), ("cutout", "Paper 3", ["<cutout>"]))

    def test_no_person_gives_the_band_card_with_the_story_photo(self):
        q, skipped, pages = self.run_cards(FakeDesigner())
        self.assertEqual((q[0]["design"], q[0]["photo_credit"], pages), ("band", "Paper 0", ["<band Paper 0>"]))

    def test_a_cutout_that_breaks_falls_back_to_the_band_card(self):
        q, skipped, pages = self.run_cards(FakeDesigner(cut_raises=True))
        self.assertEqual(q[0]["design"], "band")

    def test_a_band_that_breaks_falls_back_to_the_plain_card(self):
        q, skipped, pages = self.run_cards(FakeDesigner(band=False))
        self.assertEqual(q[0]["design"], "classic")
        self.assertIn("data:image/png", pages[0])

    def test_without_a_designer_the_plain_card_is_used(self):
        q, skipped, pages = self.run_cards(None)
        self.assertEqual(q[0]["design"], "classic")

    def run_two_photos(self, designer, first, second):
        import shutil
        import tempfile
        from pathlib import Path
        tmp = Path(tempfile.mkdtemp())
        c = self.story()
        c["articles"][0]["img"] = "https://img.example/a.jpg"
        c["articles"][1]["img"] = "https://img.example/b.jpg"
        pics = {"a.jpg": first, "b.jpg": second}
        pages = []
        try:
            q, skipped = self.social.make_cards([c], self.ctx, self.lex, {f"o{i}" for i in range(12)}, {}, self.NOW, self.cfg, tmp,
                                                None, lambda url, ua: (pics[url.rsplit("/", 1)[1]], "png"), lambda page, path: pages.append(page), designer)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return q, pages

    def test_a_photo_with_dark_side_bars_is_passed_over_for_the_next_one(self):
        d = FakeDesigner()
        d.padded_urls = (b"padded",)
        q, pages = self.run_two_photos(d, b"padded", _tiny_png())
        self.assertEqual((q[0]["design"], q[0]["photo_url"]), ("band", "https://img.example/b.jpg"))

    def test_when_every_photo_has_dark_side_bars_the_plain_card_uses_the_first(self):
        d = FakeDesigner()
        d.padded_urls = (b"padded", b"padded2")
        q, pages = self.run_two_photos(d, b"padded", b"padded2")
        self.assertEqual((q[0]["design"], q[0]["photo_url"]), ("classic", "https://img.example/a.jpg"))

    def test_padded_sides_sees_black_bars_and_not_a_full_photo(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("pillow not installed")
        import io
        from aggregator import cutcard

        def png(im):
            b = io.BytesIO()
            im.save(b, "PNG")
            return b.getvalue()

        busy = Image.effect_noise((300, 200), 60).convert("L")
        bars = Image.new("L", (300, 200), 0)
        bars.paste(busy.crop((60, 0, 240, 200)), (60, 0))
        self.assertTrue(cutcard.padded_sides(png(bars)))
        self.assertFalse(cutcard.padded_sides(png(busy)))
        self.assertFalse(cutcard.padded_sides(b"not a picture"))

    def test_a_headline_the_font_cannot_draw_is_skipped(self):
        q, skipped, pages = self.run_cards(FakeDesigner(drawable=False))
        self.assertEqual((q, skipped), ([], 1))

    def test_band_card_has_headline_credit_and_no_draft_tag(self):
        from aggregator import cutcard
        page = cutcard.band_card_html("বেনাপোলে নিরাপত্তা জোরদার। সীমান্তে টহল", "২৯ ডিসেম্বর ২০২৬", "ডেইলি স্টার", "beyondbangla.github.io", (_tiny_png(), "png"))
        self.assertIn("বেনাপোলে নিরাপত্তা জোরদার। সীমান্তে টহল", page)
        self.assertIn("ছবি: ডেইলি স্টার", page)
        self.assertNotIn("ড্রাফট", page)
        self.assertIn("U+0964", page)

    def test_the_plain_card_font_also_answers_for_the_danda(self):
        self.assertIn("U+0964", self.social._font_css())

    def designer(self, **kw):
        from aggregator import cutcard
        return cutcard.Designer(self.cfg, kw.pop("clusters", []), names={}, get_image=lambda *a, **k: None, **kw)

    def hasina_story(self, title):
        arts = [{"url": f"https://x.test/{o}", "outlet": o, "img": f"https://i.test/{o}/sheikh-hasina-1.jpg"} for o in ("a", "b", "c")]
        return {"id": "h1", "title": title, "articles": arts, "lang": "bn", "n_outlets": 3, "latest": "2026-12-29T10:00:00+00:00"}

    def test_an_arrest_headline_never_gets_a_cutout(self):
        c = self.hasina_story("শেখ হাসিনাকে হত্যার ষড়যন্ত্রের অভিযোগে অস্ত্রসহ গ্রেপ্তার ৩")
        d = self.designer(can_cut=True, clusters=[c])
        self.assertIsNone(d.cutout(c))
        self.assertEqual(d.cuts_left, int(self.cfg["cutout_tries_per_run"]))  # nothing slow was tried

    def test_without_the_picture_tools_there_is_no_cutout_but_a_band(self):
        c = self.hasina_story("শেখ হাসিনা নিয়ে একটি খবর")
        d = self.designer(can_cut=False, clusters=[c])
        self.assertIsNone(d.cutout(c))
        self.assertIn("শেখ হাসিনা নিয়ে একটি খবর", d.band(c, (_tiny_png(), "png"), "Paper 1"))

    def test_a_headline_with_an_emoji_is_not_drawable(self):
        d = self.designer(can_cut=False)
        self.assertFalse(d.drawable("বড় খবর 😀"))
        self.assertTrue(d.drawable("বড় খবর। ঠিক আছে"))


class PostingHoursTests(unittest.TestCase):
    """Posting only between social_start_time and social_end_time, Dhaka time (UTC+6)."""

    def setUp(self):
        from datetime import timedelta, timezone
        self.tz = timezone(timedelta(hours=6))
        self.utc = timezone.utc
        self.cfg = {"social_start_time": "06:30", "social_end_time": "24:00", "social_min_gap_minutes": 60, "social_max_per_day": 16}

    def at(self, hh, mm):
        from datetime import datetime
        return datetime(2026, 12, 29, hh, mm, tzinfo=self.tz).astimezone(self.utc)

    def test_before_the_start_nothing_is_posted(self):
        from aggregator import social
        for hh, mm in ((0, 0), (0, 23), (3, 0), (6, 29)):
            why = social.may_post_now({"posted": []}, self.at(hh, mm), self.cfg, self.tz)
            self.assertIn("outside posting hours", why, f"{hh}:{mm}")

    def test_from_the_start_to_midnight_posting_is_allowed(self):
        from aggregator import social
        for hh, mm in ((6, 30), (6, 31), (12, 0), (21, 15), (23, 59)):
            self.assertEqual(social.may_post_now({"posted": []}, self.at(hh, mm), self.cfg, self.tz), "", f"{hh}:{mm}")

    def test_the_clock_is_dhaka_time_not_utc(self):
        from datetime import datetime
        from aggregator import social
        # 00:30 UTC is 06:30 in Dhaka: allowed. 18:30 UTC is 00:30 the next day in Dhaka: not allowed.
        self.assertEqual(social.may_post_now({"posted": []}, datetime(2026, 12, 29, 0, 30, tzinfo=self.utc), self.cfg, self.tz), "")
        self.assertIn("outside", social.may_post_now({"posted": []}, datetime(2026, 12, 29, 18, 30, tzinfo=self.utc), self.cfg, self.tz))

    def test_without_the_settings_any_hour_is_allowed(self):
        from aggregator import social
        cfg = {"social_min_gap_minutes": 60, "social_max_per_day": 16}
        self.assertEqual(social.may_post_now({"posted": []}, self.at(3, 0), cfg, self.tz), "")

    def test_a_wrong_setting_is_ignored(self):
        from aggregator import social
        for start, end in (("six", "24:00"), ("06:30", "25:00"), ("23:00", "06:00"), ("", "")):
            cfg = dict(self.cfg, social_start_time=start, social_end_time=end)
            self.assertEqual(social.may_post_now({"posted": []}, self.at(3, 0), cfg, self.tz), "", f"{start}-{end}")

    def test_the_gap_and_the_daily_cap_still_apply_inside_the_hours(self):
        from aggregator import social
        last = {"posted": [{"t": self.at(9, 0).isoformat(), "urls": []}]}
        self.assertIn("minutes ago", social.may_post_now(last, self.at(9, 40), self.cfg, self.tz))
        self.assertEqual(social.may_post_now(last, self.at(10, 5), self.cfg, self.tz), "")
        full = {"posted": [{"t": self.at(7 + i // 2, 10 * (i % 2)).isoformat(), "urls": []} for i in range(16)]}
        self.assertIn("limit 16", social.may_post_now(full, self.at(22, 0), self.cfg, self.tz))

    def test_choose_gives_nothing_outside_the_hours(self):
        from aggregator import social
        cands, why = social.choose([], self.at(2, 0), self.cfg, {"posted": []}, self.tz)
        self.assertEqual(cands, [])
        self.assertIn("outside posting hours", why)


class PostingWindowTests(unittest.TestCase):
    """social_windows: a night window and a day window, each with its own number of posts and gap (Dhaka time)."""

    def setUp(self):
        from datetime import timedelta, timezone
        self.tz = timezone(timedelta(hours=6))
        self.cfg = {
            "social_min_gap_minutes": 35, "social_max_per_day": 28,
            "social_windows": [
                {"from": "00:00", "to": "06:00", "max": 3, "gap": 90},
                {"from": "06:00", "to": "24:00", "max": 25, "gap": 35},
            ],
        }

    def at(self, hh, mm):
        from datetime import datetime
        return datetime(2026, 12, 30, hh, mm, tzinfo=self.tz)

    def posts(self, *times):
        return {"posted": [{"t": self.at(h, m).isoformat(), "urls": []} for h, m in times]}

    def may(self, state, hh, mm, cfg=None):
        from aggregator import social
        return social.may_post_now(state, self.at(hh, mm), cfg or self.cfg, self.tz)

    def test_night_allows_three_posts_then_stops(self):
        self.assertEqual(self.may(self.posts(), 0, 10), "")
        self.assertEqual(self.may(self.posts((0, 10)), 2, 0), "")
        self.assertEqual(self.may(self.posts((0, 10), (2, 0)), 4, 0), "")
        self.assertIn("limit 3", self.may(self.posts((0, 10), (2, 0), (4, 0)), 5, 50))

    def test_night_gap_is_ninety_minutes(self):
        self.assertIn("90 minutes", self.may(self.posts((0, 30)), 1, 30))
        self.assertEqual(self.may(self.posts((0, 30)), 2, 5), "")

    def test_day_gap_is_thirty_five_minutes(self):
        self.assertIn("35 minutes", self.may(self.posts((9, 0)), 9, 30))
        self.assertEqual(self.may(self.posts((9, 0)), 9, 40), "")

    def test_the_day_stops_at_its_own_limit(self):
        day = [(6 + i * 18 // 25, (i * 43) % 60) for i in range(25)]
        self.assertIn("limit 25", self.may(self.posts(*day), 23, 50))
        self.assertEqual(self.may(self.posts(*day[:24]), 23, 50), "")

    def test_night_posts_do_not_use_up_the_day(self):
        st = self.posts((0, 10), (2, 0), (4, 0), (8, 0), (9, 0))
        self.assertEqual(self.may(st, 12, 0), "")

    def test_six_oclock_belongs_to_the_day_window(self):
        day_only = dict(self.cfg, social_windows=[{"from": "06:00", "to": "24:00"}])
        self.assertIn("outside", self.may(self.posts(), 5, 59, day_only))
        self.assertEqual(self.may(self.posts(), 6, 0, day_only), "")
        self.assertEqual(self.may(self.posts((5, 0)), 6, 0), "")
        self.assertIn("35 minutes", self.may(self.posts((5, 40)), 6, 5))

    def test_a_gap_between_windows_means_no_posting(self):
        cfg = dict(self.cfg, social_windows=[{"from": "06:00", "to": "12:00"}, {"from": "14:00", "to": "24:00"}])
        self.assertIn("outside posting hours", self.may(self.posts(), 12, 30, cfg))
        self.assertEqual(self.may(self.posts(), 14, 0, cfg), "")

    def test_wrong_windows_are_ignored_and_the_old_start_and_end_apply(self):
        cfg = {"social_min_gap_minutes": 35, "social_max_per_day": 28, "social_start_time": "06:30", "social_end_time": "24:00",
               "social_windows": [{"from": "x", "to": "y"}, {"from": "10:00", "to": "09:00"}, "nonsense", {"to": "12:00"}]}
        self.assertIn("outside posting hours", self.may(self.posts(), 3, 0, cfg))
        self.assertEqual(self.may(self.posts(), 7, 0, cfg), "")

    def test_the_overall_daily_limit_still_applies(self):
        cfg = dict(self.cfg, social_max_per_day=4)
        self.assertIn("limit 4", self.may(self.posts((0, 10), (2, 0), (4, 0), (8, 0)), 12, 0, cfg))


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
