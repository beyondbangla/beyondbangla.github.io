"""Draft "cut-out" cards: the person in front, a darkened scene behind, the headline on top.

   python -m aggregator.cutcard draft --data data --out draft_out

This makes DRAFTS only. Nothing here posts to Facebook. A draft is made only when `people.confirm` says the
person in the headline is also named by the photos of at least two outlets (see people.py).
Needs, on top of the standard library: pillow, numpy, opencv-python-headless, rembg + onnxruntime, and Chrome
(Chrome is already on the GitHub runner). If any of that is missing, the report says so and nothing breaks.

Rules kept on purpose:
  - no red bar over eyes, no handcuffs: the program cannot know who is accused and who is the victim;
  - the card says whose photo it is ("ছবি: …") and that it is a graphic ("গ্রাফিক: বিয়ন্ড বাংলা");
  - a photo that shows more than one person, or a person too small to cut cleanly, is skipped.
"""
import argparse
import base64
import html
import io
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import people, social
from .text import ASCII_TO_BN

ROOT = Path(__file__).resolve().parent.parent
BN_MONTHS = ["জানুয়ারি", "ফেব্রুয়ারি", "মার্চ", "এপ্রিল", "মে", "জুন", "জুলাই", "আগস্ট", "সেপ্টেম্বর", "অক্টোবর", "নভেম্বর", "ডিসেম্বর"]
ACCENT_WORDS = ["গ্রেপ্তার", "আটক", "নিহত", "মৃত্যু", "আর নেই", "ফিরে", "ফিরবেন", "ঘোষণা", "আগুন", "অগ্নিসংযোগ", "হামলা", "বিক্ষোভ", "সংঘর্ষ"]
MIN_PERSON_PX = 300      # the person must be at least this tall in the original photo
MIN_SCENE_W = 700
_session = {}


# ---------------------------------------------------------------- data


def load_clusters(data_dir: Path, days: int = 2) -> list:
    """Stories of the last `days` saved days, newest first, each story once."""
    files = sorted((Path(data_dir) / "archive").glob("*.json"), reverse=True)[:days]
    seen, out = set(), []
    for f in files:
        try:
            for c in json.loads(f.read_text(encoding="utf-8")).get("clusters", []):
                if c["id"] not in seen:
                    seen.add(c["id"])
                    out.append(c)
        except (OSError, ValueError):
            continue
    out.sort(key=lambda c: c.get("latest", ""), reverse=True)
    return out


def outlet_names() -> dict:
    try:
        feeds = json.loads((ROOT / "feeds.json").read_text(encoding="utf-8"))["feeds"]
        return {f["id"]: f["name"] for f in feeds}
    except (OSError, ValueError, KeyError):
        return {}


def date_label(iso: str) -> str:
    tz = timezone(timedelta(hours=6))
    d = datetime.fromisoformat(iso).astimezone(tz) if iso else datetime.now(tz)
    return f"{str(d.day).translate(ASCII_TO_BN)} {BN_MONTHS[d.month - 1]} {str(d.year).translate(ASCII_TO_BN)}"


# ---------------------------------------------------------------- captions (read only when the file names are not enough)


def fetch_page(url: str, ua: str, timeout: int = 12) -> bytes:
    from . import lead
    if not lead.allowed_by_robots(url, ua):
        return b""
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "text/html,*/*;q=0.5"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(600_000)


def _meta(htm: str, names: tuple) -> str:
    for n in names:
        for pat in (rf'<meta[^>]+(?:property|name)=["\']{n}["\'][^>]*content=["\']([^"\']+)',
                    rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']{n}["\']'):
            m = re.search(pat, htm, re.I)
            if m:
                return html.unescape(m.group(1)).strip()
    return ""


def read_captions(cluster: dict, ua: str, budget: dict, fetch=fetch_page) -> dict:
    """{photo url: caption text} from the story pages: the picture's alt text and its first <figcaption>."""
    caps = {}
    for a in cluster.get("articles", []):
        if budget["left"] <= 0:
            break
        if not a.get("img") or "news.google.com" in a["url"]:
            continue
        budget["left"] -= 1
        try:
            raw = fetch(a["url"], ua).decode("utf-8", "ignore")
        except Exception:
            continue
        text = _meta(raw, ("og:image:alt", "twitter:image:alt"))
        fig = re.search(r"<figcaption[^>]*>(.*?)</figcaption>", raw, re.I | re.S)
        if fig:
            text += " " + re.sub(r"<[^>]+>", " ", html.unescape(fig.group(1)))
        if text.strip():
            caps[a["img"]] = re.sub(r"\s+", " ", text).strip()
    return caps


# ---------------------------------------------------------------- pictures


def _rembg():
    if "s" not in _session:
        from rembg import new_session
        _session["s"] = new_session("u2net_human_seg")
    return _session["s"]


def count_heads(mask, min_rise: float = 0.25, min_prominence: float = 0.05) -> int:
    """How many separate 'heads' the top outline of a person-shaped mask has. One person has one big peak;
    a second person standing close behind adds a second peak with a valley between. `mask` is a 2-D 0/1 array."""
    import numpy as np
    cols = np.where(mask.any(axis=0))[0]
    if len(cols) < 3:
        return 0
    x0, x1 = cols[0], cols[-1] + 1
    sub = mask[:, x0:x1]
    ys = np.where(sub.any(axis=0), sub.argmax(axis=0), sub.shape[0])
    ybottom = np.where(sub.any(axis=1))[0][-1]
    top = np.where(sub.any(axis=0), ys, ybottom)
    height = float(ybottom - top.min() + 1)
    h = (ybottom - top).astype(float)
    k = max(3, len(h) // 60)
    h = np.convolve(h, np.ones(k) / k, mode="same")
    peaks = [i for i in range(1, len(h) - 1) if h[i] >= h[i - 1] and h[i] > h[i + 1] and h[i] >= min_rise * height]
    count = 0
    for i in peaks:
        left = next((j for j in range(i - 1, -1, -1) if h[j] > h[i]), None)
        right = next((j for j in range(i + 1, len(h)) if h[j] > h[i]), None)
        lmin = h[left:i].min() if left is not None else h[:i + 1].min()
        rmin = h[i:right].min() if right is not None else h[i:].min()
        prom = h[i] - max(lmin, rmin)
        if prom >= min_prominence * height:
            count += 1
    return count


def cut_person(data: bytes, target_h: int = 900):
    """(PNG bytes with a white outline, '') or (None, why not). One clear person only."""
    import cv2
    import numpy as np
    from PIL import Image, ImageFilter, ImageOps
    from rembg import remove
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    if max(im.size) > 1400:
        im.thumbnail((1400, 1400), Image.LANCZOS)
    arr = np.array(remove(im, session=_rembg(), alpha_matting=True, alpha_matting_foreground_threshold=240,
                          alpha_matting_background_threshold=10, alpha_matting_erode_size=8))
    alpha = arr[..., 3]
    n, lab, st, _ = cv2.connectedComponentsWithStats((alpha > 200).astype(np.uint8), connectivity=8)
    if n < 2:
        return None, "no person found in the photo"
    areas = st[1:, cv2.CC_STAT_AREA]
    order = np.argsort(-areas)
    if len(order) > 1 and areas[order[1]] > 0.20 * areas[order[0]]:
        return None, "more than one person in the photo"
    main = 1 + int(order[0])
    x, y, w, h = (int(st[main, k]) for k in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH, cv2.CC_STAT_HEIGHT))
    if h < MIN_PERSON_PX:
        return None, f"person only {h}px tall in the photo (need {MIN_PERSON_PX})"
    if areas[order[0]] / (im.width * im.height) < 0.06:
        return None, "person too small in the photo"
    if count_heads((lab == main).astype(np.uint8)) > 1:
        return None, "more than one head in the cut-out"
    keep = cv2.dilate((lab == main).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
    arr[..., 3] = (alpha * keep).astype(np.uint8)
    pad = 6
    box = (max(0, x - pad), max(0, y - pad), min(im.width, x + w + pad), min(im.height, y + h + pad))
    cut = Image.fromarray(arr).crop(box)
    scale = min(3.2, target_h / cut.height)
    cut = cut.resize((round(cut.width * scale), round(cut.height * scale)), Image.LANCZOS)
    A = np.array(cut)
    al = cv2.GaussianBlur(A[..., 3].astype(np.float32) / 255, (0, 0), 2.2)
    al = np.clip((al - 0.30) / 0.40, 0, 1)
    A[..., 3] = (al * 255).astype(np.uint8)
    A[..., :3] = np.array(Image.fromarray(A[..., :3]).filter(ImageFilter.UnsharpMask(radius=3, percent=70, threshold=2)))
    ring = cv2.GaussianBlur(cv2.dilate((al > 0.5).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (27, 27))).astype(np.float32), (0, 0), 1.6)
    hh, ww = al.shape
    p = 30
    base = np.zeros((hh + 2 * p, ww + 2 * p, 4), np.uint8)
    base[..., :3] = 255
    base[p:p + hh, p:p + ww, 3] = (ring * 255).astype(np.uint8)
    top = np.zeros_like(base)
    top[p:p + hh, p:p + ww] = A
    comp = Image.fromarray(base)
    comp.alpha_composite(Image.fromarray(top))
    buf = io.BytesIO()
    comp.save(buf, "PNG")
    return buf.getvalue(), ""


def prep_scene(data: bytes):
    """A JPEG of the scene, at most 1600 px wide, or None when it is too small to be a background."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    if im.width < MIN_SCENE_W:
        return None
    if im.width > 1600:
        im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=86)
    return buf.getvalue()


# ---------------------------------------------------------------- the card

CUT_CSS = """
*{margin:0;padding:0;box-sizing:border-box}
html,body{width:1080px;height:1350px;background:#000;overflow:hidden;font-family:'BB','Noto Sans Bengali',sans-serif}
.card{position:relative;width:1080px;height:1350px;background:#000;overflow:hidden}
.scene{position:absolute;left:0;top:300px;width:1080px;height:1050px;object-fit:cover;object-position:50% 40%;filter:grayscale(.4) contrast(1.15) brightness(.78) blur(1.2px)}
.dots{position:absolute;left:0;top:300px;width:1080px;height:1050px;background-image:radial-gradient(circle,rgba(0,0,0,.55) 1.1px,transparent 1.6px);background-size:4px 4px;mix-blend-mode:multiply}
.fadetop{position:absolute;left:0;top:240px;width:1080px;height:420px;background:linear-gradient(#000 8%,rgba(0,0,0,0))}
.fadebot{position:absolute;left:0;top:1000px;width:1080px;height:350px;background:linear-gradient(rgba(0,0,0,0),rgba(0,0,0,.92))}
.glow{position:absolute;left:150px;top:520px;width:780px;height:780px;background:radial-gradient(circle,rgba(255,200,120,.30),transparent 62%)}
.person{position:absolute;left:50%;transform:translateX(-50%);bottom:-8px;height:900px;max-width:1040px;object-fit:contain;
 filter:drop-shadow(0 26px 36px rgba(0,0,0,.6));-webkit-mask-image:linear-gradient(#000 78%,transparent 100%);mask-image:linear-gradient(#000 78%,transparent 100%)}
.date{position:absolute;left:46px;top:46px;color:#fff;font-size:24px;font-weight:500}
.credit{position:absolute;right:40px;top:44px;color:#fff;font-size:15px;writing-mode:vertical-rl;opacity:.92}
h1{position:absolute;left:60px;right:60px;top:84px;height:222px;text-align:center;color:#fff;font-weight:700;line-height:1.42;
 display:flex;align-items:center;justify-content:center;text-wrap:balance}
h1 span{display:block}
h1 em{font-style:normal;color:#ffc46b}
.logo{position:absolute;left:44px;bottom:40px;display:flex;align-items:center;gap:14px;color:#fff;font-weight:700;font-size:30px}
.logo svg{width:62px;height:62px;display:block}
.url{position:absolute;right:44px;bottom:50px;color:#fff;font-size:26px;font-weight:500}
.tag{position:absolute;left:50%;transform:translateX(-50%);bottom:56px;background:#d9480f;color:#fff;font-weight:700;font-size:22px;padding:6px 20px;border-radius:30px}
"""


def _font_css() -> str:
    """The same embedded fonts as the other cards, but the Bengali file also answers for the danda (।, U+0964).
    social.py stops the Bengali range at U+0980, so a danda fell back to a system font. On a computer with no
    Bengali font (the GitHub runner) that showed as an empty box."""
    faces = []
    for sub, rng in (("bengali", "U+0964-0965,U+0980-09FF,U+200C-200D,U+25CC"), ("latin", "U+0000-00FF,U+2000-206F")):
        for weight in (500, 700):
            f = social.FONT_DIR / f"noto-sans-bengali-{sub}-{weight}-normal.woff2"
            if f.exists():
                b64 = base64.b64encode(f.read_bytes()).decode()
                faces.append(f"@font-face{{font-family:'BB';font-weight:{weight};unicode-range:{rng};"
                             f"src:url(data:font/woff2;base64,{b64}) format('woff2');}}")
    return "".join(faces)


# Characters the embedded fonts can draw. Anything else would turn into a box on a computer without that font.
DRAWABLE = ((0x20, 0xFF), (0x2000, 0x206F), (0x0964, 0x0965), (0x0980, 0x09FF), (0x200C, 0x200D), (0x25CC, 0x25CC))


def undrawable(text: str) -> str:
    """The characters of `text` the card fonts cannot draw ('' when all are fine)."""
    bad = {ch for ch in text if ch not in "\n\t" and not any(a <= ord(ch) <= b for a, b in DRAWABLE)}
    return "".join(sorted(bad))


def _h1_size(title: str) -> int:
    """The biggest size at which the headline fits in three lines (about 960 px wide, 222 px tall)."""
    n = len(title)
    for size in (70, 64, 58, 52, 46, 42, 38):
        lines = -(-int(n * size * 0.45) // 940)
        if lines * size * 1.42 <= 222:
            return size
    return 36


ARREST_WORDS = ["গ্রেপ্তার", "গ্রেফতার", "আটক", "ধরা পড়", "কারাগার", "রিমান্ড", "অভিযুক্ত"]


def highlight(title: str, name: str) -> str:
    """The headline as HTML, with the person's name and one news word in gold."""
    out = html.escape(title)
    for w in [name] + [a for a in ACCENT_WORDS if a in title][:1]:
        if w:
            ew = html.escape(w)
            out = out.replace(ew, f"<em>{ew}</em>", 1) if ew in out and "<em>" + ew not in out else out
    return out


def cut_card_html(title: str, name: str, date: str, credit: str, site: str, person_png: bytes, scene_jpg: bytes,
                  brand: str = "Beyond Bangla", draft: bool = True) -> str:
    e = html.escape
    b64 = lambda b: base64.b64encode(b).decode()
    cred = f"ছবি: {credit} · গ্রাফিক: {brand}" if credit else f"গ্রাফিক: {brand}"
    tag = '<div class="tag">ড্রাফট</div>' if draft else ""
    return (
        f'<!doctype html><html lang="bn"><head><meta charset="utf-8"><style>{_font_css()}{CUT_CSS}</style></head><body><div class="card">'
        f'<img class="scene" src="data:image/jpeg;base64,{b64(scene_jpg)}"><div class="dots"></div><div class="fadetop"></div>'
        f'<div class="glow"></div><div class="fadebot"></div><img class="person" src="data:image/png;base64,{b64(person_png)}">'
        f'<div class="date">{e(date)}</div><div class="credit">{e(cred)}</div>'
        f'<h1 style="font-size:{_h1_size(title)}px"><span>{highlight(title, name)}</span></h1>{tag}'
        f'<div class="logo">{social.logo_svg()}<span>{e(brand)}</span></div><div class="url">{e(site)}</div></div></body></html>'
    )


# ---------------------------------------------------------------- the draft run


def pick_photo(urls: list, ua: str, get_image) -> tuple:
    """Download the photos that name the person; the biggest one that is sharp enough wins. (bytes, url, outlet) or None."""
    best = None
    for item in urls:
        try:
            got = get_image(item["url"], ua)
        except Exception:
            got = None
        if not got:
            continue
        info = social.image_info(got[0])
        area = (info[1] * info[2]) if info else 0
        if best is None or area > best[0]:
            best = (area, got[0], item["url"], item["outlet"])
    return (best[1], best[2], best[3]) if best else None


def pick_scene(cands: list, ua: str, get_image, prep=prep_scene):
    for c in cands[:8]:
        try:
            if c["kind"] == "file":
                data = Path(c["path"]).read_bytes()
            else:
                got = get_image(c["url"], ua, max_upscale=99)
                data = got[0] if got else None
        except Exception:
            data = None
        if not data:
            continue
        try:
            jpg = prep(data)
        except Exception:
            jpg = None
        if jpg:
            return jpg, c
    return None, None


def _libs_ok() -> bool:
    try:
        import cv2, numpy, PIL, rembg  # noqa: F401
    except ImportError:
        return False
    return True


def make_cutout(c: dict, clusters: list, lex: list, cfg: dict, names: dict, budget: dict, get_image=None,
                read_caps=None, refuse_arrest: bool = False, draft: bool = True) -> dict:
    """Try to make the cut-out card page for one story.
    {"ok": True, "page", "person", "outlets", "credit", "photo_url", ...} or {"ok": False, "why", "quiet"}.
    "quiet" is True when the headline simply names no known person (not worth a line in a report).
    "cut_tried" says whether the slow cut-out step was reached."""
    get_image = get_image or social.fetch_image
    read_caps = read_caps or read_captions
    ua = cfg["user_agent"]
    need = int(cfg.get("cutout_confirm_outlets", 2))
    res = people.confirm(c, lex, need)
    if not res["ok"] and res.get("person"):
        caps = read_caps(c, ua, budget)
        if caps:
            res = people.confirm(c, lex, need, caps)
    if not res["ok"]:
        return {"ok": False, "why": res["why"], "quiet": "no known person" in res["why"], "cut_tried": False}
    person = res["person"]
    fail = lambda why, tried=False: {"ok": False, "why": why, "person": person["id"], "quiet": False, "cut_tried": tried}
    if refuse_arrest and any(w in c["title"] for w in ARREST_WORDS):
        return fail("arrest word in the headline: the card keeps the plain design")
    bad = undrawable(c["title"])
    if bad:
        return fail(f"headline has characters the card font cannot draw: {bad!r}")
    photo = pick_photo(res["photos"], ua, get_image)
    if not photo:
        return {"ok": False, "why": "none of the confirmed photos could be downloaded sharp enough", "quiet": False, "cut_tried": False}
    cut, why = cut_person(photo[0])
    if not cut:
        return fail("cut-out refused: " + why, True)
    scene, sc = pick_scene(people.scene_candidates(c, clusters, lex, person), ua, get_image)
    if not scene:
        return fail("no scene picture found", True)
    credit = names.get(photo[2], photo[2])
    page = cut_card_html(c["title"], people.name_in_title(c["title"], person), date_label(c.get("latest", "")), credit,
                         cfg["site_url"].replace("https://", "").rstrip("/"), cut, scene, cfg.get("site_name", "Beyond Bangla"), draft=draft)
    warnings = []
    if any(w in c["title"] for w in ARREST_WORDS):
        warnings.append("arrest word in the headline: check who is arrested before using this card")
    if undrawable(credit):
        warnings.append("outlet name has characters the font cannot draw")
    return {"ok": True, "page": page, "person": person["id"], "outlets": res["outlets"], "credit": credit, "photo_url": photo[1],
            "photo_outlet": photo[2], "warnings": warnings, "cut_tried": True,
            "evidence": [f"{p['outlet']} ({p['how']}): {p['url']}" for p in res["photos"]],
            "scene": f"{sc['topic']} · {sc['from']} · {sc.get('url') or sc.get('path')}"}


def band_card_html(title: str, date: str, credit: str, site: str, photo: tuple, brand: str = "Beyond Bangla") -> str:
    """The same look as the cut-out card, for a story with no confirmed person: the story's own photo under
    the black headline band. `photo` is (bytes, kind) as `social.fetch_image` returns it."""
    e = html.escape
    data, kind = photo
    src = f"data:{social.MIME[kind]};base64,{base64.b64encode(data).decode()}"
    cred = f"ছবি: {credit}" if credit else ""
    return (
        f'<!doctype html><html lang="bn"><head><meta charset="utf-8"><style>{_font_css()}{CUT_CSS}{BAND_CSS}</style></head><body><div class="card">'
        f'<img class="scene band" src="{src}"><div class="dots band"></div><div class="fadetop"></div><div class="fadebot"></div>'
        f'<div class="date">{e(date)}</div><div class="credit">{e(cred)}</div>'
        f'<h1 style="font-size:{_h1_size(title)}px"><span>{highlight(title, "")}</span></h1>'
        f'<div class="logo">{social.logo_svg()}<span>{e(brand)}</span></div><div class="url">{e(site)}</div></div></body></html>'
    )


BAND_CSS = """
.scene.band{top:250px;height:1100px;object-position:50% 35%;filter:grayscale(.12) contrast(1.08) brightness(.9)}
.dots.band{top:250px;height:1100px;background-image:radial-gradient(circle,rgba(0,0,0,.32) 1px,transparent 1.5px)}
.scene.band~.fadetop{top:250px;height:300px}
"""


def padded_sides(data: bytes) -> bool:
    """True when the picture has solid dark bars at its left and right: a portrait picture that an outlet put on a
    wide black canvas. Under the headline band such a picture would show as a narrow strip, so it is passed over."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("L")
        im.thumbnail((240, 240))
        w, h = im.size
        if w < 40 or h < 40:
            return False
        px = im.load()
        k = max(3, int(w * 0.09))

        def bar(x0, x1):
            vals = [px[x, y] for x in range(x0, x1) for y in range(h)]
            return sum(vals) / len(vals), max(vals) - min(vals)

        (lm, lr), (rm, rr) = bar(0, k), bar(w - k, w)
        return lm < 25 and rm < 25 and lr < 40 and rr < 40
    except Exception:
        return False


class Designer:
    """What `social.make_cards` asks for the new post design: a cut-out card when a known person is confirmed,
    otherwise the story's own photo under the black headline band. Anything that goes wrong returns None,
    and the caller then falls back to the plain card, so a post never fails because of the design."""

    def __init__(self, cfg: dict, clusters: list, names: dict = None, get_image=None, can_cut: bool = None):
        self.cfg = cfg
        self.clusters = [c for c in clusters if c.get("lang") == "bn"]
        self.lex = people.load_lexicon()
        learned = people.learn(self.clusters, self.lex)
        people.apply_spellings(self.lex, learned["spellings"])
        self.names = outlet_names() if names is None else names
        self.get_image = get_image or social.fetch_image
        self.budget = {"left": int(cfg.get("social_page_fetch", 12))}
        self.cuts_left = int(cfg.get("cutout_tries_per_run", 2))
        self.can_cut = (_libs_ok() and bool(cfg.get("cutout_post", True))) if can_cut is None else can_cut
        self.site = cfg["site_url"].replace("https://", "").rstrip("/")
        self.brand = cfg.get("site_name", "Beyond Bangla")

    def drawable(self, title: str) -> bool:
        return not undrawable(title)

    def padded(self, photo: tuple) -> bool:
        return padded_sides(photo[0])

    def cutout(self, c: dict):
        if not self.can_cut or self.cuts_left <= 0:
            return None
        r = make_cutout(c, self.clusters, self.lex, self.cfg, self.names, self.budget, self.get_image, refuse_arrest=True, draft=False)
        if r.get("cut_tried"):
            self.cuts_left -= 1
        if not r["ok"]:
            if not r.get("quiet"):
                print(f"Cut-out card not used for {c['id']}: {r['why']}")
            return None
        return r

    def band(self, c: dict, photo: tuple, credit: str) -> str:
        return band_card_html(c["title"], date_label(c.get("latest", "")), credit, self.site, photo, self.brand)


def draft(args) -> int:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    ua = cfg["user_agent"]
    want = int(cfg.get("cutout_max_drafts", 6))
    min_out = int(cfg.get("social_min_outlets", 4))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.png"):
        old.unlink()
    lex = people.load_lexicon()
    clusters = [c for c in load_clusters(Path(args.data), days=2) if c.get("lang") == "bn"]
    learned = people.learn(clusters, lex)
    people.apply_spellings(lex, learned["spellings"])
    names = outlet_names()
    budget = {"left": int(cfg.get("social_page_fetch", 12))}
    report = {"made": [], "skipped": [], "learned": learned, "problems": []}
    if not _libs_ok():
        report["problems"].append("missing library: cv2, numpy, PIL or rembg")
        _write_report(out, report)
        return 0
    chrome_ok = bool(social.find_chrome())
    if not chrome_ok:
        report["problems"].append("Chrome not found")
    cands = sorted((c for c in clusters if c["n_outlets"] >= min_out), key=lambda c: (-c["n_outlets"], c.get("latest", "")))
    skip_words = cfg.get("social_skip_words", social.DEFAULT_SKIP_WORDS)
    for c in cands:
        if len(report["made"]) >= want or not chrome_ok:
            break
        short = {"id": c["id"], "title": c["title"], "outlets": c["n_outlets"]}
        if any(w in c["title"] for w in skip_words):
            report["skipped"].append({**short, "why": "skip-word in headline"})
            continue
        r = make_cutout(c, clusters, lex, cfg, names, budget)
        if not r["ok"]:
            if not r.get("quiet"):
                report["skipped"].append({**short, "why": r["why"]})
            continue
        name = f"{c['id']}.png"
        try:
            social.render_png(r["page"], out / name)
        except Exception as exc:
            report["skipped"].append({**short, "person": r["person"], "why": f"card could not be drawn: {exc}"})
            continue
        report["made"].append({**short, "warnings": r["warnings"], "card": name, "person": r["person"], "confirmed_by": r["outlets"],
                               "evidence": r["evidence"], "person_photo": f"{r['photo_outlet']} ← {r['photo_url']}", "scene": r["scene"]})
    _write_report(out, report)
    return 0


def _write_report(out: Path, rep: dict) -> None:
    (out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# Draft cut-out cards (nothing here was posted)", "",
             f"made: {len(rep['made'])}  ·  skipped (had a known person): {len(rep['skipped'])}", ""]
    for p in rep["problems"]:
        lines.append(f"PROBLEM: {p}")
    for m in rep["made"]:
        lines += ["", f"## {m['title']}"] + [f"- REVIEW: {w}" for w in m.get("warnings", [])] + [f"- card: {m['card']} · person: {m['person']} · confirmed by: {', '.join(m['confirmed_by'])}",
                  f"- person photo: {m['person_photo']}", f"- scene: {m['scene']}"] + [f"- evidence: {x}" for x in m["evidence"]]
    lines += ["", "# Skipped"]
    for s in rep["skipped"]:
        lines.append(f"- {s['title'][:60]} → {s['why']}")
    lines += ["", "# Learned", "```", json.dumps(rep["learned"], ensure_ascii=False, indent=1), "```"]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Draft cut-out cards (never posts).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft")
    d.add_argument("--data", default="data")
    d.add_argument("--out", default="draft_out")
    args = ap.parse_args(argv)
    return draft(args)


if __name__ == "__main__":
    sys.exit(main())
