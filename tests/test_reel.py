"""Tests for the draft reels (aggregator/reel.py). Needs no network. The picture and video tests run only where
ffmpeg, Chrome and pillow are installed."""
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
import wave
from datetime import datetime, timezone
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
        return c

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
