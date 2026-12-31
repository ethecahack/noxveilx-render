"""Upload one finished release (video.mp4, thumbnail.jpg, body.md) to the NoxveilX channel.

Nothing is uploaded unless MODE is "private" or "public". The default, "check", only tests the
connection and the texts. Standard library only. Tokens are never printed.
"""
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
CATEGORY = "27"            # Education
RETRY = {500, 502, 503, 504}


class Stop(Exception):
    """A problem worded for the person who reads the run."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a): return None       # 308 here means "resume", not a redirect


OPEN = urllib.request.build_opener(NoRedirect)


def call(method, url, data=None, headers=None, timeout=60):
    """One request -> (status, headers, body). HTTP errors come back as a status."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with OPEN.open(req, timeout=timeout) as r: return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        with e: return e.code, e.headers, e.read()


def reason(body):
    """Short, safe reason from a Google error body."""
    try: e = json.loads(body)["error"]
    except Exception: return "unknown"
    if isinstance(e, str): return e
    return ", ".join(x.get("reason", "?") for x in e.get("errors", [])) or e.get("status", "unknown")


# ---------------------------------------------------------------- texts
def parse(md):
    """Read title, description, tags and settings from a release text."""
    def block(name):
        m = re.search(rf"^### {re.escape(name)}[^\n]*\n```\n(.*?)\n```", md.replace("\r\n", "\n"), re.S | re.M)
        if not m or not m[1].strip(): raise Stop(f"نص الإصدار ناقص قسم «{name}»")
        return m[1].strip()
    title, desc = block("العنوان"), block("الوصف")
    if len(title) > 100: raise Stop("العنوان أطول من 100 حرف")
    if len(desc) > 5000: raise Stop("الوصف أطول من 5000 حرف")
    if re.search("[<>]", title + desc): raise Stop("يوتيوب ما يقبل علامتي < و > في العنوان أو الوصف")
    if "غير موجّه للأطفال" not in md: raise Stop("إعداد الجمهور مو واضح في نص الإصدار")
    tags, used = [], 0
    for t in (x.strip() for x in block("الكلمات المفتاحية").split(",")):
        cost = len(t) + (2 if " " in t else 0) + (1 if tags else 0)    # YouTube counts quotes and commas
        if t and used + cost <= 500: tags.append(t); used += cost
    synthetic = not re.search(r"المحتوى المعدّل أو الاصطناعي:\s*لا\b", md)      # unclear counts as yes
    return dict(title=title, description=desc, tags=tags, synthetic=synthetic)


def resource(meta, privacy):
    return {"snippet": {"title": meta["title"], "description": meta["description"], "tags": meta["tags"],
                        "categoryId": CATEGORY, "defaultLanguage": "en", "defaultAudioLanguage": "en"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False,
                       "containsSyntheticMedia": meta["synthetic"]}}


# ---------------------------------------------------------------- YouTube
def access_token(env):
    miss = [k for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN") if not env.get(k, "").strip()]
    if miss: raise Stop("ناقص في أسرار GitHub: " + "، ".join(miss))
    form = urllib.parse.urlencode(dict(client_id=env["YT_CLIENT_ID"].strip(), client_secret=env["YT_CLIENT_SECRET"].strip(),
                                       refresh_token=env["YT_REFRESH_TOKEN"].strip(), grant_type="refresh_token")).encode()
    code, _, body = call("POST", TOKEN, form, {"Content-Type": "application/x-www-form-urlencoded"})
    if code != 200:
        why = reason(body)
        if why == "invalid_grant": raise Stop("إذن القناة انتهى أو انسحب. أعد خطوة السماح وحدّث YT_REFRESH_TOKEN")
        if why in ("invalid_client", "unauthorized_client"): raise Stop("معرّف العميل أو سرّه غلط، أو الرمز طلع من عميل ثاني")
        raise Stop(f"قوقل رفض الدخول ({code}, {why})")
    return json.loads(body)["access_token"]


def get(path, tok, **q):
    code, _, body = call("GET", f"{API}/{path}?{urllib.parse.urlencode(q)}", headers={"Authorization": f"Bearer {tok}"})
    if code != 200: raise Stop(f"يوتيوب رفض قراءة {path} ({code}, {reason(body)})")
    return json.loads(body).get("items", [])


def channel(tok, handle):
    """The connected channel; refuses any channel but the expected one."""
    ch = get("channels", tok, part="snippet,contentDetails", mine="true")
    if not ch: raise Stop("الحساب المربوط ما عنده قناة")
    sn = ch[0]["snippet"]
    if sn.get("customUrl", "").lower().lstrip("@") != handle.lower().lstrip("@"):
        raise Stop(f"القناة المربوطة هي {sn['title']} ({sn.get('customUrl', 'بدون معرّف')})، والمطلوبة @{handle.lstrip('@')}")
    return sn["title"], ch[0]["contentDetails"]["relatedPlaylists"]["uploads"]


def already(tok, playlist, title):
    for it in get("playlistItems", tok, part="snippet", playlistId=playlist, maxResults=50):
        if it["snippet"]["title"].strip().casefold() == title.strip().casefold(): return it["snippet"]["resourceId"]["videoId"]


class Part:
    """File body from an offset, read in pieces."""
    def __init__(self, path, start): self.f = open(path, "rb"); self.f.seek(start)
    def read(self, n=-1): return self.f.read(1 << 20 if n < 0 else n)
    def close(self): self.f.close()


def send(tok, path, res, wait=time.sleep, tries=8):
    """Resumable upload. Continues where it stopped and never starts a second copy by itself."""
    size = Path(path).stat().st_size; auth = {"Authorization": f"Bearer {tok}"}
    body = json.dumps(res).encode()
    code, h, out = call("POST", f"{UPLOAD}/videos?uploadType=resumable&part=snippet,status", body, auth | {
        "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"})
    if code != 200 or not h.get("Location"): raise Stop(f"يوتيوب ما بدأ الرفع ({code}, {reason(out)})")
    url, at, ask = h["Location"], 0, False
    for n in range(tries):
        if n: wait(min(2 ** n, 60))
        try:
            if ask: code, h, out = call("PUT", url, b"", auth | {"Content-Range": f"bytes */{size}"})
            else:
                part = Part(path, at); rng = {"Content-Range": f"bytes {at}-{size - 1}/{size}"} if at else {}
                try: code, h, out = call("PUT", url, part, auth | rng | {"Content-Type": "video/mp4", "Content-Length": str(size - at)}, 600)
                finally: part.close()
        except (OSError, urllib.error.URLError):            # line dropped: ask how much arrived
            ask = True; continue
        if code in (200, 201): return json.loads(out)["id"]
        if code == 308:
            at = int(h["Range"].rsplit("-", 1)[1]) + 1 if h.get("Range") else 0; ask = False; continue
        if code in RETRY: ask = True; continue
        raise Stop(f"الرفع توقف ({code}, {reason(out)})")
    raise Stop("الاتصال انقطع أكثر من مرة. شف القناة أول، وإذا الفيديو مو فيها شغّل الرفع مرة ثانية")


def thumbnail(tok, vid, path, wait=time.sleep):
    """Shorts take a custom thumbnail only after processing. A failure here never fails the upload."""
    for _ in range(40):
        it = get("videos", tok, part="processingDetails", id=vid)
        if it and it[0].get("processingDetails", {}).get("processingStatus") == "succeeded": break
        wait(15)
    code, _, out = call("POST", f"{UPLOAD}/thumbnails/set?videoId={vid}", Path(path).read_bytes(),
                        {"Authorization": f"Bearer {tok}", "Content-Type": "image/jpeg"}, 120)
    return "تم" if code == 200 else f"ما انحط ({code}, {reason(out)})، حطه من يوتيوب"


def run(env, folder, wait=time.sleep, say=print):
    mode, handle = env.get("MODE", "check"), env.get("CHANNEL_HANDLE", "")
    if mode not in ("check", "private", "public"): raise Stop("وضع التشغيل غير معروف")
    if not handle: raise Stop("معرّف القناة ناقص")
    tok = access_token(env); name, ups = channel(tok, handle); say(f"القناة المربوطة: {name}")
    if not (folder / "body.md").exists():
        if mode == "check": say("الربط شغّال. ما انرفع شي."); return
        raise Stop("ما اخترت إصدار للرفع")
    meta = parse((folder / "body.md").read_text(encoding="utf-8")); video = folder / "video.mp4"
    if not video.exists() or video.stat().st_size < 10_000: raise Stop("ملف الفيديو ناقص")
    say(f"العنوان: {meta['title']}\nإفصاح المحتوى الاصطناعي: {'نعم' if meta['synthetic'] else 'لا'}")
    old = already(tok, ups, meta["title"])
    if old: raise Stop(f"فيه فيديو بنفس العنوان على القناة: https://youtu.be/{old}")
    if mode == "check": say("كل شي جاهز للرفع. ما انرفع شي."); return
    vid = send(tok, video, resource(meta, mode), wait); link = f"https://youtu.be/{vid}"
    (folder / "youtube.txt").write_text(link + "\n"); say(f"انرفع: {link}")
    if (folder / "thumbnail.jpg").exists():
        try: say("الصورة المصغرة: " + thumbnail(tok, vid, folder / "thumbnail.jpg", wait))
        except (Stop, OSError) as e: say(f"الصورة المصغرة ما انحطت، حطها من يوتيوب ({e})")
    return vid


if __name__ == "__main__":
    lines = []
    def say(s): print(s, flush=True); lines.append(s)
    try: run(os.environ, Path(sys.argv[1]), say=say); bad = 0
    except Stop as e: say(f"توقف: {e}"); print(f"::error::{e}"); bad = 1
    if os.environ.get("GITHUB_STEP_SUMMARY"): Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text("\n\n".join(lines) + "\n", encoding="utf-8")
    raise SystemExit(bad)
