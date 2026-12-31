"""One-off diagnosis: why does Instagram refuse the news reels (error 2207076)?

It makes Instagram containers and only WATCHES their status. It never calls media_publish, so nothing is posted.
Two phases, run by .github/workflows/ig-diag.yml:
  prepare - download the reel of the Facebook Page, make a plainly encoded copy, put both on the reels-posted branch folder
  test    - try several ways to give the video to Instagram, write the result to ig_diag.md, clean up
The token is never printed.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aggregator import social  # noqa: E402

V = "v25.0"
CONTROL = "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerBlazes.mp4"
STATE = Path(os.environ.get("STATE_DIR", "reel_state"))
DIAG = STATE / "diag"
REPO = os.environ.get("GITHUB_REPOSITORY", "beyondbangla/beyondbangla.github.io")
TOKEN = os.environ.get("FB_PAGE_TOKEN", "")
PAGE = os.environ.get("FB_PAGE_ID", "")
LINES = []


def log(text=""):
    print(text, flush=True)
    LINES.append(str(text).replace(TOKEN, "***") if TOKEN else str(text))


def probe(path: Path) -> str:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,profile,level,width,height,r_frame_rate,pix_fmt,sample_rate,channels,bit_rate,field_order:format=duration,size,bit_rate,format_name",
             "-of", "json", str(path)], capture_output=True, text=True, timeout=60).stdout
        d = json.loads(out)
    except Exception as exc:   # noqa: BLE001
        return f"ffprobe failed: {exc}"
    rows = []
    for s in d.get("streams", []):
        rows.append(", ".join(f"{k}={s[k]}" for k in s))
    f = d.get("format", {})
    rows.append("format: " + ", ".join(f"{k}={f[k]}" for k in f))
    return "\n".join("    " + r for r in rows)


def head(url: str) -> str:
    req = urllib.request.Request(url, headers={"Range": "bytes=0-1", "User-Agent": "diag"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            h = r.headers
            return f"HTTP {r.status}, type={h.get('Content-Type')}, range={h.get('Content-Range')}, accept-ranges={h.get('Accept-Ranges')}, length={h.get('Content-Length')}"
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}"
    except Exception as exc:   # noqa: BLE001
        return f"failed: {exc}"


def prepare() -> int:
    DIAG.mkdir(parents=True, exist_ok=True)
    state = json.loads((STATE / "reels.json").read_text(encoding="utf-8"))
    rec = next((p for p in reversed(state.get("posted", [])) if p.get("fb")), None)
    if not rec:
        log("no posted reel with a Facebook id")
        return 1
    url = social.video_source(rec["fb"], TOKEN, V)
    if not url:
        log("Facebook gave no address for the video")
        return 1
    log(f"reel {rec['id']} (fb {rec['fb']}), source host {urllib.parse.urlparse(url).netloc}")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "diag"}), timeout=120) as r:
        data = r.read()
    (DIAG / "orig.mp4").write_bytes(data)
    log(f"downloaded {len(data)} bytes")
    log("orig.mp4:\n" + probe(DIAG / "orig.mp4"))
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(DIAG / "orig.mp4"),
           "-vf", "scale=1080:1920:flags=lanczos,fps=30,format=yuv420p", "-c:v", "libx264", "-profile:v", "main", "-level", "4.0",
           "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
           "-movflags", "+faststart", str(DIAG / "plain.mp4")]
    subprocess.run(cmd, check=True, timeout=300)
    log("plain.mp4:\n" + probe(DIAG / "plain.mp4"))
    (DIAG / "src.txt").write_text(url, encoding="utf-8")
    return 0


def post(url: str, body: dict) -> dict:
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    return social._graph(url, urllib.parse.urlencode({**body, "access_token": TOKEN}).encode("utf-8"), form, TOKEN, 60)


def watch(cid: str, tries: int = 24) -> str:
    last = {}
    for _ in range(tries):
        try:
            last = social._get(cid, {"fields": "status_code,status"}, TOKEN, V, 60)
        except social.FBError as exc:
            return f"status check failed: {exc}"
        if last.get("status_code") in ("FINISHED", "ERROR", "EXPIRED"):
            break
        time.sleep(5)
    return json.dumps(last, ensure_ascii=False)


def one(name: str, ig: str, extra: dict, upload=None) -> str:
    t0 = time.time()
    out = []
    try:
        made = post(f"https://graph.facebook.com/{V}/{ig}/media",
                    {"media_type": "REELS", "caption": "diagnosis, never published", "share_to_feed": "true", **extra})
        cid = str(made.get("id") or "")
        out.append(f"container made ({'uri given' if made.get('uri') else 'no uri'})")
        if upload:
            out.append("upload: " + upload(cid, made))
        out.append("status: " + watch(cid))
    except social.FBError as exc:
        out.append(f"graph error: code={exc.code} {exc}")
    return f"{name}  [{time.time() - t0:.0f}s]\n    " + "\n    ".join(out)


def put_bytes(path: Path):
    def run(cid: str, made: dict) -> str:
        data = path.read_bytes()
        up = str(made.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{V}/{cid}")
        try:
            return json.dumps(social._graph(up, data, social._upload_headers(TOKEN, len(data)), TOKEN, 300))
        except social.FBError as exc:
            return f"failed: {exc}"
    return run


def put_url(url: str):
    def run(cid: str, made: dict) -> str:
        up = str(made.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{V}/{cid}")
        try:
            return json.dumps(social._graph(up, b"", {"Authorization": f"OAuth {TOKEN}", "file_url": url}, TOKEN, 120))
        except social.FBError as exc:
            return f"failed: {exc}"
    return run


def test() -> int:
    ig = social.instagram_id(PAGE, TOKEN, V)
    log(f"instagram account found: {bool(ig)}")
    src = (DIAG / "src.txt").read_text(encoding="utf-8").strip()
    raw = f"https://raw.githubusercontent.com/{REPO}/reels-posted/diag"
    log("raw robots.txt: " + head("https://raw.githubusercontent.com/robots.txt"))
    for n in ("orig.mp4", "plain.mp4"):
        log(f"raw {n}: " + head(f"{raw}/{n}"))
    log("control sample: " + head(CONTROL))
    jobs = [
        ("T1 control sample, video_url", {"video_url": CONTROL}, None),
        ("T2 Facebook address, video_url", {"video_url": src}, None),
        ("T3 raw GitHub address of the Facebook copy, video_url", {"video_url": f"{raw}/orig.mp4"}, None),
        ("T4 raw GitHub address of the plain copy, video_url", {"video_url": f"{raw}/plain.mp4"}, None),
        ("T5 resumable, file bytes of the Facebook copy", {"upload_type": "resumable"}, put_bytes(DIAG / "orig.mp4")),
        ("T6 resumable, file bytes of the plain copy", {"upload_type": "resumable"}, put_bytes(DIAG / "plain.mp4")),
        ("T7 resumable, file_url = Facebook address", {"upload_type": "resumable"}, put_url(src)),
        ("T8 resumable, file_url = raw GitHub address of the plain copy", {"upload_type": "resumable"}, put_url(f"{raw}/plain.mp4")),
    ]
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = list(pool.map(lambda j: one(j[0], ig, j[1], j[2]), jobs))
    for r in results:
        log(r)
    return 0


def main() -> int:
    phase = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        code = prepare() if phase == "prepare" else test() if phase == "test" else 2
    except Exception as exc:   # noqa: BLE001
        log(f"{phase} crashed: {type(exc).__name__}: {str(exc)[:300]}")
        code = 1
    STATE.mkdir(parents=True, exist_ok=True)
    mode = "a" if phase == "test" and (STATE / "ig_diag.md").exists() else "w"
    with open(STATE / "ig_diag.md", mode, encoding="utf-8") as f:
        f.write(f"## {phase}\n\n```\n" + "\n".join(LINES) + "\n```\n\n")
    if phase == "test":
        for p in DIAG.glob("*"):
            p.unlink()
        DIAG.rmdir()
    return code


if __name__ == "__main__":
    sys.exit(main())
