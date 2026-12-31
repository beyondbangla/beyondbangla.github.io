"""Draft news reels: the story's photos as a slideshow, a Bangla voice reading the headline and the publishers' summary,
captions on the picture, the Beyond Bangla frame and an end card with the logo.

   python -m aggregator.reel draft --data data --out reel_out        (drafts only: never posts)
   python -m aggregator.reel post --data data --state reel_state     (makes the reels that are due and posts them)

`draft` never posts and never touches the website. `post` posts to the Facebook Page and Instagram, at the slots in config.json.
Needs ffmpeg, Chrome and pillow. For the voice it needs one of: an Azure Speech key (AZURE_SPEECH_KEY and
AZURE_SPEECH_REGION in the environment), or the `edge-tts` package, or the `gTTS` package. If something is missing,
the report says so and nothing breaks.

Rules kept on purpose:
  - no picture or sentence is made up: the voice reads the headline and a summary the publishers wrote;
  - the reel carries no credit line, no "voice: AI" line and no closing sentence: it ends on the Beyond Bangla logo;
  - stories about arrests, killings and the like are left out (`reel_skip_words` in config.json);
  - a story needs enough sharp, different photos, or it is skipped.
The layout keeps everything that matters in the middle 4:5 part of the 9:16 picture, so Instagram's crops do not cut it.
"""
import argparse
import asyncio
import base64
import html
import io
import json
import math
import os
import re
import unicodedata
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import cutcard, lead, social, topics

ROOT = Path(__file__).resolve().parent.parent
W, H = 1080, 1920
FPS = 30
WIN_X, WIN_Y, WIN_W, WIN_H = 50, 618, 980, 925     # the picture window
CAP_H = 260                                        # caption band: bottom of the window
CAP_Y = WIN_Y + WIN_H - CAP_H
END_SECONDS = 2.5
FADE = 0.5                                         # cross-fade between photos
LEAD, GAP, TAIL = 0.6, 0.35, 1.0                   # silence before, between sentences, after
CHUNK_CHARS = 84                                   # characters per caption (three lines at most)

# Words a reel must not carry (killings, arrests, abuse): a computer voice over a slideshow is the wrong way to tell them.
DEFAULT_REEL_SKIP = list(social.DEFAULT_SKIP_WORDS) + cutcard.ARREST_WORDS + ["নিহত", "হত্যা", "খুন", "গুলিতে", "দুর্ঘটনায়", "মরদেহ"]

# How the voice is told to say things it gets wrong. `reel_voice.json` in the project folder can add to this list.
DEFAULT_FIXES = [
    ["মো:", "মোহাম্মদ"], ["মো.", "মোহাম্মদ"], ["মোঃ", "মোহাম্মদ"], ["ড.", "ডক্টর"], ["ডা.", "ডাক্তার"], ["প্রফ.", "প্রফেসর"],
    ["Beyond Bangla", "বিয়ন্ড বাংলা"], ["BNP", "বিএনপি"], ["AI", "এআই"], ["%", " শতাংশ"], ["৳", "টাকা "],
]


class TTSError(Exception):
    pass


# ---------------------------------------------------------------- the words


def load_fixes() -> list:
    out = [list(p) for p in DEFAULT_FIXES]
    try:
        extra = json.loads((ROOT / "reel_voice.json").read_text(encoding="utf-8")).get("replace", [])
        out += [list(p) for p in extra if isinstance(p, (list, tuple)) and len(p) == 2]
    except (OSError, ValueError):
        pass
    return out


def for_voice(text: str, fixes: list) -> str:
    """The text as the voice should read it: no links or tags, the known mispronunciations replaced, no marks it reads aloud."""
    t = re.sub(r"https?://\S+|#\S+", " ", text)
    for a, b in sorted(fixes, key=lambda p: -len(p[0])):
        t = t.replace(a, b)
    t = t.replace("—", ", ").replace("–", ", ").replace("…", "")
    t = re.sub(r"[\"“”‘’'«»()\[\]]", "", t)
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\s+([,।?!])", r"\1", t).strip(" ,;:")
    return t


SPLIT = re.compile(r"(?<=[।?!])\s+")   # not after a full stop: "মো." and "ড." are abbreviations
TERMINAL = "।?!."
# "ইন্না লিল্লাহি ওয়া ইন্না ইলাইহি রাজিউন" is spelled many ways and often appears twice in one report: it is left out
DUA = re.compile(r"\(?\s*ইন্না\s*লিল্লা[\u0980-\u09FF]*\s*ওয়া\s*ইন্না\s*ইলা[\u0980-\u09FF]*\s*রা[\u0980-\u09FF]*ন\s*\)?"
                 r"|\(?\s*ইন্না\s*লিল্লা[\u0980-\u09FF]*\s*ওয়াইন্না\s*ইলা[\u0980-\u09FF]*\s*রা[\u0980-\u09FF]*ন\s*\)?")


def without_dua(sentence: str) -> str:
    """The sentence without the death prayer; "" when nothing but the prayer was there."""
    t = DUA.sub(" ", unicodedata.normalize("NFC", sentence))   # "য়" is one sign in some feeds and two in others
    t = re.sub(r"\s+([,।?!])", r"\1", " ".join(t.split())).strip(" ,;:")
    t = t.lstrip("।?!. ")
    body = t.rstrip(TERMINAL + " ")
    if len(body) < 12:
        return ""
    return t if t[-1] in TERMINAL else t + "।"


def sentences(text: str, limit: int) -> list:
    """Whole sentences, in order, up to `limit` characters in all."""
    out, used = [], 0
    for part in SPLIT.split(" ".join(text.split())):
        part = part.strip()
        if len(part) < 4:
            continue
        if used + len(part) > limit and out:
            break
        out.append(part)
        used += len(part)
    return out


def end_mark(text: str) -> str:
    return text if text[-1] in "।?!" else text.rstrip(".,;:… ") + "।"


WEEKDAYS = "শনিবার|রবিবার|সোমবার|মঙ্গলবার|বুধবার|বৃহস্পতিবার|শুক্রবার"
MONTHS = "জানুয়ারি|ফেব্রুয়ারি|মার্চ|এপ্রিল|মে|জুন|জুলাই|আগস্ট|সেপ্টেম্বর|অক্টোবর|নভেম্বর|ডিসেম্বর"
TODAY_WORD = re.compile(rf"আজ\s+({WEEKDAYS}|[০-৯]+\s+(?:{MONTHS}))")
RELATIVE = re.compile(r"(?<![\u0980-\u09FF])(আজ|আজই|আজকে|আজকের|গতকাল|আগামীকাল|কাল|পরশু|গতরাত|গতরাতে)(?![\u0980-\u09FF])")
DHAKA = timezone(timedelta(hours=6))


def timeless(sentence: str) -> str:
    """A reel is watched later, so "আজ মঙ্গলবার" becomes "মঙ্গলবার" and "আজ ৩০ ডিসেম্বর" becomes "৩০ ডিসেম্বর". A sentence
    with any other "today", "yesterday" or "tomorrow" is dropped (empty string): it would be wrong the next day."""
    sentence = TODAY_WORD.sub(r"\1", sentence)
    return "" if RELATIVE.search(sentence) else sentence


# A sentence from a second outlet that starts with one of these leans on the sentence before it, so it is not used.
LEANING = {"তিনি", "তাঁর", "তার", "তাদের", "তাঁদের", "তাঁরা", "তারা", "এ", "এই", "এতে", "এর", "এসব", "এসময়", "ওই", "সেখানে", "সে",
           "পরে", "এরপর", "তবে", "এছাড়া", "এছাড়াও", "একই", "এদিকে", "ওদিকে", "আর", "এমনকি", "অন্যদিকে",
           "তাকে", "তাঁকে", "তাদেরকে", "যার", "যাঁর", "যাদের", "এটি", "এটা", "সেটি", "সেটা", "তখন", "ফলে", "কিন্তু", "অথচ", "যদিও"}


def same_thing(a: set, b: set, at: float = 0.6) -> bool:
    """True when the smaller of two word sets is mostly inside the other: the same fact said twice."""
    return bool(a and b) and len(a & b) / min(len(a), len(b)) >= at


def read_descriptions(c: dict, cfg: dict, meta: dict, now, ua: str, fetch=None, direct_ids=frozenset()) -> list:
    """The publishers' own summaries of the story, best-matching headline first: feed summaries, summaries already read
    from story pages, then (when `fetch` is given) the summary line of the pages of a few outlets that allow it.
    Stops reading pages once there is enough text. Pages are read the way the site reads them (robots.txt respected)."""
    head = title_words(c["title"])
    need = int(cfg.get("reel_summary_chars", 600)) * 2
    left = int(cfg.get("reel_page_reads", 8))
    arts = sorted(sorted(c["articles"], key=lambda a: a["pub"], reverse=True), key=lambda a: -title_match(a, c))
    got, asked = [], set()

    def relevant(d: str) -> bool:
        return not head or len(head & title_words(d)) / len(head) >= 0.2   # not a site tagline or an ad line

    for a in arts:
        d = " ".join(str(a.get("desc") or (meta.get(a["url"]) or {}).get("desc") or "").split())
        if d and d not in got and relevant(d):
            got.append(d)
    for a in arts:
        if fetch is None or left <= 0 or sum(len(d) for d in got) >= need:
            break
        if a["outlet"] not in direct_ids or a["outlet"] in asked or a.get("desc") or a["url"] in meta:
            continue  # one page per outlet, and no page twice (a page already read is in `meta`)
        asked.add(a["outlet"])
        left -= 1
        try:
            page = dict(fetch(a["url"], ua))
        except Exception:
            continue
        page["t"] = now.isoformat() if now else ""
        meta[a["url"]] = page
        d = " ".join(str(page.get("desc") or "").split())
        if d and d not in got and relevant(d):
            got.append(d)
    return got


def summary_sentences(c: dict, cfg: dict, meta: dict = None, now=None, ua: str = "", fetch=None, direct_ids=frozenset(),
                      descs: list = None) -> tuple:
    """(sentences, why): as much detail as the publishers' summaries give, in whole sentences, with nothing said twice.
    The first summary is taken in order; sentences of the other outlets are added when they add a new fact and do not lean
    on a sentence we do not have. `why` is "skip-word in the summary" when sentences were left out for that reason.
    A story of a category in `reel_one_source_cats` (politics) takes its sentences from ONE outlet's summary only: what one
    outlet says is not mixed with what another says. `descs` are the summaries to use (read from the story when not given)."""
    meta = {} if meta is None else meta
    if descs is None:
        descs = read_descriptions(c, cfg, meta, now, ua, fetch, direct_ids)
        if c.get("cat") in cfg.get("reel_one_source_cats", ["politics"]) and len(descs) > 1:
            need, best = int(cfg.get("reel_min_summary", 2)), ([], "")
            for d in descs:
                got = summary_sentences(c, cfg, meta, now, ua, fetch, direct_ids, descs=[d])
                if len(got[0]) >= need:
                    return got
                best = max(best, got, key=lambda g: len(g[0]))
            return best
    limit, most = int(cfg.get("reel_summary_chars", 600)), int(cfg.get("reel_max_sentences", 8))
    skip = [w.lower() for w in cfg.get("reel_skip_words", DEFAULT_REEL_SKIP)]
    head = title_words(c["title"])
    seen = []
    out, used, why = [], 0, ""
    for n, desc in enumerate(descs):
        gap = n > 0   # a new summary starts without context, and so does the text after a sentence we left out
        for sent in SPLIT.split(desc):
            sent = timeless(sent.strip())
            if not sent:
                gap = True
                continue
            if sent[-1] not in TERMINAL or sent.endswith(("..", "…")):
                break  # the feed cut this summary off here ("..." or no ending mark)
            sent = without_dua(sent)
            if not sent:
                gap = True
                continue
            if any(w in sent.lower() for w in skip):
                why, gap = "skip-word in the summary", True
                continue
            words = title_words(sent)
            same = 0.6 if n == 0 else 0.4   # the same event told again by another outlet is caught sooner
            if len(sent) < 20 or len(words - head) < 3 or any(same_thing(words, o, same) for o in seen) or (gap and sent.split()[0] in LEANING):
                gap = gap or len(sent) < 20
                continue
            if used + len(sent) > limit or len(out) >= most:
                return out, why
            seen.append(words)
            out.append(sent)
            used += len(sent)
            gap = False
    return out, why


def build_script(c: dict, cfg: dict, fixes: list, now=None, meta: dict = None, fetch=None, direct_ids=frozenset()) -> list:
    """[{'show': what the caption says, 'say': what the voice reads}]: the headline, then as many whole sentences of the
    publishers' summaries as there are (up to `reel_summary_chars`). No closing line, no outlet is named."""
    sents, _why = summary_sentences(c, cfg, meta, now, cfg.get("user_agent", ""), fetch, direct_ids)
    parts = [end_mark(c["title"].strip())] + [end_mark(x) for x in sents]
    out = [{"show": p, "say": for_voice(p, fixes)} for p in parts]
    return [s for s in out if s["say"]]


def reel_caption(c: dict, script: list, lexicon, cfg: dict) -> str:
    """The post text for the reel: the headline, the complete summary sentences it reads, a pointer to the comment, and
    hashtags. No outlet is named."""
    said = " ".join(s["show"] for s in script[1:])
    parts = [c["title"]] + ([said] if said else []) + ["বিস্তারিত কমেন্টে।", " ".join(social.hashtags(c, lexicon, cfg))]
    return "\n\n".join(parts)


def chunk(text: str, limit: int = CHUNK_CHARS) -> list:
    """Split a sentence into caption pieces of at most `limit` characters, at word breaks, with balanced lengths."""
    if len(text) <= limit:
        return [text]
    n = -(-len(text) // limit)
    words, target, out, cur = text.split(), len(text) / n, [], ""
    for w in words:
        nxt = f"{cur} {w}".strip()
        if cur and len(nxt) > target and len(out) < n - 1:
            out.append(cur)
            cur = w
        else:
            cur = nxt
    if cur:
        out.append(cur)
    return out


# ---------------------------------------------------------------- the voice


def tts_azure(text: str, path: Path, cfg: dict, env: dict) -> None:
    key, region = env.get("AZURE_SPEECH_KEY", ""), env.get("AZURE_SPEECH_REGION", "")
    if not key or not region:
        raise TTSError("no Azure key")
    voice = cfg.get("reel_voice", "bn-BD-NabanitaNeural")
    ssml = (f"<speak version='1.0' xml:lang='bn-BD' xmlns='http://www.w3.org/2001/10/synthesis'>"
            f"<voice name='{html.escape(voice)}'>{html.escape(text)}</voice></speak>")
    req = urllib.request.Request(
        f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1", data=ssml.encode("utf-8"),
        headers={"Ocp-Apim-Subscription-Key": key, "Content-Type": "application/ssml+xml",
                 "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3", "User-Agent": "BeyondBanglaBot"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        path.write_bytes(resp.read())


def tts_edge(text: str, path: Path, cfg: dict, env: dict) -> None:
    try:
        import edge_tts
    except ImportError as exc:
        raise TTSError("edge-tts is not installed") from exc
    comm = edge_tts.Communicate(text, cfg.get("reel_voice", "bn-BD-NabanitaNeural"), rate=cfg.get("reel_rate", "+0%"))
    asyncio.run(comm.save(str(path)))


def tts_gtts(text: str, path: Path, cfg: dict, env: dict) -> None:
    try:
        from gtts import gTTS
    except ImportError as exc:
        raise TTSError("gTTS is not installed") from exc
    gTTS(text=text, lang="bn").save(str(path))


PROVIDERS = {"azure": tts_azure, "edge": tts_edge, "gtts": tts_gtts}


def synthesize(text: str, path: Path, cfg: dict, env: dict, providers: dict = None, order: list = None, tries: int = 2) -> str:
    """Make the voice file for one sentence with the first provider that works. Returns the provider's name."""
    providers = providers or PROVIDERS
    errors = []
    for name in (order or cfg.get("reel_providers", ["azure", "edge", "gtts"])):
        fn = providers.get(name)
        if not fn:
            continue
        for attempt in range(tries):
            try:
                fn(text, path, cfg, env)
                if path.exists() and path.stat().st_size > 800:
                    return name
                errors.append(f"{name}: empty answer")
            except TTSError as exc:
                errors.append(f"{name}: {exc}")
                break  # not available at all: do not retry
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:120]}")
            time.sleep(1.5 if attempt + 1 < tries else 0)
    raise TTSError("; ".join(errors) or "no voice provider")


# ---------------------------------------------------------------- sound and time


def run(cmd: list, timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, check=True)


def probe_seconds(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)]).stdout
    return float(out.decode().strip())


def to_wav(src: Path, dst: Path) -> None:
    run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-ac", "1", "-ar", "24000", "-sample_fmt", "s16", str(dst)])


def read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, 24000, 2), "unexpected wav format"
        return w.readframes(w.getnframes())


def make_narration(wavs: list, out: Path) -> dict:
    """Join the sentence voices with the silences into one wav. Returns {'total', 'starts', 'ends'} in seconds."""
    rate = 24000
    silence = lambda s: b"\x00\x00" * int(round(s * rate))
    pcm, starts, ends, t = [silence(LEAD)], [], [], LEAD
    for i, wv in enumerate(wavs):
        data = read_wav(wv)
        dur = len(data) / 2 / rate
        starts.append(t)
        ends.append(t + dur)
        pcm.append(data)
        t += dur
        gap = TAIL if i == len(wavs) - 1 else GAP
        pcm.append(silence(gap))
        t += gap
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(pcm))
    return {"total": t, "starts": starts, "ends": ends}


def fit_length(durs: list, budget: float, max_speed: float = 1.12) -> tuple:
    """(how many sentences, speed) so that the voice track is at most `budget` seconds. The headline always stays. More
    sentences are kept by speaking a little faster (never above `max_speed`); sentences are dropped from the end only when
    that is not enough. The speed is 1.0 when the sentences fit as they are."""
    def fixed(k: int) -> float:
        return LEAD + TAIL + GAP * (k - 1)
    keep = 1
    for k in range(1, len(durs) + 1):
        if budget - fixed(k) > 0 and sum(durs[:k]) / max_speed <= budget - fixed(k):
            keep = k
        else:
            break
    room = budget - fixed(keep)
    speed = sum(durs[:keep]) / room if room > 0 else max_speed
    return keep, min(max(1.0, math.ceil(speed * 1000) / 1000), max_speed)


def wav_seconds(path: Path) -> float:
    return len(read_wav(path)) / 2 / 24000


def speed_up(src: Path, dst: Path, speed: float) -> None:
    run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-filter:a", f"atempo={speed:.4f}", "-ac", "1", "-ar", "24000",
         "-sample_fmt", "s16", str(dst)])


QUOTES = (("‘", "’"), ("“", "”"))


def balanced(piece: str) -> str:
    """A caption piece with no quote mark left open: a sentence cut into pieces can split a quotation."""
    for a, b in QUOTES:
        if piece.count(a) != piece.count(b):
            piece = piece.replace(a, "").replace(b, "")
    return piece


def caption_cues(script: list, starts: list, ends: list, total: float) -> list:
    """[(start, end, text)] with no holes: each sentence's captions share the sentence's voice time by length, and the
    last caption of a sentence stays until the next sentence starts."""
    cues = []
    for i, s in enumerate(script):
        pieces = [balanced(p) for p in chunk(s["show"])]
        weights = [max(1, len(p)) for p in pieces]
        span_end = starts[i + 1] if i + 1 < len(script) else total
        voiced = ends[i] - starts[i]
        t = starts[i] if i else 0.0
        for p, wt in zip(pieces, weights):
            t2 = t + (voiced * wt / sum(weights) if p is not pieces[-1] else 0)
            end = span_end if p is pieces[-1] else t2
            cues.append((t, end, p))
            t = end
    return cues


# ---------------------------------------------------------------- the pictures


def ahash(data: bytes) -> int:
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("L").resize((8, 8))
    px = list(im.getdata())
    avg = sum(px) / 64
    return sum(1 << i for i, v in enumerate(px) if v > avg)


def prep_photo(data: bytes, out: Path) -> None:
    """Crop the photo to the window's shape at twice the window size (room for the slow zoom) and save it as a JPEG."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im = ImageOps.fit(im, (WIN_W * 2, WIN_H * 2), Image.LANCZOS, centering=(0.5, 0.35))
    im.save(out, "JPEG", quality=90)


WORD_SPLIT = re.compile(r"[\s,।?!:;\-–—\"“”'‘’()\[\]/|]+")


def title_words(t: str) -> set:
    return {w for w in WORD_SPLIT.split(t or "") if len(w) >= 2}


def title_match(a: dict, c: dict) -> float:
    """How much of the story's headline an article's own headline shares (0 to 1)."""
    x, y = title_words(c["title"]), title_words(a.get("title", ""))
    return len(x & y) / len(x | y) if x | y else 0.0


def ranked_photos(c: dict, meta: dict) -> list:
    """[(url, outlet, match)] with the photos of the articles that match the story's headline best first, so a
    side story in the same group (a different place, another event) does not give the opening picture."""
    out, seen = [], set()
    for a in sorted(c["articles"], key=lambda a: a["pub"], reverse=True):
        m = title_match(a, c)
        for img in (a.get("img"), (meta.get(a["url"]) or {}).get("img")):
            if img and img not in seen:
                seen.add(img)
                out.append((img, a["outlet"], m))
    out.sort(key=lambda t: -t[2])  # stable: newest first among equals
    return out


def odd_shape(data: bytes, cfg: dict) -> bool:
    """True for a picture that is not shaped like a news photo: a banner, a tall page capture, a thumbnail. Screenshots of
    web pages and posters are mostly like this. The limits are `reel_photo_ratio` (width / height) and `reel_photo_min_side`."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
    except Exception:
        return False   # a picture that cannot be read is dropped later, where it is hashed
    lo, hi = cfg.get("reel_photo_ratio", [0.5, 2.4])
    return min(w, h) < int(cfg.get("reel_photo_min_side", 360)) or not lo <= w / h <= hi


def pick_photos(c: dict, cfg: dict, get_image, now: datetime, meta: dict) -> list:
    """Up to `reel_max_photos` sharp, different photos of the story: [(bytes, url, outlet)]. Photos from articles that
    hardly match the headline (below `reel_photo_match`) are used only when too few good ones are found."""
    ua = cfg["user_agent"]
    want, found, hashes = int(cfg.get("reel_max_photos", 5)), [], []
    least, match_floor = int(cfg.get("reel_min_photos", 2)), float(cfg.get("reel_photo_match", 0.3))
    tries, blocked = 0, set(cfg.get("reel_photo_block_outlets", []))
    for url, outlet, match in ranked_photos(c, meta):
        if len(found) >= want or tries >= int(cfg.get("reel_photo_tries", 14)):
            break
        if outlet in blocked:
            continue   # an outlet whose pictures the owner does not want in reels
        if match < match_floor and len(found) >= least:
            break
        tries += 1
        try:
            got = get_image(url, ua, max_upscale=float(cfg.get("reel_max_upscale", 2.0)))
        except Exception:
            got = None
        if not got or cutcard.padded_sides(got[0]) or odd_shape(got[0], cfg):
            continue
        try:
            h = ahash(got[0])
        except Exception:
            continue
        if any(bin(h ^ o).count("1") <= 6 for o in hashes):
            continue  # the same picture from another outlet
        hashes.append(h)
        found.append((got[0], url, outlet))
    return found


# ---------------------------------------------------------------- the pages drawn by Chrome

COMMON_CSS = """
*{margin:0;padding:0;box-sizing:border-box}
html,body{overflow:hidden;font-family:'BB','Noto Sans Bengali',sans-serif}
"""


def _png64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode()


def title_size(n: int) -> int:
    return 60 if n <= 38 else 54 if n <= 52 else 48 if n <= 70 else 42 if n <= 95 else 38


def overlay_html(title: str, date: str, site: str, brand: str, panel_png: Path) -> str:
    e = html.escape
    bg = f"url(data:image/png;base64,{_png64(panel_png)})" if panel_png.exists() else "linear-gradient(#0f6b4a,#0a4f38)"
    css = f"""
html,body{{width:{W}px;height:{H}px;background:transparent}}
.panel{{position:absolute;left:0;top:285px;width:{W}px;height:333px;background:{bg} no-repeat center top;background-size:{W}px 504px;border-bottom:6px solid #fff}}
.badge{{position:absolute;left:36px;top:306px;width:300px;height:96px;border-radius:21px;background:#0b1913;display:flex;align-items:center;gap:15px;padding-left:21px;color:#fff;font-weight:700;font-size:33px;line-height:1.05}}
.badge svg{{width:63px;height:63px;display:block}}
.badge span{{display:block}}
.date{{position:absolute;right:45px;top:327px;color:#fff;font-weight:700;font-size:27px}}
.title{{position:absolute;left:39px;right:39px;top:414px;height:196px;display:flex;align-items:center;justify-content:center;text-align:center;
 text-wrap:balance;color:#fff;font-weight:700;line-height:1.3;font-size:{title_size(len(title))}px;text-shadow:0 4px 0 rgba(0,0,0,.22)}}
.ring{{position:absolute;left:{WIN_X - 4}px;top:{WIN_Y - 4}px;width:{WIN_W + 8}px;height:{WIN_H + 8}px;border:4px solid #fff}}
.foot{{position:absolute;left:0;right:0;top:1566px;height:69px;background:#0b1913;border-top:4px solid #d9480f;display:flex;align-items:center;justify-content:center;gap:18px;color:#fff;font-size:31px;font-weight:500}}
.foot svg{{width:39px;height:39px}}.foot b{{font-weight:700}}.foot i{{font-style:normal;color:#f4a261}}
"""
    return (f'<!doctype html><html lang="bn"><head><meta charset="utf-8"><style>{cutcard._font_css()}{COMMON_CSS}{css}</style></head><body>'
            f'<div class="panel"></div><div class="badge">{social.logo_svg()}<div><span>Beyond</span><span>Bangla</span></div></div>'
            f'<div class="date">{e(date)}</div><div class="title"><span>{e(title)}</span></div><div class="ring"></div>'
            f'<div class="foot">{social.logo_svg()}<b>{e(brand)}</b><i>•</i><span>{e(site)}</span></div></body></html>')


def endcard_html(brand: str) -> str:
    """The closing picture: the Beyond Bangla logo and name, nothing else."""
    e = html.escape
    css = f"""
html,body{{width:{W}px;height:{H}px}}
body{{background:radial-gradient(circle at 50% 42%,#12553f 0%,#0b1913 70%);color:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center}}
.lg svg{{width:330px;height:330px;border-radius:70px;box-shadow:0 21px 60px rgba(0,0,0,.45)}}
h1{{margin:60px 0 0;font-size:120px;font-weight:700;letter-spacing:.75px}}
"""
    return (f'<!doctype html><html lang="bn"><head><meta charset="utf-8"><style>{cutcard._font_css()}{COMMON_CSS}{css}</style></head><body>'
            f'<div class="lg">{social.logo_svg()}</div><h1>{e(brand)}</h1></body></html>')


def captions_html(texts: list) -> str:
    css = f"""
html,body{{width:{WIN_W}px;background:transparent}}
.b{{position:relative;width:{WIN_W}px;height:{CAP_H}px;background:linear-gradient(to top,rgba(0,0,0,.88) 0%,rgba(0,0,0,.8) 62%,rgba(0,0,0,0) 100%)}}
.b div{{position:absolute;left:46px;right:46px;bottom:24px;text-align:center;color:#fff;font-weight:700;font-size:46px;line-height:1.32;text-wrap:balance;text-shadow:0 3px 6px rgba(0,0,0,.6)}}
"""
    bands = "".join(f'<div class="b"><div>{html.escape(t)}</div></div>' for t in texts)
    return f'<!doctype html><html lang="bn"><head><meta charset="utf-8"><style>{cutcard._font_css()}{COMMON_CSS}{css}</style></head><body>{bands}</body></html>'


def shoot(page: str, out: Path, width: int, height: int, chrome: str = "") -> None:
    """Draw the page with headless Chrome, with a see-through background, into a PNG of exactly width x height."""
    chrome = chrome or social.find_chrome()
    if not chrome:
        raise RuntimeError("Chrome was not found")
    with tempfile.TemporaryDirectory() as tmp:
        src, shot = Path(tmp) / "p.html", Path(tmp) / "p.png"
        src.write_text(page, encoding="utf-8")
        run([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
             "--default-background-color=00000000", f"--window-size={width},{height}", "--virtual-time-budget=6000",
             f"--user-data-dir={Path(tmp) / 'profile'}", f"--screenshot={shot}", src.as_uri()], timeout=120)
        out.write_bytes(shot.read_bytes())
    from PIL import Image
    with Image.open(out) as im:
        if im.size != (width, height):
            raise RuntimeError(f"page was drawn at {im.size}, not {(width, height)}")


# ---------------------------------------------------------------- the video


def slide_filter(i: int, frames: int) -> str:
    z = f"1+0.1*on/{frames}" if i % 2 == 0 else f"1.1-0.1*on/{frames}"
    return (f"[{i}:v]zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={WIN_W}x{WIN_H}:fps={FPS},"
            f"fps={FPS},format=yuv420p,setsar=1[s{i}]")


def video_command(photos: list, total: float, overlay: Path, caps_list: Path, narration: Path, endcard: Path, out: Path) -> list:
    """The ffmpeg command for the whole reel. `photos` are the prepared JPEGs. The slideshow is as long as the voice (`total`)."""
    k = len(photos)
    d = (total + (k - 1) * FADE) / k
    frames = max(2, int(round(d * FPS)))
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for p in photos:
        cmd += ["-i", str(p)]
    cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total:.3f}", "-i", str(overlay),
            "-f", "concat", "-safe", "0", "-i", str(caps_list),
            "-i", str(narration),
            "-loop", "1", "-framerate", str(FPS), "-t", str(END_SECONDS), "-i", str(endcard),
            "-f", "lavfi", "-t", str(END_SECONDS), "-i", "anullsrc=r=48000:cl=stereo"]
    f = [slide_filter(i, frames) for i in range(k)]
    last = "s0"
    for i in range(1, k):
        off = i * d - i * FADE
        f.append(f"[{last}][s{i}]xfade=transition=fade:duration={FADE}:offset={off:.3f}[x{i}]")
        last = f"x{i}"
    o, cp, na, ec, sl = k, k + 1, k + 2, k + 3, k + 4
    f += [
        f"[{last}]trim=duration={total:.3f},setpts=PTS-STARTPTS,split=2[sa][sb]",
        f"[sa]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=6:2,scale={W}:{H}:flags=bicubic,eq=brightness=-0.2[bg]",
        f"[bg][sb]overlay={WIN_X}:{WIN_Y}:shortest=1[v1]",
        f"[v1][{o}:v]overlay=0:0[v2]",
        f"[{cp}:v]fps={FPS},trim=duration={total:.3f},setpts=PTS-STARTPTS,format=rgba[capv]",
        f"[v2][capv]overlay={WIN_X}:{CAP_Y}[v3]",
        # an overlay lasts as long as its longest input: the picture part is cut to the voice, whatever the inputs do
        f"[v3]trim=duration={total:.3f},setpts=PTS-STARTPTS,format=yuv420p,setsar=1[main]",
        f"[{ec}:v]fps={FPS},format=yuv420p,setsar=1,fade=t=in:st=0:d=0.6[end]",
        f"[{na}:a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total:.3f}[ma]",
        f"[{sl}:a]aformat=channel_layouts=stereo[sa2]",
        "[main][ma][end][sa2]concat=n=2:v=1:a=1[v][a]",
    ]
    cmd += ["-filter_complex", ";".join(f), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-maxrate", "3500k", "-bufsize", "7000k", "-pix_fmt", "yuv420p", "-profile:v", "high", "-g", "90", "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-t", f"{total + END_SECONDS:.3f}", str(out)]
    return cmd


def make_reel(c: dict, script: list, photos: list, cfg: dict, env: dict, names: dict, out_dir: Path, now: datetime,
              providers: dict = None, chrome: str = "") -> dict:
    """Make one reel in out_dir as <id>.mp4. Returns {'file', 'seconds', 'voice', 'used', 'speed'}: `used` is how many
    entries of `script` fit in the time (the caption of the post must list only those)."""
    brand = cfg.get("site_name", "Beyond Bangla")
    site = cfg["site_url"].replace("https://", "").rstrip("/")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        # the voice, one file per sentence, all from one provider
        wavs, voice = [], ""
        for i, s in enumerate(script):
            mp3 = tmp / f"v{i}.mp3"
            name = synthesize(s["say"], mp3, cfg, env, providers, order=[voice] if voice else None)
            voice = voice or name
            wv = tmp / f"v{i}.wav"
            to_wav(mp3, wv)
            wavs.append(wv)
        # a reel is at most `reel_max_seconds` long (the end card included): speak a little faster, then drop the last sentences
        budget = float(cfg.get("reel_max_seconds", 35)) - END_SECONDS - 0.3
        keep, speed = fit_length([wav_seconds(w) for w in wavs], budget, float(cfg.get("reel_max_speedup", 1.12)))
        wavs, script = wavs[:keep], script[:keep]
        if speed > 1.001:
            fast = []
            for i, w in enumerate(wavs):
                f = tmp / f"f{i}.wav"
                speed_up(w, f, speed)
                fast.append(f)
            wavs = fast
        narr = tmp / "narration.wav"
        tl = make_narration(wavs, narr)
        cues = caption_cues(script, tl["starts"], tl["ends"], tl["total"])
        # the pictures
        jpgs = []
        for i, (data, _url, _outlet) in enumerate(photos):
            p = tmp / f"p{i}.jpg"
            prep_photo(data, p)
            jpgs.append(p)
        date = cutcard.date_label(now.isoformat())
        overlay, endcard = tmp / "overlay.png", tmp / "endcard.png"
        shoot(overlay_html(c["title"], date, site, brand, ROOT / "social" / "reel" / "panel_bg.png"), overlay, W, H, chrome)
        shoot(endcard_html(brand), endcard, W, H, chrome)
        # the captions: one tall page, cut into bands
        band_png = tmp / "bands.png"
        shoot(captions_html([t for _, _, t in cues]), band_png, WIN_W, CAP_H * len(cues), chrome)
        from PIL import Image
        bands = []
        with Image.open(band_png) as im:
            for j in range(len(cues)):
                b = tmp / f"b{j}.png"
                im.crop((0, j * CAP_H, WIN_W, (j + 1) * CAP_H)).save(b)
                bands.append(b)
        lines = ["ffconcat version 1.0"]
        for (a, z, _t), b in zip(cues, bands):
            lines += [f"file '{b.as_posix()}'", f"duration {max(0.04, z - a):.3f}"]
        lines.append(f"file '{bands[-1].as_posix()}'")
        caps = tmp / "caps.txt"
        caps.write_text("\n".join(lines), encoding="utf-8")
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{c['id']}.mp4"
        run(video_command(jpgs, tl["total"], overlay, caps, narr, endcard, out), timeout=1500)
    return {"file": out.name, "seconds": round(probe_seconds(out), 1), "voice": voice, "used": keep, "speed": speed,
            "voice_seconds": round(tl["total"], 1)}


# ---------------------------------------------------------------- the draft run


def pick_and_make(clusters: list, cfg: dict, env: dict, now: datetime, lexicon, names: dict, out_dir: Path, get_image=None,
                  providers: dict = None, meta: dict = None, chrome: str = "", fetch=None, direct_ids=frozenset()) -> dict:
    """Go down the biggest stories and make up to `reel_draft_max` reels. Returns the report."""
    get_image = get_image or social.fetch_image
    fixes = load_fixes()
    skip = [w.lower() for w in cfg.get("reel_skip_words", DEFAULT_REEL_SKIP)]
    min_out = int(cfg.get("reel_min_outlets", 3))
    min_photos = int(cfg.get("reel_min_photos", 2))
    min_summary = int(cfg.get("reel_min_summary", 2))   # whole summary sentences a story needs besides its headline
    meta = {} if meta is None else meta
    want = int(cfg.get("reel_draft_max", 2))
    report = {"made": [], "skipped": [], "problems": []}
    oldest = (now - timedelta(hours=float(cfg.get("reel_max_age_hours", 30)))).isoformat()
    cands = sorted((c for c in clusters if c.get("lang") == "bn" and c["n_outlets"] >= min_out and c.get("latest", "") >= oldest),
                   key=lambda c: (-c["n_outlets"], c.get("latest", "")))
    for c in cands:
        if len(report["made"]) >= want:
            break
        short = {"id": c["id"], "title": c["title"], "outlets": c["n_outlets"]}
        if any(w in c["title"].lower() for w in skip):
            report["skipped"].append({**short, "why": "skip-word in the headline"})
            continue
        sents, why = summary_sentences(c, cfg, meta, now, cfg.get("user_agent", ""), fetch, direct_ids)
        if len(sents) < min_summary:
            report["skipped"].append({**short, "why": why or f"no publisher summary to read ({len(sents)} whole sentence(s) found, {min_summary} needed)"})
            continue
        script = build_script(c, cfg, fixes, now, meta)
        try:
            photos = pick_photos(c, cfg, get_image, now, meta)
        except Exception as exc:
            report["skipped"].append({**short, "why": f"photos failed: {exc}"})
            continue
        if len(photos) < min_photos:
            report["skipped"].append({**short, "why": f"only {len(photos)} usable photo(s)"})
            continue
        try:
            res = make_reel(c, script, photos, cfg, env, names, out_dir, now, providers, chrome)
        except TTSError as exc:
            report["problems"].append(f"voice failed: {exc}")
            break  # the voice is down for every story: stop here
        except Exception as exc:
            tail = getattr(exc, "stderr", b"") or b""
            report["skipped"].append({**short, "why": f"video failed: {type(exc).__name__}: {str(exc)[:160]} {tail.decode(errors='replace')[-300:]}"})
            continue
        script = script[:res.pop("used", len(script))]   # only what the reel reads goes into the post text
        limit = float(cfg.get("reel_max_seconds", 35))
        if res.get("seconds", 0) > limit + 0.5:
            report["problems"].append(f"{c['id']}: the reel is {res['seconds']} s, over the {limit:g} s limit (voice track {res.get('voice_seconds')} s)")
        cap = reel_caption(c, script, lexicon, cfg)
        (out_dir / f"{c['id']}.txt").write_text(cap, encoding="utf-8")
        report["made"].append({**short, **res, "photos": [{"url": u, "outlet": names.get(o, o)} for _, u, o in photos],
                               "narration": [s["say"] for s in script], "caption": cap})
    return report


def write_report(out: Path, rep: dict) -> None:
    (out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# Draft reels (nothing here was posted)", "", f"made: {len(rep['made'])}  ·  skipped: {len(rep['skipped'])}", ""]
    for p in rep["problems"]:
        lines.append(f"PROBLEM: {p}")
    if rep.get("pages"):
        lines += [f"story pages read this run: {rep['pages']['read']} · with a summary line: {rep['pages']['with_summary']}", ""]
    for m in rep["made"]:
        lines += ["", f"## {m['title']}", f"- file: {m['file']} · {m['seconds']} s (voice track {m.get('voice_seconds', '?')} s) · voice: {m['voice']}" + (f" ×{m['speed']}" if m.get("speed", 1) > 1 else "") + f" · outlets: {m['outlets']}",
                  "- the voice reads:"] + [f"  - {s}" for s in m["narration"]]
        lines += ["- photos:"] + [f"  - {p['outlet']}: {p['url']}" for p in m["photos"]] + ["- caption:", "", "```", m["caption"], "```"]
    lines += ["", "# Skipped"] + [f"- {s['title'][:60]} → {s['why']}" for s in rep["skipped"]]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")


def draft(args) -> int:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for old in list(out.glob("*.mp4")) + list(out.glob("*.txt")):
        old.unlink()
    now = datetime.now(timezone.utc)
    problems = [f"missing tool: {t}" for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if not social.find_chrome():
        problems.append("missing tool: Chrome")
    try:
        import PIL  # noqa: F401
    except ImportError:
        problems.append("missing library: pillow")
    if problems:
        write_report(out, {"made": [], "skipped": [], "problems": problems})
        return 0
    clusters = [c for c in cutcard.load_clusters(Path(args.data), days=2) if c.get("lang") == "bn"]
    lexicon = topics.Lexicon.load(ROOT / "lexicon.json")
    lexicon.tag(clusters)
    meta = {}
    try:
        meta = json.loads((Path(args.data) / "state.json").read_text(encoding="utf-8")).get("meta", {})
    except (OSError, ValueError):
        pass
    try:
        feeds = json.loads((ROOT / "feeds.json").read_text(encoding="utf-8"))["feeds"]
    except (OSError, ValueError, KeyError):
        feeds = []
    direct_ids = {f["id"] for f in feeds if f.get("enabled", True) and not f.get("gnews")}   # outlets whose pages the site reads
    before = set(meta)
    rep = pick_and_make(clusters, cfg, os.environ, now, lexicon, cutcard.outlet_names(), out, meta=meta,
                        fetch=lead.fetch_meta if direct_ids else None, direct_ids=direct_ids)
    read = [u for u in meta if u not in before]
    rep["pages"] = {"read": len(read), "with_summary": sum(1 for u in read if (meta[u] or {}).get("desc"))}
    write_report(out, rep)
    print(f"reels made: {len(rep['made'])}; skipped: {len(rep['skipped'])}; problems: {rep['problems']}")
    return 0


# ---------------------------------------------------------------- posting the reels

STATE_FILE = "reels.json"
KEEP_DAYS = 30


def read_posted(state_dir: Path) -> dict:
    """What was posted before: {'posted': [{id, t, title, urls, fb, ig, ...}], 'failed': {story id: tries}, 'ig_id': ''}."""
    try:
        obj = json.loads((Path(state_dir) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        obj = {}
    obj.setdefault("posted", [])
    obj.setdefault("failed", {})
    return obj


def write_posted(state_dir: Path, state: dict, now: datetime) -> None:
    cutoff = now - timedelta(days=KEEP_DAYS)
    state["posted"] = [p for p in state["posted"] if datetime.fromisoformat(p["t"]) >= cutoff]
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    (Path(state_dir) / STATE_FILE).write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def local_tz(cfg: dict):
    return timezone(timedelta(hours=cfg.get("utc_offset_hours", 6)))


def slots_due(now: datetime, cfg: dict) -> int:
    """How many of today's reel slots (`reel_slots`, local time) have come, counting one that is less than
    `reel_slot_lead_minutes` away: a run a little before the hour makes the reel for that hour."""
    local = now.astimezone(local_tz(cfg))
    lead_by = timedelta(minutes=float(cfg.get("reel_slot_lead_minutes", 20)))
    due = 0
    for slot in cfg.get("reel_slots", ["14:00", "19:00", "23:00"]):
        h, m = (int(x) for x in slot.split(":"))
        if local.replace(hour=h, minute=m, second=0, microsecond=0) <= local + lead_by:
            due += 1
    return due


def posted_today(state: dict, now: datetime, cfg: dict) -> int:
    tz = local_tz(cfg)
    today = now.astimezone(tz).date()
    return sum(1 for p in state["posted"] if datetime.fromisoformat(p["t"]).astimezone(tz).date() == today)


def reels_wanted(state: dict, now: datetime, cfg: dict, count=None) -> int:
    """The number of reels to make now: `count` when the owner asked for a number, else the slots that have come and have
    no reel yet today (so a missed slot is made up for at the next run, and a slot is never filled twice)."""
    if count is not None:
        return max(0, int(count))
    return max(0, slots_due(now, cfg) - posted_today(state, now, cfg))


def fresh_stories(clusters: list, state: dict) -> list:
    """The stories that were not posted as a reel yet (by id, or by sharing an article with one that was) and did not fail twice."""
    done_ids = {p["id"] for p in state["posted"]}
    done_urls = {u for p in state["posted"] for u in p.get("urls", [])}
    return [c for c in clusters if c["id"] not in done_ids and int(state["failed"].get(c["id"], 0)) < 2
            and not done_urls & {a["url"] for a in c["articles"]}]


def link_targets(rec: dict) -> list:
    """Where the link comment of a posted reel can go: the video, then the post that holds it."""
    return [t for t in (rec.get("fb"), rec.get("fb_post")) if t]


def put_link(rec: dict, token: str, version: str, commenter, checker) -> str:
    """Make sure the link comment is on the reel. Returns 'done' (it is there), 'failed' (could not put it there)
    or 'unknown' (could not even look: nothing is posted then, so a comment is never doubled). `rec['link_pending']` is
    True from the first try to the day it is there."""
    asked = looked = 0
    for target in link_targets(rec):
        asked += 1
        try:
            if checker(target, token, rec["link"], version):
                return "done"
            looked += 1
        except social.FBError:
            continue
    if asked and not looked:
        return "unknown"   # cannot see the comments: nothing is posted, so a comment is never doubled
    for target in link_targets(rec):
        try:
            commenter(target, token, rec["link"], version)
            return "done"
        except social.FBError:
            continue
    return "failed"


HOST_DIR = "hosted"


def raw_url(repo: str, name: str) -> str:
    """The public address of a file kept in the HOST_DIR folder of the reels-posted branch."""
    return f"https://raw.githubusercontent.com/{repo}/reels-posted/{HOST_DIR}/{name}"


def reachable(url: str, opener=urllib.request.urlopen) -> bool:
    """True when the first two bytes of the address can be read (what Instagram does before it takes the video)."""
    req = urllib.request.Request(url, headers={"Range": "bytes=0-1", "User-Agent": "Mozilla/5.0 (BeyondBangla reel bot)"})
    try:
        with opener(req, timeout=30) as resp:
            return resp.status in (200, 206)
    except Exception:   # noqa: BLE001 - any failure means "not yet"
        return False


def make_hoster(state_dir: Path, repo: str, saver=None, probe=None, sleep=time.sleep, tries: int = 14, pause: float = 5.0):
    """A function host(name, data) that puts a video where Instagram can fetch it and returns its public address.
    Instagram cannot take a video from Facebook's own servers, but it takes one from a public site: the file is put on the
    reels-posted branch of this repository (public) and read from raw.githubusercontent.com. post_reels removes it afterwards."""
    repo_root = Path(__file__).resolve().parent.parent
    probe = probe or reachable

    def save() -> None:
        subprocess.run(["bash", "scripts/save_drafts.sh", f"https://github.com/{repo}.git", str(Path(state_dir).resolve()), "reels-posted"],
                       cwd=repo_root, check=True, timeout=300, capture_output=True)

    saver = saver or save

    def host(name: str, data: bytes) -> str:
        folder = Path(state_dir) / HOST_DIR
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
        try:
            saver()
        except (subprocess.SubprocessError, OSError) as exc:
            raise social.FBError(0, f"could not put the video on the site: {type(exc).__name__}") from None
        url = raw_url(repo, name)
        for _ in range(tries):
            if probe(url):
                return url
            sleep(pause)
        raise social.FBError(0, "the video was put on the site but cannot be read from it yet")

    return host


def ig_text(rec: dict, cfg: dict) -> str:
    """The Instagram text of a posted reel (the Facebook text is kept in the record; older records have only the title)."""
    base = rec.get("caption") or f"{rec['title']}\n\nবিস্তারিত কমেন্টে।\n\n#BeyondBangla"
    return social.ig_caption(base, cfg)


def post_reels(clusters: list, cfg: dict, env: dict, now: datetime, lexicon, names: dict, work_dir: Path, state_dir: Path,
               count=None, meta: dict = None, fetch=None, direct_ids=frozenset(), get_image=None, providers: dict = None,
               chrome: str = "", reel_poster=None, ig_poster=None, commenter=None, checker=None, hoster=None,
               downloader=None) -> dict:
    """Make the reels that are due and post each to the Facebook Page and to Instagram. Returns a report dict.
    The record of a reel is saved as soon as Facebook has it, so a failure later in the run cannot make it post twice.
    A reel that Instagram did not take, and a link comment that did not go through, are tried again at the next runs.
    `hoster` (see make_hoster) puts a video on a public site, because Instagram cannot fetch one from Facebook's servers."""
    reel_poster = reel_poster or social.post_reel
    downloader = downloader or social.download_video
    commenter = commenter or social.post_comment
    checker = checker or social.has_comment
    if ig_poster is None and cfg.get("instagram", True):
        ig_poster = social.post_instagram_reel
    version = cfg.get("fb_graph_version", "v25.0")
    page_id, token = env.get("FB_PAGE_ID", "").strip(), env.get("FB_PAGE_TOKEN", "").strip()
    state = read_posted(state_dir)
    out = {"wanted": 0, "made": 0, "posted": [], "problems": [], "note": "", "skipped": [], "mode": "live" if page_id and token else "dry run"}

    def hosts_for(video, fb_id: str, rec_id: str):
        """Where Instagram may fetch the video: the file as made (when we have it), then the copy Facebook holds."""
        if not hoster:
            return None

        def facebook_copy() -> str:
            src = social.video_source(fb_id, token, version)
            if not src:
                raise social.FBError(0, "Facebook gave no address for the video")
            return hoster(f"{rec_id}-fb.mp4", downloader(src))

        found = [("hosted copy from Facebook", facebook_copy)]
        if video:
            found.insert(0, ("hosted file", lambda: hoster(f"{rec_id}.mp4", video)))
        return found

    def send_ig(video, text: str, fb_id: str, rec_id: str) -> dict:
        hosts = hosts_for(video, fb_id, rec_id)
        if hosts is None:
            return ig_poster(page_id, token, video, text, version, state.get("ig_id", ""), fb_id)
        try:
            return ig_poster(page_id, token, video, text, version, state.get("ig_id", ""), fb_id, hosts=hosts)
        finally:
            shutil.rmtree(Path(state_dir) / HOST_DIR, ignore_errors=True)   # the copies on the site are not kept: the next save drops them

    if not cfg.get("reel_post", True):
        out["note"] = "reel posting is switched off (reel_post is false in config.json)"
        return out
    if out["mode"] == "live":
        for p in state["posted"]:
            age = now - datetime.fromisoformat(p["t"])
            if p.get("link_pending") and age < timedelta(hours=24):   # a link comment that is not there yet
                got = put_link(p, token, version, commenter, checker)
                if got == "done":
                    p["link_pending"] = False
                elif got == "failed":
                    out["problems"].append(f"the link comment on {p['id']} could not be put on the reel")
                write_posted(state_dir, state, now)
            if ig_poster and p.get("fb") and not p.get("ig") and p.get("ig_error") and age < timedelta(hours=12) and int(p.get("ig_tries", 1)) < 4:
                p["ig_tries"] = int(p.get("ig_tries", 1)) + 1   # Instagram did not take it before: the video's address on Facebook is used
                try:
                    r = send_ig(None, ig_text(p, cfg), p["fb"], p["id"])
                    p["ig"], state["ig_id"] = r["media"], r["ig_id"]
                    p.pop("ig_error", None)
                    out["note"] = (out["note"] + " " if out["note"] else "") + f"Instagram took the reel {p['id']} on a retry."
                except social.FBError as exc:
                    p["ig_error"] = f"{exc}{social._ig_hint(exc)}"
                    out["problems"].append(f"Instagram refused the reel {p['id']} again (try {p['ig_tries']}): {p['ig_error']}")
                write_posted(state_dir, state, now)
    n = out["wanted"] = reels_wanted(state, now, cfg, count)
    if n <= 0:
        out["note"] = (out["note"] + " " if out["note"] else "") + f"no new reel is due (slots come {cfg.get('reel_slots', ['14:00', '19:00', '23:00'])}; {posted_today(state, now, cfg)} posted today)"
        return out
    if out["mode"] == "dry run":
        out["note"] = "FB_PAGE_ID or FB_PAGE_TOKEN is not set, so nothing was made or posted"
        return out
    by_id = {c["id"]: c for c in clusters}
    rep = pick_and_make(fresh_stories(clusters, state), dict(cfg, reel_draft_max=n), env, now, lexicon, names, work_dir, get_image,
                        providers, meta, chrome, fetch, direct_ids)
    out["skipped"], out["problems"] = rep["skipped"], out["problems"] + list(rep["problems"])
    out["made"] = len(rep["made"])
    for m in rep["made"]:
        c = by_id[m["id"]]
        video = (Path(work_dir) / m["file"]).read_bytes()
        try:
            res = reel_poster(page_id, token, video, m["caption"], version)
        except social.FBError as exc:
            state["failed"][m["id"]] = int(state["failed"].get(m["id"], 0)) + 1
            out["problems"].append(f"Facebook refused the reel {m['id']}: {exc}{social._hint(exc)}")
            write_posted(state_dir, state, now)
            if exc.code in (10, 190, 200, 283):
                break   # the token is the trouble: the next reel would meet it too
            continue
        story_url = f"{cfg['site_url'].rstrip('/')}/story/{c['id']}.html"
        rec = {"id": m["id"], "t": now.isoformat(), "title": m["title"], "urls": [a["url"] for a in c["articles"]],
               "seconds": m["seconds"], "fb": res["id"], "fb_post": res.get("post_id", ""), "fb_done": bool(res.get("done")),
               "caption": m["caption"], "link": social.comment_text(c, story_url), "link_pending": True}
        state["posted"].append(rec)
        write_posted(state_dir, state, now)
        out["posted"].append({"id": m["id"], "title": m["title"], "fb": res["id"], "seconds": m["seconds"]})
        got = put_link(rec, token, version, commenter, lambda *a: False)   # new post: nothing to look for
        if got == "done":
            rec["link_pending"] = False
        else:
            out["problems"].append(f"the link comment on {m['id']} did not go through; it is tried again at the next run")
        write_posted(state_dir, state, now)
        if ig_poster:
            rec["ig_tries"] = 1
            try:
                r = send_ig(video, social.ig_caption(m["caption"], cfg), res["id"], m["id"])
                rec["ig"], state["ig_id"] = r["media"], r["ig_id"]
            except social.FBError as exc:
                rec["ig_error"] = f"{exc}{social._ig_hint(exc)}"
                out["problems"].append(f"Instagram refused the reel {m['id']}: {rec['ig_error']}")
            write_posted(state_dir, state, now)
    return out


def write_post_report(path: Path, out: dict) -> str:
    lines = [f"# Reels: {out['mode']}", "", f"wanted: {out['wanted']} · made: {out['made']} · posted: {len(out['posted'])}"]
    if out["note"]:
        lines += ["", out["note"]]
    for p in out["problems"]:
        lines.append(f"PROBLEM: {p}")
    for p in out["posted"]:
        lines.append(f"- posted {p['id']}: {p['title']} ({p['seconds']} s, Facebook id {p['fb']})")
    lines += ["", "# Skipped"] + [f"- {s['title'][:60]} -> {s['why']}" for s in out["skipped"]]
    text = "\n".join(lines)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")
    return text


def post(args) -> int:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    state_dir, work = Path(args.state), Path(args.out)
    work.mkdir(parents=True, exist_ok=True)
    problems = [f"missing tool: {t}" for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if not social.find_chrome():
        problems.append("missing tool: Chrome")
    try:
        import PIL  # noqa: F401
    except ImportError:
        problems.append("missing library: pillow")
    out = {"wanted": 0, "made": 0, "posted": [], "problems": problems, "note": "", "skipped": [], "mode": "not run"}
    if not problems:
        clusters = [c for c in cutcard.load_clusters(Path(args.data), days=2) if c.get("lang") == "bn"]
        lexicon = topics.Lexicon.load(ROOT / "lexicon.json")
        lexicon.tag(clusters)
        meta = {}
        try:
            meta = json.loads((Path(args.data) / "state.json").read_text(encoding="utf-8")).get("meta", {})
        except (OSError, ValueError):
            pass
        try:
            feeds = json.loads((ROOT / "feeds.json").read_text(encoding="utf-8"))["feeds"]
        except (OSError, ValueError, KeyError):
            feeds = []
        direct_ids = {f["id"] for f in feeds if f.get("enabled", True) and not f.get("gnews")}
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        hoster = make_hoster(state_dir, repo) if repo and os.environ.get("GH_TOKEN") else None   # without it Instagram gets Facebook's address
        out = post_reels(clusters, cfg, os.environ, now, lexicon, cutcard.outlet_names(), work, state_dir, count=args.count, meta=meta,
                         fetch=lead.fetch_meta if direct_ids else None, direct_ids=direct_ids, hoster=hoster)
    text = write_post_report(state_dir / "last_run.md", out)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write("\n" + text + "\n")
    for p in out["problems"]:
        print(f"::warning::{p}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Draft news reels (the draft command never posts) and post the reels that are due.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft")
    d.add_argument("--data", default=str(ROOT / "data"))
    d.add_argument("--out", default=str(ROOT / "reel_out"))
    d.set_defaults(fn=draft)
    pp = sub.add_parser("post", help="make the reels that are due and post them to the Facebook Page and Instagram")
    pp.add_argument("--data", default=str(ROOT / "data"))
    pp.add_argument("--state", default=str(ROOT / "reel_state"))
    pp.add_argument("--out", default=str(ROOT / "reel_out"))
    pp.add_argument("--count", type=int, default=None, help="how many reels to post now (default: those that are due)")
    pp.set_defaults(fn=post)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
