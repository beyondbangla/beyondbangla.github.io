"""Who a story is about, and which outlet photos really show that person. No AI, no face recognition.

A person is "confirmed" for a story only when all three are true:
  1. the headline names them (a name in people_lexicon.json),
  2. the outlet's photo itself names them (its file name, or its caption / alt text when the page was read),
  3. at least `cutout_confirm_outlets` different outlets agree (default 2).
Otherwise the story gets no person card. A wrong face on a card is far worse than no card.

Learning: `learn` reads the saved stories and
  - adds new English spellings of a known person only when they are close to a spelling already known,
  - lists everything else as SUGGESTIONS for a human to add to people_lexicon.json.
"""
import difflib
import json
import re
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# File-name words that say nothing about the picture.
GENERIC = re.compile(
    r"techtaranga|imgall|ogimage|original|thumb|untitled|whatsapp|^web$|^image$|^photo$|^img$|^cover$|^bg$|^sm$|^new$|^file$", re.I)

# Words in a headline -> words in photo file names of that kind of scene.
SCENES = {
    "airport": (["বিমানবন্দর", "ইমিগ্রেশন", "ফ্লাইট", "বিমান"], ["immigration", "airport", "flight", "biman"]),
    "border": (["বিজিবি", "সীমান্ত", "বেনাপোল", "পুশইন"], ["bgb", "border", "benapole", "benapol"]),
    "court": (["আদালত", "ট্রাইব্যুনাল", "রায়", "জামিন", "রিমান্ড"], ["court", "tribunal", "judge"]),
    "parliament": (["সংসদ", "সচিবালয়", "মন্ত্রিসভা"], ["sangsad", "parliament", "secretariat"]),
    "police": (["পুলিশ", "গ্রেপ্তার", "আটক", "র‍্যাব", "র্যাব"], ["police", "rab", "arrest", "thana"]),
    "rally": (["মিছিল", "সমাবেশ", "বিক্ষোভ", "র‍্যালি", "র্যালি"], ["michil", "rally", "procession", "protest", "bikkhob"]),
    "bnp": (["বিএনপি"], ["bnp"]),
    "awami": (["আওয়ামী লীগ", "ছাত্রলীগ"], ["awami", "chhatra", "chatra"]),
    "fire": (["আগুন", "অগ্নিসংযোগ"], ["fire"]),
}


def load_lexicon(path=None) -> list:
    path = Path(path) if path else ROOT / "people_lexicon.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [p for p in data.get("people", []) if p.get("id") and p.get("bn") and p.get("keys")]


def slug(url: str) -> str:
    """The file name of a picture, without folders or the ending."""
    name = urllib.parse.unquote(urllib.parse.urlsplit(url or "").path.rsplit("/", 1)[-1])
    return name.rsplit(".", 1)[0] if "." in name else name


GLUE = {"com", "www", "jpg", "jpeg", "png", "webp", "and", "the", "with", "for", "from", "new", "of", "in", "on", "at", "to", "by"}


def words(text: str) -> list:
    """Lower-case English-letter words of a file name or caption (picture-site noise left out)."""
    return [w for w in re.findall(r"[a-z]+", (text or "").lower()) if w not in GLUE and not GENERIC.search(w)]


def key_matches(key: str, toks: list) -> bool:
    """'rob' must be a whole word; a longer key may sit inside a word ('tareqrahmankk'). 'a+b' needs both."""
    return all(any(t == part or (len(part) >= 5 and part in t) for t in toks) for part in key.split("+"))


def person_matches_text(person: dict, text: str) -> str:
    """'filename'/'caption' words or Bangla name found in `text`, else ''."""
    toks = words(text)
    if any(key_matches(k, toks) for k in person["keys"]):
        return "caption"
    if any(v in (text or "") for v in person["bn"]):
        return "caption"
    return ""


def people_in_title(title: str, lex: list) -> list:
    return [p for p in lex if any(v in title for v in p["bn"])]


def photo_evidence(cluster: dict, person: dict, lex: list, captions: dict = None) -> list:
    """Outlet photos of this story that name `person`: [{outlet, url, how}]. A photo whose file name also names
    another known person is left out (two people in one file name)."""
    captions = captions or {}
    found = []
    for a in cluster.get("articles", []):
        url = a.get("img")
        if not url:
            continue
        toks = words(slug(url))
        how = ""
        if any(key_matches(k, toks) for k in person["keys"]):
            how = "filename"
            others = [q for q in lex if q["id"] != person["id"] and any(key_matches(k, toks) for k in q["keys"])]
            if others:
                continue
        elif captions.get(url) and person_matches_text(person, captions[url]):
            how = "caption"
        if how:
            found.append({"outlet": a.get("outlet", ""), "url": url, "how": how})
    return found


def confirm(cluster: dict, lex: list, need: int = 2, captions: dict = None) -> dict:
    """{'ok': True, 'person', 'photos'} or {'ok': False, 'why'}."""
    named = people_in_title(cluster.get("title", ""), lex)
    if not named:
        return {"ok": False, "why": "no known person in the headline"}
    if len(named) > 1:
        return {"ok": False, "why": "more than one known person in the headline: " + ", ".join(p["id"] for p in named)}
    person = named[0]
    ev = photo_evidence(cluster, person, lex, captions)
    outlets = {e["outlet"] for e in ev}
    if len(outlets) < need:
        return {"ok": False, "why": f"only {len(outlets)} outlet photo(s) name {person['id']} (need {need})", "person": person}
    return {"ok": True, "person": person, "photos": ev, "outlets": sorted(outlets)}


def name_in_title(title: str, person: dict) -> str:
    """The longest way the headline writes this person's name (to colour it)."""
    hits = [v for v in person["bn"] if v in title]
    return max(hits, key=len) if hits else ""


# ---------------------------------------------------------------- scenes


def scene_topics(title: str) -> list:
    return [t for t, (bn, _) in SCENES.items() if any(w in title for w in bn)]


def scene_candidates(cluster: dict, all_clusters: list, lex: list, person: dict, static_dir=None) -> list:
    """Background pictures for the story, best first: [{'kind': 'file'|'url', 'path'|'url', 'topic', 'from'}].
    1. your own pictures in social/scenes/<topic>/   2. other outlets' photos of this story that do not name the person
    3. photos from other recent stories whose file names match the topic."""
    out = []
    topics = scene_topics(cluster.get("title", ""))
    static_dir = Path(static_dir) if static_dir else ROOT / "social" / "scenes"
    for t in topics:
        for f in sorted((static_dir / t).glob("*")) if (static_dir / t).is_dir() else []:
            if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                out.append({"kind": "file", "path": str(f), "topic": t, "from": "social/scenes"})
    for a in cluster.get("articles", []):
        u = a.get("img")
        if u and not any(key_matches(k, words(slug(u))) for k in person["keys"]):
            out.append({"kind": "url", "url": u, "topic": "same story", "from": a.get("outlet", "")})
    for t in topics:
        keys = SCENES[t][1]
        for c in all_clusters:
            if c.get("id") == cluster.get("id"):
                continue
            for a in c.get("articles", []):
                u = a.get("img")
                if u and any(key_matches(k, words(slug(u))) for k in keys):
                    out.append({"kind": "url", "url": u, "topic": t, "from": f"{a.get('outlet', '')} / {c.get('title', '')[:40]}"})
    seen, uniq = set(), []
    for s in out:
        k = s.get("url") or s.get("path")
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    return uniq


# ---------------------------------------------------------------- learning


def learn(clusters: list, lex: list, min_clusters: int = 3) -> dict:
    """{'spellings': {person id: [new keys]}, 'suggestions': [(bangla word, file word, clusters)]}.
    New spellings are accepted only when close to a known one. Suggestions are for a human."""
    spell = {}
    for p in lex:
        count = {}
        for c in clusters:
            if p not in people_in_title(c.get("title", ""), lex):
                continue
            seen = set()
            for a in c.get("articles", []):
                for w in words(slug(a.get("img", ""))):
                    if len(w) >= 4 and not any(key_matches(k, [w]) for k in p["keys"]):
                        seen.add(w)
            for w in seen:
                count[w] = count.get(w, 0) + 1
        for w, n in count.items():
            if n >= min_clusters and any(difflib.SequenceMatcher(None, w, k).ratio() >= 0.75 for k in p["keys"] if "+" not in k):
                spell.setdefault(p["id"], []).append(w)
    df_b, df_l, co = {}, {}, {}
    for c in clusters:
        bt = set(re.findall(r"[\u0980-\u09FF]{3,}", c.get("title", "")))
        by_word = {}
        for a in c.get("articles", []):
            for w in words(slug(a.get("img", ""))):
                if len(w) >= 3:
                    by_word.setdefault(w, set()).add(a.get("outlet", ""))
        lt = {w for w, outs in by_word.items() if len(outs) >= 2}  # a word two outlets both put in a file name
        for b in bt:
            df_b[b] = df_b.get(b, 0) + 1
        for w in lt:
            df_l[w] = df_l.get(w, 0) + 1
        for b in bt:
            for w in lt:
                co[(b, w)] = co.get((b, w), 0) + 1
    known_bn = {v for p in lex for v in p["bn"]}
    sugg = []
    for (b, w), n in co.items():
        if n >= max(4, min_clusters) and n / min(df_b[b], df_l[w]) >= 0.8 and b not in known_bn and len(b) >= 4:
            sugg.append((b, w, n))
    sugg.sort(key=lambda x: -x[2])
    return {"spellings": spell, "suggestions": sugg[:25]}


def apply_spellings(lex: list, spellings: dict) -> list:
    for p in lex:
        for w in spellings.get(p["id"], []):
            if w not in p["keys"]:
                p["keys"].append(w)
    return lex
