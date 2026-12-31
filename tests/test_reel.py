"""Tests for the draft reels (aggregator/reel.py). Needs no network. The picture and video tests run only where
ffmpeg, Chrome and pillow are installed."""
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from aggregator import reel, social

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)
HAVE_VIDEO_TOOLS = bool(shutil.which("ffmpeg") and shutil.which("ffprobe") and social.find_chrome() and importlib.util.find_spec("PIL"))


def wav_file(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00\x00" * int(24000 * seconds))
    return path


def story(i="s1", title="খালেদা জিয়ার মৃত্যুবার্ষিকীতে শীতবস্ত্র বিতরণ", desc=None, n=5, latest="2026-12-30T08:00:00+00:00"):
    desc = "প্রথম মৃত্যুবার্ষিকী উপলক্ষে অসহায় মানুষের মধ্যে শীতবস্ত্র বিতরণ করা হয়েছে। অনুষ্ঠানে রাজধানীর বিভিন্ন এলাকার মানুষ অংশ নেন। বুধবার সকালে রাজধানীর" if desc is None else desc
    arts = [{"url": f"https://a{k}.example/x", "title": title, "outlet": f"o{k}", "lang": "bn", "pub": "2026-12-30T07:00:00+00:00",
             "img": f"https://a{k}.example/p.jpg", **({"desc": desc} if k == 0 and desc else {})} for k in range(n)]
    return {"id": i, "lang": "bn", "title": title, "n_outlets": n, "latest": latest, "articles": arts, "cat": "politics"}


class WordTests(unittest.TestCase):
    def test_voice_text_has_the_known_fixes_and_no_links_or_marks(self):
        t = reel.for_voice("মো: সাইফুল বলেন, “৫% বাড়বে” — দেখুন https://x.example #tag", reel.load_fixes())
        self.assertEqual(t, "মোহাম্মদ সাইফুল বলেন, ৫ শতাংশ বাড়বে, দেখুন")

    def test_a_sentence_is_not_split_after_an_abbreviation(self):
        got = reel.sentences("ড. মো. সাইফুল বলেছেন, কাজ হবে। আরও বলেন, দেরি হবে না।", 300)
        self.assertEqual(got, ["ড. মো. সাইফুল বলেছেন, কাজ হবে।", "আরও বলেন, দেরি হবে না।"])

    def test_the_script_reads_headline_then_every_complete_summary_sentence_and_nothing_else(self):
        c = story()
        script = reel.build_script(c, CFG, reel.load_fixes())
        said = [s["say"] for s in script]
        self.assertEqual(said, ["খালেদা জিয়ার মৃত্যুবার্ষিকীতে শীতবস্ত্র বিতরণ।",
                                "প্রথম মৃত্যুবার্ষিকী উপলক্ষে অসহায় মানুষের মধ্যে শীতবস্ত্র বিতরণ করা হয়েছে।",
                                "অনুষ্ঠানে রাজধানীর বিভিন্ন এলাকার মানুষ অংশ নেন।"])   # the cut-off third sentence is not read, no closing line
        self.assertFalse(any("বিয়ন্ড" in x for x in said))

    def test_today_words_are_made_timeless_or_the_sentence_is_dropped(self):
        self.assertEqual(reel.timeless("সেলিমা রহমান আজ মঙ্গলবার ভোরে অসুস্থ হয়ে পড়েন।"), "সেলিমা রহমান মঙ্গলবার ভোরে অসুস্থ হয়ে পড়েন।")
        self.assertEqual(reel.timeless("প্রথম মৃত্যুবার্ষিকী আজ ৩০ ডিসেম্বর।"), "প্রথম মৃত্যুবার্ষিকী ৩০ ডিসেম্বর।")
        self.assertEqual(reel.timeless("গতকাল রাতে বৈঠক শেষে সিদ্ধান্ত হয়েছে।"), "")
        self.assertEqual(reel.timeless("আজ বিকেলে জানাজা অনুষ্ঠিত হবে।"), "")
        self.assertEqual(reel.timeless("সকাল ৯টায় কালিগঞ্জে সভা শুরু হয় এবং শেষ হয়।"), "সকাল ৯টায় কালিগঞ্জে সভা শুরু হয় এবং শেষ হয়।")  # সকাল, কালিগঞ্জ are not "কাল"

    def test_the_script_for_an_older_story_does_not_say_today(self):
        c = story(title="সেলিমা রহমান মারা গেছেন", desc="সেলিমা রহমান আজ মঙ্গলবার ভোরে নিজ বাসায় অসুস্থ হয়ে পড়েন। গতকাল রাতেও তিনি সভায় অংশ নিয়েছিলেন বলে জানা গেছে।")
        said = " ".join(s["say"] for s in reel.build_script(c, CFG, reel.load_fixes(), NOW))
        self.assertIn("মঙ্গলবার ভোরে", said)
        self.assertNotIn("আজ", said)
        self.assertNotIn("গতকাল", said)

    def test_without_a_summary_only_the_headline_is_left(self):
        script = reel.build_script(story(desc=""), CFG, reel.load_fixes())
        self.assertEqual(len(script), 1)

    def test_captions_are_short_and_keep_every_word(self):
        text = "সাবেক প্রধানমন্ত্রী ও মরহুমা বেগম খালেদা জিয়ার প্রথম মৃত্যুবার্ষিকী উপলক্ষে অসহায় ও দুস্থ মানুষের মধ্যে দিনব্যাপী শীতবস্ত্র বিতরণ কার্যক্রমের উদ্বোধন করেছেন প্রধানমন্ত্রী।"
        pieces = reel.chunk(text)
        self.assertEqual(" ".join(pieces).split(), text.split())
        self.assertTrue(all(len(p) <= reel.CHUNK_CHARS + 15 for p in pieces), [len(p) for p in pieces])
        self.assertEqual(reel.chunk("ছোট বাক্য।"), ["ছোট বাক্য।"])

    def test_the_reel_caption_has_headline_summary_pointer_and_hashtags_and_no_outlet(self):
        c = story()
        lex = mock.Mock()
        with mock.patch.object(social, "hashtags", return_value=["#BeyondBangla", "#রাজনীতি"]):
            cap = reel.reel_caption(c, reel.build_script(c, CFG, reel.load_fixes()), lex, CFG)
        parts = cap.split("\n\n")
        self.assertEqual(parts[0], c["title"])
        self.assertEqual(parts[-2:], ["বিস্তারিত কমেন্টে।", "#BeyondBangla #রাজনীতি"])
        self.assertNotIn("বুধবার সকালে", cap)   # the cut-off sentence is not in the post text either
        self.assertNotIn("o0", cap)


class PhotoOrderTests(unittest.TestCase):
    def cluster(self):
        c = story("p", title="থার্টি ফার্স্ট নাইটে আতশবাজি-ফানুস নিষিদ্ধ, ১১ নির্দেশনা ডিএমপির", n=3)
        titles = ["থার্টি ফার্স্ট নাইটে ঢাবিতে বহিরাগত প্রবেশে নিষেধাজ্ঞা",                      # a side story, and the newest
                  "থার্টি ফার্স্ট নাইটে ডিএমপির ১১ নির্দেশনা",
                  "থার্টি ফার্স্ট নাইটে ফানুস নিষিদ্ধ, আতশবাজি ফোটালে জেল-জরিমানা"]
        for i, (a, t) in enumerate(zip(c["articles"], titles)):
            a["title"], a["img"], a["pub"] = t, f"https://x.example/{i}.jpg", f"2026-12-30T0{8 - i}:00:00+00:00"
        return c

    def test_the_photo_of_the_best_matching_headline_comes_first_and_the_side_story_last(self):
        got = reel.ranked_photos(self.cluster(), {})
        self.assertEqual([u[-5] for u, _, _ in got], ["1", "2", "0"])  # 1 and 2 match best; 0 (the side story) is last
        self.assertGreater(got[0][2], got[-1][2])

    def test_a_weak_match_is_used_only_when_too_few_good_photos_exist(self):
        c = self.cluster()
        urls = []

        def get_image(url, ua, max_upscale=2.0):
            urls.append(url)
            return (b"i" + url[-5:-4].encode(), "jpeg")

        cfg = dict(CFG, reel_photo_match=0.3, reel_min_photos=2, reel_max_photos=5)
        with mock.patch.object(reel, "ahash", side_effect=lambda d: int.from_bytes(d[-1:], "big") * 0x0101010101010101 % (1 << 64)), \
                mock.patch.object(reel.cutcard, "padded_sides", return_value=False):
            got = reel.pick_photos(c, cfg, get_image, NOW, {})
            self.assertEqual(len(got), 2)       # the side story's photo is not used: two good ones are enough
            urls.clear()
            got = reel.pick_photos(c, dict(cfg, reel_min_photos=3), get_image, NOW, {})
            self.assertEqual(len(got), 3)       # three are asked for, so the weak one fills in


class TimeTests(unittest.TestCase):
    def test_the_narration_has_the_silences_and_the_right_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            wavs = [wav_file(tmp / "a.wav", 2.0), wav_file(tmp / "b.wav", 3.0)]
            tl = reel.make_narration(wavs, tmp / "n.wav")
            self.assertAlmostEqual(tl["starts"][0], reel.LEAD, places=2)
            self.assertAlmostEqual(tl["ends"][0], reel.LEAD + 2.0, places=2)
            self.assertAlmostEqual(tl["starts"][1], reel.LEAD + 2.0 + reel.GAP, places=2)
            self.assertAlmostEqual(tl["total"], reel.LEAD + 2.0 + reel.GAP + 3.0 + reel.TAIL, places=2)
            with wave.open(str(tmp / "n.wav")) as w:
                self.assertAlmostEqual(w.getnframes() / 24000, tl["total"], places=2)

    def test_captions_cover_the_whole_reel_without_holes(self):
        script = [{"show": "প্রথম বাক্য।"}, {"show": "দ্বিতীয় বাক্য " * 12 + "শেষ।"}, {"show": "শেষ লাইন।"}]
        starts, ends, total = [0.6, 3.0, 12.0], [2.6, 11.0, 13.0], 14.0
        cues = reel.caption_cues(script, starts, ends, total)
        self.assertEqual(cues[0][0], 0.0)
        self.assertEqual(cues[-1][1], total)
        for (a1, z1, _), (a2, z2, _) in zip(cues, cues[1:]):
            self.assertAlmostEqual(z1, a2, places=6)
            self.assertLess(a2, z2)
        self.assertGreater(len(cues), 3)
        self.assertGreaterEqual(cues[1][0], 2.6 - 1e-6)  # the second sentence's text does not appear before its voice


class VoiceTests(unittest.TestCase):
    def test_the_first_provider_that_works_is_used_and_failures_are_listed(self):
        calls = []

        def good(text, path, cfg, env):
            calls.append("good")
            path.write_bytes(b"x" * 2000)

        def bad(text, path, cfg, env):
            calls.append("bad")
            raise OSError("down")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(reel.time, "sleep"):
                name = reel.synthesize("কথা", Path(tmp) / "a.mp3", CFG, {}, {"bad": bad, "good": good}, order=["bad", "good"])
        self.assertEqual(name, "good")
        self.assertEqual(calls, ["bad", "bad", "good"])  # the bad one was tried twice

    def test_when_nothing_works_the_error_says_why(self):
        def none(text, path, cfg, env):
            raise reel.TTSError("not installed")

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(reel.TTSError) as cm:
                reel.synthesize("কথা", Path(tmp) / "a.mp3", CFG, {}, {"x": none}, order=["x"])
        self.assertIn("x: not installed", str(cm.exception))

    def test_azure_needs_a_key_and_sends_the_text_as_ssml(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.mp3"
            with self.assertRaises(reel.TTSError):
                reel.tts_azure("কথা", path, CFG, {})
            seen = {}

            class Resp:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return b"audio" * 500

            def fake_open(req, timeout=0):
                seen["url"], seen["body"], seen["key"] = req.full_url, req.data.decode(), req.get_header("Ocp-apim-subscription-key")
                return Resp()

            with mock.patch.object(reel.urllib.request, "urlopen", fake_open):
                reel.tts_azure("কথা & আরও", path, CFG, {"AZURE_SPEECH_KEY": "k", "AZURE_SPEECH_REGION": "southeastasia"})
            self.assertTrue(seen["url"].startswith("https://southeastasia.tts.speech.microsoft.com/"))
            self.assertIn("bn-BD-NabanitaNeural", seen["body"])
            self.assertIn("কথা &amp; আরও", seen["body"])
            self.assertEqual(seen["key"], "k")
            self.assertGreater(path.stat().st_size, 1000)


class CommandTests(unittest.TestCase):
    def test_the_slideshow_is_as_long_as_the_voice_and_photos_cross_fade(self):
        cmd = reel.video_command([Path(f"p{i}.jpg") for i in range(3)], 20.0, Path("o.png"), Path("c.txt"), Path("n.wav"), Path("e.png"), Path("out.mp4"))
        fc = cmd[cmd.index("-filter_complex") + 1]
        d = (20.0 + 2 * reel.FADE) / 3  # each photo is shown for 7 s, 0.5 s of it shared with the next
        self.assertIn(f"d={int(round(d * reel.FPS))}", fc)
        self.assertIn("xfade=transition=fade:duration=0.5:offset=6.500", fc)
        self.assertIn("xfade=transition=fade:duration=0.5:offset=13.000", fc)
        self.assertIn("trim=duration=20.000", fc)
        self.assertEqual(cmd.count("-i"), 3 + 6 - 1)  # photos, overlay, captions, voice, end card, silence
        self.assertEqual(cmd[-1], "out.mp4")

    def test_the_frame_has_no_credit_or_voice_line_and_the_end_card_is_only_the_logo(self):
        page = reel.overlay_html("শিরোনাম", "DATE: 30 DEC, 2026", "beyondbangla.github.io", "Beyond Bangla", Path("missing.png"))
        self.assertNotIn("credit", page)
        self.assertNotIn("ছবি:", page)
        self.assertNotIn("ভয়েস", page)
        self.assertIn("beyondbangla.github.io", page)   # the footer strip keeps the address
        card = reel.endcard_html("Beyond Bangla")
        self.assertIn("Beyond Bangla", card)
        for gone in ("এক জায়গায়", "beyondbangla.github.io", "<p>"):
            self.assertNotIn(gone, card)

    def test_the_picture_window_ends_where_the_caption_band_ends(self):
        self.assertEqual(reel.CAP_Y + reel.CAP_H, reel.WIN_Y + reel.WIN_H)
        self.assertLess(reel.WIN_Y + reel.WIN_H + 4, 1566)   # above the footer strip, inside the middle 4:5 part


class DetailTests(unittest.TestCase):
    def cluster(self):
        c = story("d", title="থার্টি ফার্স্ট নাইটে আতশবাজি নিষিদ্ধ, ১১ নির্দেশনা ডিএমপির", n=4)
        descs = ["থার্টি ফার্স্ট নাইট উপলক্ষে ঢাকায় ১১ দফা নির্দেশনা জারি করেছে ডিএমপি। আতশবাজি ও ফানুস ওড়ানো নিষিদ্ধ করা হয়েছে।",
                 "ডিএমপি ১১ দফা নির্দেশনা জারি করেছে থার্টি ফার্স্ট নাইট উপলক্ষে। রাত ৮টার পর রাজধানীর সড়কে বিশেষ নজরদারি থাকবে।",
                 "তিনি জানান, নির্দেশনা না মানলে ব্যবস্থা নেওয়া হবে। সবচেয়ে সেরা খবর জানতে আমাদের সঙ্গে থাকুন সবসময়।"]
        for a, d in zip(c["articles"], descs):
            a["desc"] = d
        c["articles"][3].pop("desc", None)
        for a, t in zip(c["articles"], ["থার্টি ফার্স্ট নাইটে আতশবাজি নিষিদ্ধ, ১১ নির্দেশনা ডিএমপির", "থার্টি ফার্স্ট নাইটে ১১ নির্দেশনা ডিএমপির", "ডিএমপির নির্দেশনা", "অন্য খবর"]):
            a["title"] = t
        c["cat"] = "national"   # a political story takes its sentences from one outlet only (see the test below)
        return c

    def test_a_political_story_takes_all_its_sentences_from_one_outlet(self):
        c = self.cluster()
        c["cat"] = "politics"
        got, _ = reel.summary_sentences(c, CFG, {}, NOW)
        first = ["থার্টি ফার্স্ট নাইট উপলক্ষে ঢাকায় ১১ দফা নির্দেশনা জারি করেছে ডিএমপি।", "আতশবাজি ও ফানুস ওড়ানো নিষিদ্ধ করা হয়েছে।"]
        self.assertEqual(got, first)                                       # the best-matching outlet's summary, nothing from the others
        self.assertFalse(any("রাত ৮টার পর" in x for x in got))
        again, _ = reel.summary_sentences(c, dict(CFG, reel_one_source_cats=[]), {}, NOW)
        self.assertIn("রাত ৮টার পর রাজধানীর সড়কে বিশেষ নজরদারি থাকবে।", again)   # switched off in config: mixed as before
        c["articles"][0]["desc"] = "একটি ছোট বাক্য।"                            # the first outlet has too little: the next one that has enough is used
        got2, _ = reel.summary_sentences(c, CFG, {}, NOW)
        self.assertTrue(got2 and all(x in c["articles"][1]["desc"] for x in got2))

    def test_sentences_of_several_outlets_are_joined_without_repeating_a_fact_or_leaning_on_a_missing_sentence(self):
        got, why = reel.summary_sentences(self.cluster(), CFG, {}, NOW)
        self.assertEqual(why, "")
        self.assertIn("আতশবাজি ও ফানুস ওড়ানো নিষিদ্ধ করা হয়েছে।", got)                     # the first summary, in order
        self.assertIn("রাত ৮টার পর রাজধানীর সড়কে বিশেষ নজরদারি থাকবে।", got)                 # a new fact from another outlet
        self.assertEqual(sum("১১ দফা" in x for x in got), 1)                                 # the repeated lead is read once
        self.assertFalse(any(x.startswith("তিনি") for x in got))                             # "he said…" leans on a missing sentence
        self.assertFalse(any("সবচেয়ে সেরা খবর" in x for x in got))                           # a site tagline is not a summary

    def test_the_death_prayer_is_left_out_however_it_is_spelled_and_never_read_twice(self):
        self.assertEqual(reel.without_dua("চিকিৎসক সিতারা বেগম মারা গেছেন ইন্না লিল্লাহি ওয়া ইন্না ইলাহি রাজিউন।"), "চিকিৎসক সিতারা বেগম মারা গেছেন।")
        self.assertEqual(reel.without_dua("চিকিৎসক সিতারা বেগম মারা গেছেন (ইন্না লিল্লাহি ওয়া ইন্না ইলাইহি রাজিউন)।"), "চিকিৎসক সিতারা বেগম মারা গেছেন।")
        self.assertEqual(reel.without_dua("ইন্নালিল্লাহি ওয়াইন্না ইলাইহি রাজিউন।"), "")
        self.assertEqual(reel.without_dua("(ইন্নালিল্লাহি ওয়াইন্না ইলাইহি রাজিউন)।"), "")
        self.assertEqual(reel.without_dua("ইন্নালিল্লাহি ও\u09dfাইন্না ইলাইহি রাজিউন।"), "")   # য় as one sign, as some feeds write it
        self.assertEqual(reel.without_dua("জানাজা বাদ জোহর ঢাকায় অনুষ্ঠিত হবে।"), "জানাজা বাদ জোহর ঢাকায় অনুষ্ঠিত হবে।")
        c = story("p", title="বীর প্রতীক ডা. সিতারা বেগম আর নেই", n=3, desc=None)
        c["cat"] = "national"
        c["articles"][0]["desc"] = "বীর প্রতীক ডা. সিতারা বেগম যুক্তরাষ্ট্রের ওয়াশিংটনের একটি হাসপাতালে মারা গেছেন ইন্না লিল্লাহি ওয়া ইন্না ইলাহি রাজিউন।"
        c["articles"][1]["desc"] = "ইন্নালিল্লাহি ওয়াইন্না ইলাইহি রাজিউন। মুক্তিযুদ্ধের সময় আহত যোদ্ধাদের চিকিৎসায় সিতারা বেগম অসামান্য অবদান রাখেন।"
        got, _ = reel.summary_sentences(c, CFG, {}, NOW)
        self.assertFalse(any("রাজিউন" in x for x in got))
        self.assertIn("মুক্তিযুদ্ধের সময় আহত যোদ্ধাদের চিকিৎসায় সিতারা বেগম অসামান্য অবদান রাখেন।", got)

    def test_fit_length_keeps_everything_that_fits_speeds_up_a_little_and_then_drops_the_last_sentences(self):
        fixed = lambda k: reel.LEAD + reel.TAIL + reel.GAP * (k - 1)
        self.assertEqual(reel.fit_length([5.0, 8.0, 7.0], 32.0), (3, 1.0))                      # fits as it is
        keep, speed = reel.fit_length([6.0, 12.0, 14.0], 32.0)                                  # 32 s + gaps: a little too long
        self.assertEqual(keep, 3)
        self.assertTrue(1.0 < speed <= 1.12)
        self.assertLessEqual(sum([6.0, 12.0, 14.0]) / speed + fixed(3), 32.001)
        self.assertEqual(reel.fit_length([6.0, 12.0, 14.0, 10.0, 9.0], 32.0)[0], 3)             # too long even faster: the last ones go
        self.assertEqual(reel.fit_length([40.0, 5.0], 32.0), (1, 1.12))                         # the headline alone stays, as fast as allowed

    @unittest.skipUnless(HAVE_VIDEO_TOOLS, "needs ffmpeg, Chrome and pillow")
    def test_a_reel_is_never_longer_than_the_limit_and_its_text_lists_only_what_it_reads(self):
        import io
        from PIL import Image

        def jpg(color):
            b = io.BytesIO()
            Image.new("RGB", (900, 600), color).save(b, "JPEG")
            return b.getvalue()

        def tone(text, path, cfg, env):
            secs = max(1.2, len(text) * 0.12)   # a slow voice: the full script would run well over a minute
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=220:duration={secs}", "-q:a", "5", str(path)], check=True)

        c = story("t2", desc=" ".join([
            "রাজধানীর মতিঝিল এলাকায় সকাল থেকে সাধারণ মানুষের ভিড় দেখা গেছে এবং আয়োজকরা কম্বল বিতরণ শুরু করেন।",
            "নেতাকর্মীরা দলীয় কার্যালয়ের সামনে সারিবদ্ধভাবে দাঁড়িয়ে স্মরণসভায় যোগ দেন।",
            "সংগঠনের সভাপতি শীতার্ত মানুষের পাশে দাঁড়ানোর আহ্বান জানিয়ে দীর্ঘ বক্তব্য দেন।",
            "জেলা প্রশাসন নিরাপত্তা জোরদারে বাড়তি সদস্য মোতায়েন করেছে।",
            "অনুষ্ঠানে স্থানীয় ব্যবসায়ী ও শিক্ষকেরা অর্থ সহায়তা তুলে দেন।",
            "সন্ধ্যায় মিলাদ ও দোয়া মাহফিলের মধ্য দিয়ে কর্মসূচি শেষ হয়।"]))
        script = reel.build_script(c, CFG, reel.load_fixes())
        self.assertGreaterEqual(len(script), 4)
        photos = [(jpg((200, 40, 40)), "u1", "o0"), (jpg((40, 200, 40)), "u2", "o1")]
        with tempfile.TemporaryDirectory() as tmp:
            res = reel.make_reel(c, script, photos, dict(CFG, reel_providers=["fake"], reel_max_seconds=35), {}, {"o0": "এক"}, Path(tmp), NOW, providers={"fake": tone})
        self.assertLessEqual(res["seconds"], 35.0)
        self.assertLess(res["used"], len(script))
        self.assertGreaterEqual(res["used"], 2)

    def test_the_picture_part_is_cut_to_the_length_of_the_voice(self):
        cmd = reel.video_command([Path("a.jpg"), Path("b.jpg")], 28.5, Path("o.png"), Path("caps.txt"), Path("n.wav"), Path("e.png"), Path("out.mp4"))
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("[v3]trim=duration=28.500", graph)
        self.assertIn("trim=duration=28.500,setpts=PTS-STARTPTS,format=rgba[capv]", graph)
        self.assertEqual(cmd[cmd.index("-t", cmd.index("-b:a")) + 1], f"{28.5 + reel.END_SECONDS:.3f}")

    def test_a_caption_piece_never_shows_a_quote_mark_that_is_left_open(self):
        self.assertEqual(reel.balanced("প্রতীক’ খেতাবপ্রাপ্ত নারীর"), "প্রতীক খেতাবপ্রাপ্ত নারীর")
        self.assertEqual(reel.balanced("এক ‘বীর প্রতীক’ নারী"), "এক ‘বীর প্রতীক’ নারী")
        cues = reel.caption_cues([{"show": "মেলাঘরের হাসপাতাল থেকে ওয়াশিংটনের শেষ শয্যা এক ‘বীর প্রতীক খেতাবপ্রাপ্ত নারীর মহাকাব্যিক জীবনের বিদায়।", "say": "x"}], [0.0], [3.0], 3.0)
        self.assertTrue(all(t.count("‘") == t.count("’") for _, _, t in cues))

    def test_a_summary_cut_off_with_dots_is_not_read_to_the_end(self):
        c = story("e", title="নোয়াখালীতে শীতবস্ত্র বিতরণ", desc="নোয়াখালীতে দরিদ্র মানুষের মধ্যে শীতবস্ত্র বিতরণ করা হয়েছে। প্রধান অতিথি হিসেবে মন্ত্রী উপস্থিত ছিলেন এবং দুই শতাধিক মানুষের মাঝে খা...")
        got, _ = reel.summary_sentences(c, CFG, {}, NOW)
        self.assertEqual(got, ["নোয়াখালীতে দরিদ্র মানুষের মধ্যে শীতবস্ত্র বিতরণ করা হয়েছে।"])

    def test_the_same_event_told_again_in_other_words_by_another_outlet_is_read_once(self):
        c = story("h", title="খালেদা জিয়ার মৃত্যুবার্ষিকীতে প্রধানমন্ত্রীর শীতবস্ত্র বিতরণ", n=3, desc=None)
        c["articles"][0]["desc"] = "সাবেক প্রধানমন্ত্রী ও মরহুমা বেগম খালেদা জিয়ার প্রথম মৃত্যুবার্ষিকী উপলক্ষে অসহায় ও দুস্থ মানুষের মধ্যে দিনব্যাপী শীতবস্ত্র বিতরণ কার্যক্রমের উদ্বোধন করেছেন প্রধানমন্ত্রী তারেক রহমান।"
        c["articles"][1]["desc"] = "সাবেক প্রধানমন্ত্রী ও বিএনপি চেয়ারপারসন বেগম খালেদা জিয়ার প্রথম মৃত্যুবার্ষিকী উপলক্ষে নোয়াখালী বিজ্ঞান ও প্রযুক্তি বিশ্ববিদ্যালয়ে স্মারক ফলক উন্মোচন করা হয়েছে।"
        got, _ = reel.summary_sentences(c, CFG, {}, NOW)
        self.assertEqual(len(got), 1)

    def test_the_text_is_cut_at_a_whole_sentence_when_the_limit_is_reached(self):
        got, _ = reel.summary_sentences(self.cluster(), dict(CFG, reel_summary_chars=70), {}, NOW)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].endswith("।"))

    def test_pages_of_outlets_that_allow_it_are_read_once_each_and_kept(self):
        c = story("f", title="সেলিমা রহমান মারা গেছেন", n=4)
        asked = []

        def fetch(url, ua):
            asked.append(url)
            return {"img": "", "desc": "সেলিমা রহমান মারা গেছেন বলে নিশ্চিত করেছে তাঁর পরিবার। জানাজা হবে বিকেলে।"}

        meta = {}
        got, _ = reel.summary_sentences(c, CFG, meta, NOW, "ua", fetch, {"o0", "o1", "o2"})
        self.assertEqual(sorted(asked), ["https://a1.example/x", "https://a2.example/x"])   # one page per allowed outlet; o3 is not allowed
        n = len(asked)
        reel.summary_sentences(c, CFG, meta, NOW, "ua", fetch, {"o0", "o1", "o2"})
        self.assertEqual(len(asked), n)                       # pages already read are not read again
        self.assertEqual(reel.summary_sentences(c, CFG, {}, NOW, "ua", None, {"o0"})[0], [])   # no fetch function: no network
        self.assertTrue(got)

    def test_a_page_that_breaks_or_is_not_allowed_is_skipped_without_harm(self):
        c = story("g", title="সেলিমা রহমান মারা গেছেন", n=3)

        def fetch(url, ua):
            raise OSError("down")

        self.assertEqual(reel.summary_sentences(c, CFG, {}, NOW, "ua", fetch, {"o0", "o1"})[0], [])
        self.assertEqual(reel.summary_sentences(c, CFG, {}, NOW, "ua", lambda u, a: {"img": "", "desc": ""}, {"o0"})[0], [])


class PickTests(unittest.TestCase):
    def run_pick(self, clusters, cfg_over=None, photos=3, tts_fail=False):
        made = []

        def fake_make(c, script, ph, cfg, env, names, out_dir, now, providers=None, chrome=""):
            if tts_fail:
                raise reel.TTSError("no voice")
            made.append(c["id"])
            return {"file": f"{c['id']}.mp4", "seconds": 20.0, "voice": "fake"}

        cfg = dict(CFG, reel_draft_max=2, **(cfg_over or {}))
        got = iter(range(100))
        photo = lambda url, ua, max_upscale=2.0: (b"img%d" % next(got), "jpeg")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(reel, "make_reel", fake_make), \
                mock.patch.object(reel, "ahash", side_effect=lambda d: int.from_bytes(d[-1:], "big") * 0x0101010101010101 % (1 << 64)), \
                mock.patch.object(reel.cutcard, "padded_sides", return_value=False), \
                mock.patch.object(social, "hashtags", return_value=["#BeyondBangla"]):
            for c in clusters:
                c["articles"] = c["articles"][:photos]
            rep = reel.pick_and_make(clusters, cfg, {}, NOW, mock.Mock(), {}, Path(tmp), get_image=photo, meta={})
            return rep, made

    def test_it_makes_at_most_the_asked_number_biggest_first(self):
        rep, made = self.run_pick([story("a", n=4), story("b", n=9), story("c", n=6)])
        self.assertEqual(made, ["b", "c"])
        self.assertEqual([m["id"] for m in rep["made"]], ["b", "c"])

    def test_it_skips_small_old_unsafe_summaryless_and_photo_poor_stories_and_says_why(self):
        clusters = [story("small", n=2), story("old", latest="2026-12-20T00:00:00+00:00"),
                    story("arrest", title="কয়েকজন গ্রেপ্তার হয়েছেন"), story("nosummary", desc=""), story("badsummary", desc="খালেদা জিয়ার মৃত্যুবার্ষিকীতে একজন নিহত হয়েছেন এলাকায় পুলিশ জানায়।")]
        rep, made = self.run_pick(clusters)
        self.assertEqual(made, [])
        why = {s["id"]: s["why"] for s in rep["skipped"]}
        self.assertNotIn("small", why)  # too few outlets: not even a candidate
        self.assertNotIn("old", why)
        self.assertIn("skip-word", why["arrest"])
        self.assertIn("summary", why["nosummary"])
        self.assertIn("skip-word in the summary", why["badsummary"])

    def test_a_story_with_one_photo_is_skipped(self):
        rep, made = self.run_pick([story("a")], photos=1)
        self.assertEqual(made, [])
        self.assertIn("usable photo", rep["skipped"][0]["why"])

    def test_if_the_voice_is_down_it_stops_and_reports_it(self):
        rep, made = self.run_pick([story("a"), story("b")], tts_fail=True)
        self.assertEqual(made, [])
        self.assertEqual(len(rep["problems"]), 1)
        self.assertIn("voice failed", rep["problems"][0])


def dhaka(h, m, day=31):
    """A moment in Dhaka time (UTC+6) on 31 December 2026, as a UTC datetime."""
    return datetime(2026, 12, day, h, m, tzinfo=timezone(timedelta(hours=6))).astimezone(timezone.utc)


class SlotTests(unittest.TestCase):
    def test_slots_that_have_come_count_and_one_a_few_minutes_away_counts_too(self):
        due = lambda h, m: reel.slots_due(dhaka(h, m), CFG)
        self.assertEqual([due(13, 30), due(13, 45), due(14, 5), due(18, 30), due(18, 45), due(20, 5), due(22, 30), due(22, 45), due(23, 59)],
                         [0, 1, 1, 1, 2, 2, 2, 3, 3])

    def test_the_number_of_reels_wanted_is_the_slots_without_a_reel_today_and_a_given_count_wins(self):
        state = {"posted": [], "failed": {}}
        self.assertEqual(reel.reels_wanted(state, dhaka(20, 5), CFG), 2)                       # two slots came, none posted: the "now" case
        state["posted"].append({"id": "a", "t": dhaka(20, 10).isoformat(), "urls": []})
        self.assertEqual(reel.reels_wanted(state, dhaka(20, 15), CFG), 1)
        self.assertEqual(reel.reels_wanted(state, dhaka(22, 50), CFG), 2)                      # the 23:00 slot has come
        self.assertEqual(reel.reels_wanted(state, dhaka(10, 0, day=31), CFG, count=0), 0)
        self.assertEqual(reel.reels_wanted(state, dhaka(10, 0), CFG, count=3), 3)
        self.assertEqual(reel.reels_wanted(state, dhaka(14, 0) + timedelta(days=1), CFG), 1)   # a new day starts again from zero


class PostReelTests(unittest.TestCase):
    ENV = {"FB_PAGE_ID": "123", "FB_PAGE_TOKEN": "TOKEN"}

    def run_post(self, clusters, now, state_dir, env=None, cfg_over=None, fb_error=None, ig_error=None, count=None, comment_errors=(), seen_comments=(), hoster=None, call_hosts=False):
        calls = {"fb": [], "ig": [], "comment": [], "look": [], "hosts": []}

        def fake_make(c, script, ph, cfg, e, names, out_dir, when, providers=None, chrome=""):
            (Path(out_dir) / f"{c['id']}.mp4").write_bytes(b"video-" + c["id"].encode())
            return {"file": f"{c['id']}.mp4", "seconds": 31.0, "voice": "fake", "used": len(script)}

        def fb(page, token, video, text, version):
            calls["fb"].append((page, video, text))
            if fb_error:
                raise fb_error
            return {"id": f"vid-{video.decode()[6:]}", "post_id": f"post-{video.decode()[6:]}", "done": True}

        def ig(page, token, video, text, version, ig_id, fb_video, hosts=None):
            calls["ig"].append((video, text, fb_video))
            calls["hosts"].append(hosts)
            for _label, give in (hosts or []) if call_hosts else []:
                give()
            if ig_error:
                raise ig_error
            return {"ig_id": "IG1", "media": f"m-{fb_video}"}

        def comment(target, token, text, version):
            calls["comment"].append((target, text))
            if target in comment_errors:
                raise social.FBError(400, "(#12) singular statuses API is deprecated")

        def look(target, token, text, version):
            calls["look"].append(target)
            if target in comment_errors:
                raise social.FBError(400, "cannot look")
            return (target, text) in seen_comments

        got = iter(range(100))
        photo = lambda url, ua, max_upscale=2.0: (b"img%d" % next(got), "jpeg")
        cfg = dict(CFG, **(cfg_over or {}))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(reel, "make_reel", fake_make), \
                mock.patch.object(reel, "ahash", side_effect=lambda d: int.from_bytes(d[-1:], "big") * 0x0101010101010101 % (1 << 64)), \
                mock.patch.object(reel.cutcard, "padded_sides", return_value=False), \
                mock.patch.object(social, "hashtags", return_value=["#BeyondBangla"]):
            out = reel.post_reels(clusters, cfg, self.ENV if env is None else env, now, mock.Mock(), {}, Path(tmp), Path(state_dir), count=count,
                                  meta={}, get_image=photo, reel_poster=fb, ig_poster=ig, commenter=comment, checker=look, hoster=hoster,
                                  downloader=lambda url: b"copy-of-" + url.encode())
        return out, calls

    def stories(self):
        late = "2026-12-31T05:00:00+00:00"
        out = [story("a", n=9, latest=late), story("b", n=7, latest=late), story("c", n=5, latest=late)]
        for c in out:   # three different stories have different article links
            for a in c["articles"]:
                a["url"] = a["url"].replace("example/x", f"example/{c['id']}")
        return out

    def test_the_due_reels_are_made_biggest_story_first_and_posted_once_to_both_places(self):
        with tempfile.TemporaryDirectory() as st:
            out, calls = self.run_post(self.stories(), dhaka(20, 5), st)
            self.assertEqual([p["id"] for p in out["posted"]], ["a", "b"])             # 14:00 and 19:00 came: two reels now
            self.assertEqual([c[1] for c in calls["fb"]], [b"video-a", b"video-b"])
            self.assertEqual([c[0] for c in calls["ig"]], [b"video-a", b"video-b"])
            self.assertEqual(calls["ig"][0][2], "vid-a")                              # Instagram may fetch the video from Facebook
            self.assertIn("বিস্তারিত কমেন্টে।", calls["fb"][0][2])
            self.assertIn("বিস্তারিত: beyondbangla.github.io", calls["ig"][0][1])   # no clickable link on Instagram: the site is named
            self.assertEqual([c[0] for c in calls["comment"]], ["vid-a", "vid-b"])         # the comment goes on the video
            self.assertTrue(all("/story/" in c[1] for c in calls["comment"]))
            saved = reel.read_posted(st)["posted"]
            self.assertEqual([(p["id"], p["fb"], p["ig"]) for p in saved], [("a", "vid-a", "m-vid-a"), ("b", "vid-b", "m-vid-b")])
            # the same moment again: nothing is due any more, and nothing is posted twice
            again, calls2 = self.run_post(self.stories(), dhaka(20, 20), st)
            self.assertEqual((again["posted"], calls2["fb"]), ([], []))
            self.assertIn("no new reel is due", again["note"])
            # the 23:00 slot makes the third, from a story that is not yet posted
            third, _ = self.run_post(self.stories(), dhaka(22, 45), st)
            self.assertEqual([p["id"] for p in third["posted"]], ["c"])

    def test_a_story_that_shares_an_article_with_a_posted_one_is_not_made_again(self):
        with tempfile.TemporaryDirectory() as st:
            late = "2026-12-31T05:00:00+00:00"
            self.run_post([story("a", n=9, latest=late)], dhaka(14, 5), st)
            twin = story("a2", n=9, latest=late)       # a new id for the same stories (the same article links)
            out, calls = self.run_post([twin, story("z", n=4, latest=late, title="অন্য একটি খবর নিয়ে আলোচনা")], dhaka(20, 5), st)
            self.assertNotIn("a2", [p["id"] for p in out["posted"]])

    def test_facebook_refusing_a_reel_is_reported_a_bad_token_stops_the_run_and_nothing_is_recorded_as_posted(self):
        with tempfile.TemporaryDirectory() as st:
            out, calls = self.run_post(self.stories(), dhaka(20, 5), st, fb_error=social.FBError(400, "bad", 190))
            self.assertEqual(out["posted"], [])
            self.assertEqual(len(calls["fb"]), 1)                                       # the second reel would meet the same wrong token
            self.assertTrue(any("token is expired" in p for p in out["problems"]))
            self.assertEqual(reel.read_posted(st)["posted"], [])
            self.assertEqual(reel.read_posted(st)["failed"], {"a": 1})

    def test_instagram_failing_does_not_undo_or_repeat_the_facebook_post(self):
        with tempfile.TemporaryDirectory() as st:
            out, calls = self.run_post(self.stories(), dhaka(14, 5), st, ig_error=social.FBError(400, "no good", 100))
            self.assertEqual([p["id"] for p in out["posted"]], ["a"])
            self.assertEqual(len(calls["ig"]), 1)                                       # a refusal is not tried again
            self.assertTrue(any("Instagram refused" in p for p in out["problems"]))
            rec = reel.read_posted(st)["posted"][0]
            self.assertEqual(rec["fb"], "vid-a")
            self.assertIn("no good", rec["ig_error"])
            out2, calls2 = self.run_post(self.stories(), dhaka(14, 30), st)
            self.assertEqual(calls2["fb"], [])

    def test_a_reel_instagram_did_not_take_is_tried_again_later_from_the_address_on_facebook(self):
        with tempfile.TemporaryDirectory() as st:
            out, calls = self.run_post(self.stories(), dhaka(14, 5), st, ig_error=social.FBError(0, "ERROR 2207076"))
            self.assertEqual(len(calls["ig"]), 1)
            self.assertEqual(reel.read_posted(st)["posted"][0]["ig_tries"], 1)
            # the next run (nothing new is due): the retry has no file, only the reel's id on Facebook, and it works now
            out2, calls2 = self.run_post(self.stories(), dhaka(14, 40), st)
            self.assertEqual([(c[0], c[2]) for c in calls2["ig"]], [(None, "vid-a")])
            self.assertIn("বিস্তারিত: beyondbangla.github.io", calls2["ig"][0][1])
            self.assertEqual(calls2["fb"], [])
            rec = reel.read_posted(st)["posted"][0]
            self.assertEqual(rec["ig"], "m-vid-a")
            self.assertNotIn("ig_error", rec)
            # taken: it is not tried a third time
            _, calls3 = self.run_post(self.stories(), dhaka(15, 40), st)
            self.assertEqual(calls3["ig"], [])

    def test_instagram_is_tried_at_most_four_times_and_not_after_twelve_hours(self):
        with tempfile.TemporaryDirectory() as st:
            self.run_post(self.stories(), dhaka(14, 5), st, ig_error=social.FBError(0, "no"))
            for h in (15, 16, 17):
                self.run_post(self.stories(), dhaka(h, 5), st, ig_error=social.FBError(0, "no"))
            self.assertEqual(reel.read_posted(st)["posted"][0]["ig_tries"], 4)
            _, calls = self.run_post(self.stories(), dhaka(18, 5), st, ig_error=social.FBError(0, "no"))
            self.assertEqual(calls["ig"], [])

    def test_with_a_hoster_instagram_gets_public_addresses_of_the_file_and_of_the_facebook_copy_and_nothing_stays_on_the_site(self):
        with tempfile.TemporaryDirectory() as st:
            hosted = []

            def hoster(name, data):
                (Path(st) / reel.HOST_DIR).mkdir(exist_ok=True)
                (Path(st) / reel.HOST_DIR / name).write_bytes(data)
                hosted.append((name, data))
                return f"https://raw.example/{name}"

            with mock.patch.object(social, "video_source", return_value="https://fb.example/v.mp4"):
                out, calls = self.run_post(self.stories(), dhaka(14, 5), st, hoster=hoster, call_hosts=True)
            self.assertEqual([h[0] for h in calls["hosts"][0]], ["hosted file", "hosted copy from Facebook"])
            self.assertEqual(hosted, [("a.mp4", b"video-a"), ("a-fb.mp4", b"copy-of-https://fb.example/v.mp4")])
            self.assertFalse((Path(st) / reel.HOST_DIR).exists())                                # removed after the try: the next save drops it
            self.assertEqual(out["problems"], [])

    def test_a_retry_has_no_file_so_only_the_facebook_copy_is_offered(self):
        with tempfile.TemporaryDirectory() as st:
            self.run_post(self.stories(), dhaka(14, 5), st, ig_error=social.FBError(0, "ERROR 2207076"), hoster=lambda n, d: "u")
            _, calls = self.run_post(self.stories(), dhaka(14, 40), st, hoster=lambda n, d: "u")
            self.assertEqual([(c[0], c[2]) for c in calls["ig"]], [(None, "vid-a")])
            self.assertEqual([h[0] for h in calls["hosts"][0]], ["hosted copy from Facebook"])

    def test_without_a_hoster_the_old_way_is_kept(self):
        with tempfile.TemporaryDirectory() as st:
            _, calls = self.run_post(self.stories(), dhaka(14, 5), st)
            self.assertEqual(calls["hosts"], [None])

    def test_the_hoster_puts_the_file_on_the_branch_and_waits_until_it_can_be_read(self):
        with tempfile.TemporaryDirectory() as st:
            saved, asked = [], iter([False, False, True])
            host = reel.make_hoster(Path(st), "o/r", saver=lambda: saved.append(sorted(p.name for p in (Path(st) / "hosted").iterdir())),
                                    probe=lambda url: next(asked), sleep=lambda s: None)
            self.assertEqual(host("a.mp4", b"x"), "https://raw.githubusercontent.com/o/r/reels-posted/hosted/a.mp4")
            self.assertEqual(saved, [["a.mp4"]])                                                # the file was there when the branch was saved
            self.assertEqual((Path(st) / "hosted" / "a.mp4").read_bytes(), b"x")
            never = reel.make_hoster(Path(st), "o/r", saver=lambda: None, probe=lambda url: False, sleep=lambda s: None, tries=3)
            with self.assertRaises(social.FBError) as cm:
                never("b.mp4", b"y")
            self.assertIn("cannot be read", str(cm.exception))
            failing = reel.make_hoster(Path(st), "o/r", saver=mock.Mock(side_effect=subprocess.CalledProcessError(1, "git")), probe=lambda url: True)
            with self.assertRaises(social.FBError) as cm:
                failing("c.mp4", b"z")
            self.assertIn("could not put the video on the site", str(cm.exception))

    def test_reachable_reads_two_bytes_and_says_no_on_any_failure(self):
        class Resp:
            status = 206
            def __enter__(self): return self
            def __exit__(self, *a): return False
        seen = []
        def ok(req, timeout=0):
            seen.append(req.get_header("Range"))
            return Resp()
        self.assertTrue(reel.reachable("https://x/y.mp4", opener=ok))
        self.assertEqual(seen, ["bytes=0-1"])
        def boom(req, timeout=0):
            raise OSError("down")
        self.assertFalse(reel.reachable("https://x/y.mp4", opener=boom))

    def test_the_link_comment_goes_on_the_video_and_a_failure_on_one_place_falls_back_to_the_other(self):
        with tempfile.TemporaryDirectory() as st:
            _, calls = self.run_post(self.stories(), dhaka(14, 5), st)
            self.assertEqual([c[0] for c in calls["comment"]], ["vid-a"])
            self.assertFalse(reel.read_posted(st)["posted"][0]["link_pending"])
        with tempfile.TemporaryDirectory() as st:
            _, calls = self.run_post(self.stories(), dhaka(14, 5), st, comment_errors=("vid-a",))
            self.assertEqual([c[0] for c in calls["comment"]], ["vid-a", "post-a"])
            self.assertFalse(reel.read_posted(st)["posted"][0]["link_pending"])

    def test_a_link_comment_that_fails_everywhere_is_kept_pending_and_tried_again_without_doubling_it(self):
        with tempfile.TemporaryDirectory() as st:
            out, _ = self.run_post(self.stories(), dhaka(14, 5), st, comment_errors=("vid-a", "post-a"))
            self.assertTrue(reel.read_posted(st)["posted"][0]["link_pending"])
            self.assertTrue(any("did not go through" in p for p in out["problems"]))
            link = reel.read_posted(st)["posted"][0]["link"]
            # a retry that finds the comment already there only marks it done
            _, calls = self.run_post(self.stories(), dhaka(14, 40), st, seen_comments=(("vid-a", link),))
            self.assertEqual(calls["comment"], [])
            self.assertFalse(reel.read_posted(st)["posted"][0]["link_pending"])

    def test_a_retry_that_cannot_look_at_the_comments_posts_nothing(self):
        with tempfile.TemporaryDirectory() as st:
            self.run_post(self.stories(), dhaka(14, 5), st, comment_errors=("vid-a", "post-a"))
            _, calls = self.run_post(self.stories(), dhaka(14, 40), st, comment_errors=("vid-a", "post-a"))
            self.assertEqual(calls["comment"], [])                                       # it could not look, so it does not risk a second comment
            self.assertTrue(reel.read_posted(st)["posted"][0]["link_pending"])

    def test_an_old_record_without_the_caption_still_gets_an_instagram_text(self):
        old = {"id": "z", "t": dhaka(14, 1).isoformat(), "title": "পুরোনো খবর", "urls": [], "fb": "vid-z", "link": "বিস্তারিত: x", "link_pending": False,
               "ig_error": "ERROR"}
        with tempfile.TemporaryDirectory() as st:
            reel.write_posted(Path(st), {"posted": [old], "failed": {}}, dhaka(14, 2))
            _, calls = self.run_post(self.stories(), dhaka(14, 30), st)
            self.assertEqual(calls["ig"][0][2], "vid-z")
            self.assertIn("পুরোনো খবর", calls["ig"][0][1])
            self.assertIn("#BeyondBangla", calls["ig"][0][1])

    def test_nothing_is_made_when_posting_is_off_or_there_is_no_token(self):
        with tempfile.TemporaryDirectory() as st:
            out, calls = self.run_post(self.stories(), dhaka(20, 5), st, cfg_over={"reel_post": False})
            self.assertEqual((out["made"], calls["fb"]), (0, []))
            self.assertIn("switched off", out["note"])
            out, calls = self.run_post(self.stories(), dhaka(20, 5), st, env={})
            self.assertEqual((out["made"], out["mode"], calls["fb"]), (0, "dry run", []))

    def test_an_asked_for_count_is_followed(self):
        with tempfile.TemporaryDirectory() as st:
            out, _ = self.run_post(self.stories(), dhaka(9, 0), st, count=1)             # no slot has come, but one was asked for
            self.assertEqual([p["id"] for p in out["posted"]], ["a"])


class MetaCallTests(unittest.TestCase):
    """The calls to Facebook and Instagram, with the network replaced by a recorder."""

    def run_calls(self, fn, replies):
        seen = []

        def fake(url, body, headers, token, timeout, method="POST"):
            seen.append((url, body, dict(headers), method))
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        with mock.patch.object(social, "_graph", fake):
            res = fn()
        return res, seen

    def test_a_facebook_reel_is_started_uploaded_whole_and_finished_public(self):
        replies = [{"video_id": "V1", "upload_url": "https://rupload.facebook.com/video-upload/v25.0/V1"}, {"success": True}, {"success": True},
                   {"status": {"processing_phase": {"status": "in_progress"}, "publishing_phase": {"status": "not_started"}}},
                   {"status": {"processing_phase": {"status": "complete"}, "publishing_phase": {"status": "complete"}}}]
        res, seen = self.run_calls(lambda: social.post_reel("P1", "TOK", b"MP4DATA", "text #tag", sleep=lambda s: None), replies)
        self.assertEqual(res, {"id": "V1", "post_id": "", "done": True})
        self.assertEqual(seen[0][0], "https://graph.facebook.com/v25.0/P1/video_reels")
        self.assertIn(b"upload_phase=start", seen[0][1])
        self.assertEqual(seen[1][0], "https://rupload.facebook.com/video-upload/v25.0/V1")
        self.assertEqual(seen[1][1], b"MP4DATA")
        self.assertEqual((seen[1][2]["Authorization"], seen[1][2]["offset"], seen[1][2]["file_size"]), ("OAuth TOK", "0", "7"))
        self.assertIn(b"upload_phase=finish", seen[2][1])
        self.assertIn(b"video_state=PUBLISHED", seen[2][1])
        self.assertIn(b"video_id=V1", seen[2][1])
        self.assertEqual(seen[3][3], "GET")
        self.assertIn("V1?fields=status", seen[3][0])

    def test_a_facebook_reel_that_cannot_be_processed_raises_with_the_reason(self):
        replies = [{"video_id": "V1", "upload_url": "u"}, {"success": True}, {"success": True},
                   {"status": {"processing_phase": {"status": "error", "error": {"message": "Resolution too low"}}}}]
        with self.assertRaises(social.FBError) as cm:
            self.run_calls(lambda: social.post_reel("P1", "TOK", b"x", "t", sleep=lambda s: None), replies)
        self.assertIn("Resolution too low", str(cm.exception))

    def test_if_the_waiting_fails_the_reel_still_counts_as_posted(self):
        replies = [{"video_id": "V1", "upload_url": "u"}, {"success": True}, {"success": True, "post_id": "PP"}, social.FBError(400, "no status")]
        res, _ = self.run_calls(lambda: social.post_reel("P1", "TOK", b"x", "t", sleep=lambda s: None), replies)
        self.assertEqual((res["id"], res["post_id"], res["done"]), ("V1", "PP", False))

    def test_an_instagram_reel_is_first_given_the_address_of_the_video_on_facebook_then_published_when_ready(self):
        replies = [{"id": "C1"}, {"status_code": "IN_PROGRESS"}, {"status_code": "FINISHED"}, {"id": "M1"}]
        res, seen = self.run_calls(lambda: social.instagram_reel("IG1", "TOK", b"MP4DATA", "cap", sleep=lambda s: None,
                                                                 source=lambda: "https://video.example/v.mp4"), replies)
        self.assertEqual(res, {"id": "M1"})
        self.assertIn(b"media_type=REELS", seen[0][1])
        self.assertIn(b"video_url=https%3A%2F%2Fvideo.example%2Fv.mp4", seen[0][1])
        self.assertIn(b"share_to_feed=true", seen[0][1])
        self.assertNotIn(b"upload_type", seen[0][1])
        self.assertIn("C1?fields=status_code", seen[1][0])
        self.assertTrue(seen[3][0].endswith("/IG1/media_publish"))
        self.assertIn(b"creation_id=C1", seen[3][1])

    def test_if_instagram_cannot_take_the_address_the_file_itself_is_uploaded(self):
        replies = [{"id": "C1"}, {"status_code": "ERROR", "status": "Error: 2207076"},
                   {"id": "C2", "uri": "https://rupload.facebook.com/ig-api-upload/v25.0/C2"}, {"success": True}, {"status_code": "FINISHED"}, {"id": "M2"}]
        res, seen = self.run_calls(lambda: social.instagram_reel("IG1", "TOK", b"MP4DATA", "cap", sleep=lambda s: None,
                                                                 source=lambda: "https://video.example/v.mp4"), replies)
        self.assertEqual(res, {"id": "M2"})
        self.assertIn(b"upload_type=resumable", seen[2][1])
        self.assertEqual((seen[3][0], seen[3][1], seen[3][2]["file_size"], seen[3][2]["Authorization"]),
                         ("https://rupload.facebook.com/ig-api-upload/v25.0/C2", b"MP4DATA", "7", "OAuth TOK"))
        self.assertIn(b"creation_id=C2", seen[5][1])

    def test_a_retry_without_the_file_uses_only_the_address(self):
        replies = [{"id": "C1"}, {"status_code": "ERROR", "status": "Error: 2207076"}]
        with self.assertRaises(social.FBError) as cm:
            self.run_calls(lambda: social.instagram_reel("IG1", "TOK", None, "cap", sleep=lambda s: None, source=lambda: "https://v.example/v.mp4"), replies)
        self.assertIn("by address", str(cm.exception))
        self.assertNotIn("by upload", str(cm.exception))

    def test_when_both_ways_fail_the_error_tells_the_reason_of_each_and_a_token_problem_stops_at_once(self):
        replies = [social.FBError(400, "no address", 100), {"id": "C2", "uri": "u"}, {"success": True}, {"status_code": "ERROR", "status": "Error: 2207076"}]
        with self.assertRaises(social.FBError) as cm:
            self.run_calls(lambda: social.instagram_reel("IG1", "TOK", b"x", "cap", sleep=lambda s: None, source=lambda: "https://v.example/v.mp4"), replies)
        self.assertIn("by address: no address", str(cm.exception))
        self.assertIn("by upload: Instagram could not take the reel (ERROR: Error: 2207076)", str(cm.exception))
        replies = [social.FBError(400, "token", 190)]
        with self.assertRaises(social.FBError) as cm:
            self.run_calls(lambda: social.instagram_reel("IG1", "TOK", b"x", "cap", sleep=lambda s: None, source=lambda: "https://v.example/v.mp4"), replies)
        self.assertEqual(cm.exception.code, 190)
        self.assertEqual(replies, [])                                                  # the file way was not tried

    def test_public_addresses_are_tried_in_order_before_the_file(self):
        replies = [{"id": "C1"}, {"status_code": "ERROR", "status": "Error: 2207076"}, {"id": "C2"}, {"status_code": "FINISHED"}, {"id": "M3"}]
        res, seen = self.run_calls(lambda: social.instagram_reel("IG1", "TOK", b"MP4DATA", "cap", sleep=lambda s: None,
                                                                 sources=[("hosted file", lambda: "https://raw.example/a.mp4"),
                                                                          ("hosted copy", lambda: "https://raw.example/a-fb.mp4")]), replies)
        self.assertEqual(res, {"id": "M3"})
        self.assertIn(b"video_url=https%3A%2F%2Fraw.example%2Fa.mp4", seen[0][1])
        self.assertIn(b"video_url=https%3A%2F%2Fraw.example%2Fa-fb.mp4", seen[2][1])
        self.assertIn(b"creation_id=C2", seen[4][1])
        self.assertTrue(all(b"upload_type" not in s[1] for s in seen if s[1]))              # the file was not needed

    def test_when_every_way_fails_the_error_names_each_one(self):
        replies = [{"id": "C1"}, {"status_code": "ERROR", "status": "E1"}, {"id": "C3", "uri": "u"}, {"success": True}, {"status_code": "ERROR", "status": "E3"}]
        with self.assertRaises(social.FBError) as cm:
            self.run_calls(lambda: social.instagram_reel("IG1", "TOK", b"x", "cap", sleep=lambda s: None,
                                                         sources=[("hosted file", lambda: "https://raw.example/a.mp4"),
                                                                  ("hosted copy", lambda: (_ for _ in ()).throw(social.FBError(0, "no copy")))]), replies)
        text = str(cm.exception)
        self.assertIn("hosted file: Instagram could not take the reel (ERROR: E1)", text)
        self.assertIn("hosted copy: no copy", text)
        self.assertIn("by upload: Instagram could not take the reel (ERROR: E3)", text)

    def test_given_hosts_the_address_on_facebook_is_not_used(self):
        with mock.patch.object(social, "instagram_reel", return_value={"id": "M"}) as ir, \
                mock.patch.object(social, "video_source", side_effect=AssertionError("must not be asked")):
            hosts = [("hosted file", lambda: "u")]
            res = social.post_instagram_reel("P", "TOK", b"v", "t", ig_id="IG1", fb_video_id="V1", hosts=hosts)
        self.assertEqual(res, {"ig_id": "IG1", "media": "M"})
        self.assertIsNone(ir.call_args.kwargs["source"])
        self.assertEqual(ir.call_args.kwargs["sources"], hosts)

    def test_comments_of_a_video_can_be_looked_at_to_avoid_a_second_one(self):
        replies = [{"data": [{"message": "other"}, {"message": "বিস্তারিত: https://x/y.html"}]}, {"data": []}]
        res, seen = self.run_calls(lambda: (social.has_comment("V1", "TOK", "বিস্তারিত: https://x/y.html"), social.has_comment("V1", "TOK", "z")), replies)
        self.assertEqual(res, (True, False))
        self.assertIn("V1/comments?", seen[0][0])


@unittest.skipUnless(importlib.util.find_spec("PIL"), "needs pillow")
class PhotoShapeTests(unittest.TestCase):
    def png(self, w, h):
        import io
        from PIL import Image
        b = io.BytesIO()
        Image.new("RGB", (w, h), (90, 120, 150)).save(b, "PNG")
        return b.getvalue()

    def test_banners_page_captures_and_thumbnails_are_not_used_as_reel_photos(self):
        self.assertFalse(reel.odd_shape(self.png(1200, 800), CFG))
        self.assertFalse(reel.odd_shape(self.png(800, 1000), CFG))
        self.assertTrue(reel.odd_shape(self.png(1600, 400), CFG))     # a banner
        self.assertTrue(reel.odd_shape(self.png(500, 1500), CFG))     # a tall page capture
        self.assertTrue(reel.odd_shape(self.png(300, 300), CFG))      # a thumbnail
        self.assertFalse(reel.odd_shape(b"not a picture", CFG))       # unreadable pictures are dropped where they are hashed

    def test_an_outlet_on_the_block_list_gives_no_reel_photo(self):
        c = story("q", n=4)
        seen = []
        def get(url, ua, max_upscale=2.0):
            seen.append(url)
            return (self.png(1200, 800) + bytes([len(seen)]), "png")
        with mock.patch.object(reel, "ahash", side_effect=lambda d: d[-1] * 0x0101010101010101 % (1 << 64)), mock.patch.object(reel.cutcard, "padded_sides", return_value=False):
            got = reel.pick_photos(c, dict(CFG, reel_photo_block_outlets=["o0"]), get, NOW, {})
        self.assertNotIn("https://a0.example/p.jpg", seen)
        self.assertEqual(len(got), 3)


@unittest.skipUnless(HAVE_VIDEO_TOOLS, "needs ffmpeg, Chrome and pillow")
class VideoTests(unittest.TestCase):
    def test_a_whole_reel_is_made_with_the_right_size_and_length(self):
        from PIL import Image
        import io

        def jpg(color):
            b = io.BytesIO()
            Image.new("RGB", (900, 600), color).save(b, "JPEG")
            return b.getvalue()

        def tone(text, path, cfg, env):
            secs = max(1.2, len(text) * 0.05)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=220:duration={secs}", "-q:a", "5", str(path)], check=True)

        c = story("t1")
        script = reel.build_script(c, CFG, reel.load_fixes())
        photos = [(jpg((200, 40, 40)), "u1", "o0"), (jpg((40, 200, 40)), "u2", "o1"), (jpg((40, 40, 200)), "u3", "o2")]
        with tempfile.TemporaryDirectory() as tmp:
            res = reel.make_reel(c, script, photos, CFG, {}, {"o0": "এক"}, Path(tmp), NOW, providers={"fake": tone}, chrome="") \
                if False else reel.make_reel(c, script, photos, dict(CFG, reel_providers=["fake"]), {}, {"o0": "এক"}, Path(tmp), NOW, providers={"fake": tone})
            out = Path(tmp) / res["file"]
            info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out)], capture_output=True, check=True).stdout)
            v = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual((v["width"], v["height"]), (1080, 1920))
            self.assertTrue(any(s["codec_type"] == "audio" for s in info["streams"]))
            self.assertGreater(res["seconds"], reel.END_SECONDS + 5)
            self.assertEqual(res["voice"], "fake")


if __name__ == "__main__":
    unittest.main()
