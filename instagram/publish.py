#!/usr/bin/env python3
"""ينشر منشورًا واحدًا في اليوم على حساب إنستغرام واحد، من طابور معتمد، بواجهة Meta الرسمية.

الأوضاع: run (المجدول) | check (فحص بدون نشر) | on (تشغيل) | off (إيقاف)

قواعد لا تُكسر:
- الحساب المحدد في account.json فقط، وأي حساب آخر يوقف كل شيء.
- لا يُنشر إلا ما عليه approved: true، وبنفس الصور المعتمدة (تُقارن البصمة sha256).
- كل محاولة تُسجَّل قبل النشر. إذا انقطعت، لا تُعاد حتى يُعرف هل نزل المنشور أم لا.
- أي فشل يوقف النشر كله ويفتح تنبيهًا واحدًا، ولا يعيد المحاولة لوحده.
الرمز يُقرأ من IG_ACCESS_TOKEN فقط، ولا يُطبع ولا يُحفظ.
"""
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOKEN_DAYS = 60   # عمر رمز Instagram Login حسب وثائق Meta


class Stop(Exception):
    """فشل يوقف النشر حتى يراجعه صاحب الحساب."""


class Unsure(Stop):
    """لا نعرف هل نزل المنشور؛ يبقى مسجَّلًا كمحاولة مفتوحة."""


class ApiError(Exception):
    def __init__(self, msg, code=None, status=None):
        super().__init__(msg)
        self.code, self.status = code, status


class Clock:
    def now(self):
        return datetime.now(timezone.utc)

    def sleep(self, seconds):
        time.sleep(seconds)


def http(method, url, headers=None, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": "fariz-kanaan-publisher/1.0", **({"Content-Type": "application/json"} if data else {}), **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.headers, r.read()


# ---------------------------------------------------------------- Instagram

class Instagram:
    """يدعم نوعي الرموز: Instagram Login، ورمز مستخدم النظام من Meta Business."""

    def __init__(self, token, version, clock, ig=None, fb=None):
        self.token, self.v, self.clock = token, version, clock
        self.ig = (ig or os.environ.get("IG_GRAPH", "https://graph.instagram.com")).rstrip("/")
        self.fb = (fb or os.environ.get("FB_GRAPH", "https://graph.facebook.com")).rstrip("/")
        self.host = self.kind = self.uid = None

    def call(self, method, path, body=None, host=None, retry=None):
        """القراءة تُعاد عند عطل مؤقت. الكتابة لا تُعاد أبدًا."""
        url = f"{host or self.host}/{self.v}/{path}"
        tries = 3 if (retry if retry is not None else method == "GET") else 1
        for i in range(tries):
            try:
                _, _, raw = http(method, url, {"Authorization": "Bearer " + self.token}, body)
                return json.loads(raw)
            except urllib.error.HTTPError as e:
                try:
                    err = json.loads(e.read()).get("error", {})
                except Exception:  # noqa
                    err = {}
                msg = str(err.get("error_user_msg") or err.get("message") or f"HTTP {e.code}").replace(self.token, "***")
                if e.code >= 500 and i + 1 < tries:
                    self.clock.sleep(10)
                    continue
                raise ApiError(msg, err.get("code"), e.code)
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as e:
                if i + 1 < tries:
                    self.clock.sleep(10)
                    continue
                raise ApiError(f"انقطع الاتصال مع إنستغرام ({type(e).__name__})")

    def connect(self, username):
        if not self.token:
            raise Stop("الرمز IG_ACCESS_TOKEN غير موجود في أسرار GitHub")
        found, errors = [], []
        try:
            me = self.call("GET", "me?fields=user_id,username", host=self.ig)
            found = [(self.ig, "instagram", str(me.get("user_id") or me.get("id")), me.get("username"))]
        except ApiError as e:
            errors.append(str(e))
            try:
                got = self.call("GET", "me/assigned_instagram_accounts?fields=id,username", host=self.fb)
                found = [(self.fb, "system", str(a["id"]), a.get("username")) for a in got.get("data", [])]
            except ApiError as e2:
                errors.append(str(e2))
        if not found:
            raise Stop("إنستغرام رفض الرمز: " + " | ".join(errors)[:300])
        hit = [f for f in found if (f[3] or "").lower() == username.lower()]
        if not hit:
            raise Stop(f"الرمز مربوط بحساب ثاني ({found[0][3]})، والمسموح {username} فقط")
        self.host, self.kind, self.uid, _ = hit[0]

    def expires_at(self):
        """وقت انتهاء رمز النظام إن وُجد. None = لا ينتهي أو غير معروف."""
        if self.kind != "system":
            return None
        try:
            t = urllib.parse.quote(self.token, safe="")
            d = self.call("GET", f"debug_token?input_token={t}", host=self.fb).get("data", {})
        except ApiError:
            return None
        return datetime.fromtimestamp(d["expires_at"], timezone.utc) if d.get("expires_at") else None

    def recent(self, n=50):
        return self.call("GET", f"{self.uid}/media?fields=id,caption,permalink,timestamp&limit={n}").get("data", [])

    def quota_left(self):
        d = self.call("GET", f"{self.uid}/content_publishing_limit?fields=quota_usage,config").get("data", [{}])[0]
        return d.get("config", {}).get("quota_total", 50) - d.get("quota_usage", 0)

    def container(self, **params):
        return str(self.call("POST", f"{self.uid}/media", params)["id"])

    def wait_ready(self, cid):
        for _ in range(40):
            s = self.call("GET", f"{cid}?fields=status_code").get("status_code")
            if s == "FINISHED":
                return
            if s != "IN_PROGRESS":
                raise Stop(f"إنستغرام ما قبل الملف (الحالة: {s})")
            self.clock.sleep(15)
        raise Stop("إنستغرام طوّل في تجهيز الملف")


# ---------------------------------------------------------------- الحالة والتنبيه

class GitHub:
    """يحفظ الحالة في فرع مستقل، ويرفض الكتابة إذا غيّرها تشغيل ثاني."""

    def __init__(self, repo, token, branch="instagram-state", api=None):
        self.base = f"{(api or os.environ.get('GH_API', 'https://api.github.com')).rstrip('/')}/repos/{repo}"
        self.h = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}
        self.branch, self.sha = branch, None

    def _call(self, method, path, body=None):
        return json.loads(http(method, f"{self.base}/{path}", self.h, body)[2])

    def load(self):
        try:
            d = self._call("GET", f"contents/state.json?ref={self.branch}")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            return {"on": False, "stopped": None, "in_flight": None, "published": {}, "told": []}
        self.sha = d["sha"]
        return json.loads(base64.b64decode(d["content"]))

    def save(self, state, why):
        if self.sha is None:
            self._ensure_branch()
        body = {"message": f"instagram: {why}", "branch": self.branch,
                "content": base64.b64encode(json.dumps(state, ensure_ascii=False, indent=1).encode()).decode()}
        if self.sha:
            body["sha"] = self.sha
        self.sha = self._call("PUT", "contents/state.json", body)["content"]["sha"]

    def _ensure_branch(self):
        try:
            self._call("GET", f"git/ref/heads/{self.branch}")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            main = self._call("GET", "")["default_branch"]
            sha = self._call("GET", f"git/ref/heads/{main}")["object"]["sha"]
            self._call("POST", "git/refs", {"ref": f"refs/heads/{self.branch}", "sha": sha})

    def tell(self, title, text):
        owner = self.base.rsplit("/", 2)[1]
        self._call("POST", "issues", {"title": title, "body": text, "assignees": [owner]})


# ---------------------------------------------------------------- فحص المنشور

def norm(s):
    return re.sub(r"\W+", " ", re.sub(r"[\u064B-\u0652\u0640]", "", s or "")).strip()


def first_line(caption):
    return norm((caption or "").strip().split("\n")[0])


def jpeg_size(data):
    if data[:3] != b"\xff\xd8\xff":
        return None
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        m = data[i + 1]
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        i += 2 if m == 0xFF or 0xD0 <= m <= 0xD8 else 2 + int.from_bytes(data[i + 2:i + 4], "big")
    return None


def text_problems(item):
    cap, bad = item.get("caption", ""), []
    if not cap.strip() or len(cap) > 2200:
        bad.append("طول الكابشن")
    if len(cap.strip().split("\n")[0]) > 125:
        bad.append("السطر الأول أطول من 125 حرفًا")
    if len(re.findall(r"#\w+", cap)) > 5:
        bad.append("أكثر من 5 وسوم")
    if re.search(r"https?://|www\.|\{\{", cap):
        bad.append("رابط أو خانة فارغة في الكابشن")
    if item["type"] == "carousel" and not 2 <= len(item["media"]) <= 20:
        bad.append("عدد شرائح الكاروسيل")
    if item["type"] == "image" and len(item["media"]) != 1:
        bad.append("المنشور المفرد له صورة واحدة")
    if item["type"] not in ("image", "carousel", "reel"):
        bad.append("نوع المنشور غير معروف")
    if not item.get("sources"):
        bad.append("بدون مصادر")
    return bad


def media_url(m, item, cfg):
    base = os.environ.get("MEDIA_BASE", f"https://raw.githubusercontent.com/{cfg['repo']}")
    return f"{base}/{item['media_commit']}/{m['file']}"


def check_media(item, cfg):
    for m in item["media"]:
        try:
            _, _, data = http("GET", media_url(m, item, cfg), timeout=120)
        except Exception as e:  # noqa
            raise Stop(f"ملف الصورة ما ينفتح: {m['file']} ({type(e).__name__})")
        if hashlib.sha256(data).hexdigest() != m["sha256"]:
            raise Stop(f"الملف تغيّر عن النسخة المعتمدة: {m['file']}")
        if m["file"].endswith(".mp4"):
            continue
        wh = jpeg_size(data)
        if not wh or len(data) > 8_000_000 or not 320 <= wh[0] <= 1440 or (item["type"] != "reel" and not 0.8 <= wh[0] / wh[1] <= 1.91):
            raise Stop(f"الصورة ما تناسب شروط إنستغرام: {m['file']}")


# ---------------------------------------------------------------- التشغيل

class Publisher:
    def __init__(self, cfg, queue, ig, gh, clock, out=print):
        self.cfg, self.queue, self.ig, self.gh, self.clock, self.out = cfg, queue, ig, gh, clock, out
        self.tz = timezone(timedelta(hours=cfg["utc_offset_hours"]))

    def tell_once(self, state, key, title, text):
        if key not in state["told"]:
            self.gh.tell(title, text)
            state["told"].append(key)
            self.gh.save(state, "notice")

    def stop(self, state, reason, keep_attempt=False):
        state["stopped"] = {"reason": reason, "at": self.clock.now().isoformat(timespec="seconds"),
                            "item": (state.get("in_flight") or {}).get("id")}
        if not keep_attempt:
            state["in_flight"] = None
        self.gh.save(state, "stopped")
        self.gh.tell("توقف نشر إنستغرام", f"وقف النشر التلقائي لحساب {self.cfg['account']}.\n\nالسبب: {reason}\n\n"
                     "ما راح ينزل شي لين ينحل السبب ويتشغل من جديد. أرسل هذي الرسالة لكلود عشان يصلحها.")
        self.out("STOPPED: " + reason)

    def next_item(self, state):
        return next((q for q in self.queue if q.get("approved") is True and q["id"] not in state["published"]), None)

    def token_notice(self, state):
        fp = hashlib.sha256(self.ig.token.encode()).hexdigest()[:10]
        if state.get("token", {}).get("fp") != fp:
            state["token"] = {"fp": fp, "since": self.clock.now().isoformat(timespec="seconds")}
            self.gh.save(state, "new token seen")
        if self.ig.kind == "instagram":
            end = datetime.fromisoformat(state["token"]["since"]) + timedelta(days=TOKEN_DAYS)
        else:
            end = self.ig.expires_at()
        if end and end - self.clock.now() < timedelta(days=self.cfg["token_warn_days"]):
            self.tell_once(state, "token-" + fp, "رمز إنستغرام قرب ينتهي",
                           f"الرمز ينتهي تقريبًا يوم {end.astimezone(self.tz):%Y-%m-%d}. سوّ رمزًا جديدًا من صفحة تطبيقك في Meta، "
                           "وحطه مكان القديم في أسرار GitHub باسم IG_ACCESS_TOKEN.")
        return end

    def settle(self, state):
        """محاولة سابقة انقطعت: نعرف مصيرها من إنستغرام قبل أي شي ثاني."""
        fl = state["in_flight"]
        item = next((q for q in self.queue if q["id"] == fl["id"]), None)
        hit = item and self.find_published(item)
        if hit:
            return self.record(state, item, hit["id"], hit.get("permalink"), hit.get("timestamp"))
        if fl.get("container"):
            try:
                s = self.ig.call("GET", f"{fl['container']}?fields=status_code").get("status_code")
            except ApiError as e:
                raise Unsure(f"محاولة سابقة انقطعت وما قدرت أتأكد منها ({e}). شيّك على الحساب بنفسك")
            if s == "PUBLISHED":
                raise Unsure("المنشور السابق مسجّل عند إنستغرام إنه نزل، بس ما لقيته في الحساب. شيّك عليه بنفسك")
        state["in_flight"] = None
        self.gh.save(state, "earlier attempt was not published")

    def find_published(self, item):
        want = first_line(item["caption"])
        return next((m for m in self.ig.recent() if first_line(m.get("caption")) == want), None)

    def record(self, state, item, media_id, link, when=None):
        now = datetime.strptime(when, "%Y-%m-%dT%H:%M:%S%z") if when else self.clock.now()
        state["published"][item["id"]] = {"media_id": media_id, "permalink": link, "at": now.isoformat(timespec="seconds"),
                                          "day": f"{now.astimezone(self.tz):%Y-%m-%d}"}
        state["in_flight"] = None
        self.gh.save(state, f"published {item['id']}")
        self.out(f"published {item['id']} {link or media_id}")

    def slot(self):
        h, m = map(int, self.cfg["post_time"].split(":"))
        return self.clock.now().astimezone(self.tz).replace(hour=h, minute=m, second=0, microsecond=0)

    def run(self):
        state = self.gh.load()
        if not state["on"] or state["stopped"]:
            self.out("النشر متوقف: " + ((state["stopped"] or {}).get("reason") or "مفتاح التشغيل مطفي"))
            return 0
        slot = self.slot()
        late = (self.clock.now() - slot).total_seconds() / 60
        if any(p["day"] == f"{slot:%Y-%m-%d}" for p in state["published"].values()):
            self.out("منشور اليوم نزل من قبل")
            return 0
        if late < -self.cfg["max_wait_minutes"] or late > self.cfg["max_late_minutes"]:
            self.out(f"برا وقت النشر (الفرق {late:.0f} دقيقة)")
            return 0
        if late < 0:
            self.out(f"أنتظر موعد النشر {self.cfg['post_time']}")
            self.clock.sleep(-late * 60)
            state = self.gh.load()          # ممكن انطفى المفتاح أثناء الانتظار
            if not state["on"] or state["stopped"]:
                self.out("انطفى المفتاح أثناء الانتظار")
                return 0
            if any(p["day"] == f"{slot:%Y-%m-%d}" for p in state["published"].values()):
                return 0
        try:
            self.ig.connect(self.cfg["account"])
            if state["in_flight"]:
                self.settle(state)
                if any(p["day"] == f"{slot:%Y-%m-%d}" for p in state["published"].values()):
                    return 0
            self.token_notice(state)
            item = self.next_item(state)
            if not item:
                last = max(state["published"], default="none")
                self.tell_once(state, "empty-" + last, "خلص طابور إنستغرام",
                               "ما بقى منشور معتمد، فما راح ينزل شي لين تنضاف دفعة جديدة. قل لكلود: جهّز الدفعة الجاية.")
                self.out("الطابور فاضي")
                return 0
            self.publish(state, item)
            left = sum(1 for q in self.queue if q.get("approved") is True and q["id"] not in state["published"])
            if left == self.cfg["low_queue"]:
                self.tell_once(state, "low-" + item["id"], f"باقي {left} منشورات في طابور إنستغرام",
                               "قل لكلود: جهّز الدفعة الجاية، عشان ما يوقف النشر.")
            return 0
        except Unsure as e:
            self.stop(state, str(e), keep_attempt=True)
        except (Stop, ApiError) as e:
            self.stop(state, str(e))
        return 1

    def publish(self, state, item):
        bad = text_problems(item)
        if bad:
            raise Stop(f"المنشور {item['id']} فيه: " + "، ".join(bad))
        dup = self.find_published(item)
        if dup:
            raise Stop(f"المنشور {item['id']} موجود في الحساب من قبل ({dup.get('permalink')})")
        check_media(item, self.cfg)
        if self.ig.quota_left() < 1:
            raise Stop("وصل الحساب حد النشر اليومي في إنستغرام")
        # نسجل المحاولة قبل أي كتابة. إذا سبقنا تشغيل ثاني يفشل الحفظ هنا وما ينزل شي.
        state["in_flight"] = {"id": item["id"], "at": self.clock.now().isoformat(timespec="seconds")}
        self.gh.save(state, f"trying {item['id']}")
        cid = self.make(item)
        self.ig.wait_ready(cid)
        state["in_flight"]["container"] = cid
        self.gh.save(state, f"ready {item['id']}")
        try:
            mid = str(self.ig.call("POST", f"{self.ig.uid}/media_publish", {"creation_id": cid})["id"])
        except (ApiError, KeyError) as e:
            self.clock.sleep(30)
            try:
                hit = self.find_published(item)
                status = self.ig.call("GET", f"{cid}?fields=status_code").get("status_code")
            except ApiError:
                raise Unsure(f"ما وصل رد واضح وقت النشر ({e}). شيّك هل نزل المنشور {item['id']}")
            if hit:
                return self.record(state, item, hit["id"], hit.get("permalink"))
            if status == "PUBLISHED":
                raise Unsure(f"إنستغرام يقول إن المنشور {item['id']} نزل، بس ما لقيته في الحساب")
            raise Stop(f"إنستغرام رفض نشر {item['id']}: {e}")
        try:
            link = self.ig.call("GET", f"{mid}?fields=permalink").get("permalink")
        except ApiError:
            link = None
        self.record(state, item, mid, link)

    def make(self, item):
        urls = [media_url(m, item, self.cfg) for m in item["media"]]
        cap = item["caption"]
        if item["type"] == "reel":
            cover = [u for u in urls if u.endswith(".jpg")]
            video = [u for u in urls if u.endswith(".mp4")][0]
            return self.ig.container(media_type="REELS", video_url=video, caption=cap, share_to_feed=True,
                                     **({"cover_url": cover[0]} if cover else {}))
        if item["type"] == "image":
            return self.ig.container(image_url=urls[0], caption=cap, alt_text=item["media"][0]["alt"])
        kids = [self.ig.container(image_url=u, is_carousel_item=True, alt_text=m["alt"]) for u, m in zip(urls, item["media"])]
        for k in kids:
            self.ig.wait_ready(k)
        return self.ig.container(media_type="CAROUSEL", children=",".join(kids), caption=cap)

    def check(self):
        """فحص كامل بدون نشر."""
        self.ig.connect(self.cfg["account"])
        state = self.gh.load()
        end = self.token_notice(state)
        self.out(f"الحساب صحيح: {self.cfg['account']} | الرمز: " + (f"ينتهي {end:%Y-%m-%d}" if end else "ما له تاريخ انتهاء معروف"))
        self.out(f"المتبقي من حد اليوم: {self.ig.quota_left()}")
        recent = {first_line(m.get("caption")): m.get("permalink") for m in self.ig.recent()}
        problems = 0
        for q in self.queue:
            if q["id"] in state["published"]:
                continue
            bad = text_problems(q)
            if first_line(q["caption"]) in recent:
                bad.append("موجود في الحساب من قبل")
            try:
                check_media(q, self.cfg)
            except Stop as e:
                bad.append(str(e))
            problems += bool(bad)
            self.out(f"{q['id']} {q['title']}: " + ("، ".join(bad) if bad else "جاهز") + ("" if q.get("approved") else " (بدون موافقة)"))
        return problems

    def switch(self, on):
        if on and self.check():
            raise Stop("فيه منشورات تحتاج تصليح، فما اشتغل النشر")
        state = self.gh.load()
        if on and state["in_flight"]:
            raise Stop("فيه محاولة سابقة ما انعرف مصيرها. لازم تنفحص أول")
        state["on"] = on
        if on:
            state["stopped"] = None
        self.gh.save(state, "switched on" if on else "switched off")
        self.out("النشر التلقائي شغّال" if on else "النشر التلقائي متوقف")
        return 0


def main(mode):
    cfg = json.loads((HERE / "account.json").read_text(encoding="utf-8"))
    queue = json.loads((HERE / "queue.json").read_text(encoding="utf-8"))
    clock = Clock()
    ig = Instagram(os.environ.get("IG_ACCESS_TOKEN", "").strip(), cfg["api_version"], clock)
    gh = GitHub(cfg["repo"], os.environ["GITHUB_TOKEN"])
    p = Publisher(cfg, queue, ig, gh, clock, lambda s: print(s, flush=True))
    try:
        return {"run": p.run, "check": lambda: 1 if p.check() else 0,
                "on": lambda: p.switch(True), "off": lambda: p.switch(False)}[mode]()
    except (Stop, ApiError) as e:
        print(f"::error::{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
