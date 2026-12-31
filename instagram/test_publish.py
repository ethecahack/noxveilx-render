"""اختبارات على خادم بديل يقلّد إنستغرام وGitHub. ما فيها أي اتصال بحساب حقيقي."""
import base64
import hashlib
import json
import threading
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import make_queue
import publish as P

HERE = Path(__file__).resolve().parent
JPG = b"\xff\xd8\xff\xe0\x00\x04\x00\x00\xff\xc0\x00\x11\x08\x04\x38\x04\x38\x03" + b"\x00" * 60 + b"\xff\xd9"
TOKEN = "FAKE-TOKEN-FOR-TESTS"
ALLOWED = {"image_url", "video_url", "cover_url", "media_type", "caption", "alt_text", "is_carousel_item", "children", "share_to_feed"}


class World:
    """حالة الخادم البديل، وفيها مفاتيح تفتعل الأعطال."""

    def __init__(self):
        self.username, self.kind = "fariz.kanaan", "instagram"
        self.media, self.containers, self.issues, self.files = [], {}, [], {}
        self.state = self.state_sha = None
        self.publish_calls = self.puts = 0
        self.fail = None            # drop_after | drop_before | reject | container | token | conflict
        self.expires_at = 0
        self.branches = {"main"}
        self.clock = None


def handler(w):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, obj, raw=False):
            data = obj if raw else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def err(self, msg, code=400, n=100):
            self.send(code, {"error": {"message": msg, "code": n}})

        def body(self):
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")

        def do_GET(self):
            u = urllib.parse.urlsplit(self.path)
            parts = u.path.strip("/").split("/")
            if parts[0] == "files":
                f = w.files.get("/".join(parts[2:]))
                return self.send(200, f, raw=True) if f else self.err("missing", 404)
            if parts[0] == "gh":
                return self.gh_get(parts[4:])
            host, path = parts[0], "/".join(parts[2:])
            if w.fail == "token" or self.headers.get("Authorization") != "Bearer " + TOKEN:
                return self.err(f"Invalid OAuth access token {TOKEN}", 400, 190)
            if path == "me":
                if w.kind == "system":
                    return self.err("Cannot parse access token", 400, 190)
                return self.send(200, {"user_id": "17", "username": w.username})
            if path == "me/assigned_instagram_accounts" and host == "fb":
                return self.send(200, {"data": [{"id": "17", "username": w.username}]})
            if path == "debug_token":
                return self.send(200, {"data": {"expires_at": w.expires_at}})
            if path == "17/media":
                return self.send(200, {"data": w.media[::-1]})
            if path == "17/content_publishing_limit":
                return self.send(200, {"data": [{"quota_usage": 0, "config": {"quota_total": 100}}]})
            if path in w.containers:
                return self.send(200, {"status_code": w.containers[path]["status"]})
            hit = [m for m in w.media if m["id"] == path]
            return self.send(200, hit[0]) if hit else self.err("unknown object")

        def do_POST(self):
            parts = self.path.strip("/").split("/")
            b = self.body()
            if parts[0] == "gh":
                if parts[4] == "issues":
                    w.issues.append(b)
                else:
                    w.branches.add(b["ref"].split("/")[-1])
                return self.send(201, {})
            path = "/".join(parts[2:])
            if path == "17/media":
                if set(b) - ALLOWED:
                    return self.err("Unsupported parameter")
                if b.get("children"):
                    assert all(c in w.containers for c in b["children"].split(","))
                cid = f"c{len(w.containers) + 1}"
                w.containers[cid] = {**b, "status": "ERROR" if w.fail == "container" else "FINISHED"}
                return self.send(200, {"id": cid})
            if path == "17/media_publish":
                w.publish_calls += 1
                c = w.containers[b["creation_id"]]
                if w.fail == "reject":
                    return self.err("The media is not allowed")
                if w.fail != "drop_before":
                    c["status"] = "PUBLISHED"
                    w.media.append({"id": f"m{len(w.media) + 1}", "caption": c.get("caption"), "permalink": f"https://ig.test/{len(w.media) + 1}",
                                    "timestamp": w.clock.now().strftime("%Y-%m-%dT%H:%M:%S+0000")})
                if w.fail in ("drop_after", "drop_before"):
                    return self.connection.close()
                return self.send(200, {"id": w.media[-1]["id"]})
            self.err("unknown")

        def gh_get(self, p):
            if not p:
                return self.send(200, {"default_branch": "main"})
            if p[0] == "contents":
                if w.state is None:
                    return self.err("no", 404)
                return self.send(200, {"sha": w.state_sha, "content": base64.b64encode(json.dumps(w.state).encode()).decode()})
            b = p[-1]
            return self.send(200, {"object": {"sha": "s"}}) if b in w.branches else self.err("no", 404)

        def do_PUT(self):
            b = self.body()
            w.puts += 1
            if w.fail == "conflict" or b.get("sha") != w.state_sha or b["branch"] not in w.branches:
                return self.err("conflict", 409)
            w.state = json.loads(base64.b64decode(b["content"]))
            w.state_sha = f"sha{w.puts}"
            return self.send(200, {"content": {"sha": w.state_sha}})
    return H


class FakeClock:
    def __init__(self, t):
        self.t, self.on_sleep = t, None

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += timedelta(seconds=s)
        if self.on_sleep:
            f, self.on_sleep = self.on_sleep, None
            f()


def riyadh(day, h, m=0):
    return datetime(2027, 1, day, h, m, tzinfo=timezone(timedelta(hours=3))).astimezone(timezone.utc)


def item(n, kind="image", files=1, approved=True):
    ext = lambda i: "mp4" if kind == "reel" and i else "jpg"
    media = [{"file": f"POST_{n:03d}/s{i}.{ext(i)}", "sha256": hashlib.sha256(JPG).hexdigest(), "alt": "نص"} for i in range(files)]
    return {"id": f"POST_{n:03d}", "title": f"منشور {n}", "type": kind, "approved": approved, "media_commit": "abc",
            "caption": f"السطر الأول رقم {n}\n\nنص\n\n#وسم", "media": media, "sources": [{"title": "x", "url": "https://x.test"}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.w))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        P.os.environ["MEDIA_BASE"] = self.url + "/files"
        self.clock = self.w.clock = FakeClock(riyadh(5, 19))
        self.queue = [item(13, "carousel", 3), item(14), item(15, "reel", 2), item(16)]
        self.log = []

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def pub(self, token=TOKEN):
        for q in self.queue:
            for m in q["media"]:
                self.w.files.setdefault(m["file"], JPG)
        cfg = {**json.loads((HERE / "account.json").read_text(encoding="utf-8"))}
        ig = P.Instagram(token, cfg["api_version"], self.clock, self.url + "/ig", self.url + "/fb")
        gh = P.GitHub("someone/repo", "gh", api=self.url + "/gh")
        return P.Publisher(cfg, self.queue, ig, gh, self.clock, self.log.append)

    def on(self):
        self.assertEqual(self.pub().switch(True), 0)

    def day(self, d, h=19, m=0):
        self.clock.t = riyadh(d, h, m)


class Tests(Base):
    def test_off_by_default(self):
        self.assertEqual(self.pub().run(), 0)
        self.assertEqual((self.w.publish_calls, self.w.media), (0, []))

    def test_waits_for_nine_then_publishes_each_kind_once(self):
        self.on()
        for d in (5, 6, 7, 8):
            self.day(d)
            self.assertEqual(self.pub().run(), 0)
            self.assertEqual(self.clock.now(), riyadh(d, 21))
            self.assertEqual(self.pub().run(), 0)      # تشغيل ثاني بنفس اليوم
        self.assertEqual([m["caption"].split("\n")[0][-2:] for m in self.w.media], ["13", "14", "15", "16"])
        self.assertEqual(self.w.publish_calls, 4)
        car = [c for c in self.w.containers.values() if c.get("media_type") == "CAROUSEL"][0]
        self.assertEqual(len(car["children"].split(",")), 3)
        self.assertTrue(any(c.get("media_type") == "REELS" and c["cover_url"].endswith(".jpg") for c in self.w.containers.values()))

    def test_empty_queue_tells_once(self):
        self.queue = [item(13)]
        self.on()
        for d in (5, 6, 7):
            self.day(d)
            self.pub().run()
        self.assertEqual(len(self.w.media), 1)
        self.assertEqual([i["title"] for i in self.w.issues], ["خلص طابور إنستغرام"])

    def test_low_queue_warns(self):
        self.on()
        for d in (5, 6):
            self.day(d)
            self.pub().run()
        self.assertEqual(len([i for i in self.w.issues if "باقي 2" in i["title"]]), 1)

    def test_unapproved_is_never_published(self):
        self.queue = [item(13, approved=False), item(14, approved="yes"), item(15)]
        self.on()
        self.pub().run()
        self.assertEqual([m["caption"].split("\n")[0][-2:] for m in self.w.media], ["15"])

    def test_wrong_account_stops(self):
        self.on()
        self.w.username = "fariz.abu.mohammed"
        self.assertEqual(self.pub().run(), 1)
        self.assertEqual(self.w.containers, {})
        self.assertIn("fariz.abu.mohammed", self.w.state["stopped"]["reason"])
        self.w.username = "fariz.kanaan"
        self.day(6)
        self.assertEqual(self.pub().run(), 0)          # يبقى واقفًا وبدون تنبيه ثاني
        self.assertEqual((len(self.w.issues), self.w.media), (1, []))

    def test_wrong_account_cannot_be_switched_on(self):
        self.w.username = "other"
        with self.assertRaises(P.Stop):
            self.pub().switch(True)

    def test_system_token_works_and_wrong_account_refused(self):
        self.w.kind = "system"
        self.on()
        self.pub().run()
        self.assertEqual(len(self.w.media), 1)
        self.w.username = "other"
        self.day(6)
        self.assertEqual(self.pub().run(), 1)
        self.assertEqual(len(self.w.media), 1)

    def test_bad_token_stops_and_is_not_leaked(self):
        self.on()
        self.w.fail = "token"
        self.assertEqual(self.pub().run(), 1)
        self.assertNotIn(TOKEN, json.dumps([self.w.state, self.w.issues, self.log], ensure_ascii=False))

    def test_missing_token(self):
        with self.assertRaises(P.Stop):
            self.pub(token="").check()

    def test_reply_lost_after_publish_is_not_repeated(self):
        self.on()
        self.w.fail = "drop_after"
        self.assertEqual(self.pub().run(), 0)
        self.w.fail = None
        self.pub().run()
        self.assertEqual((self.w.publish_calls, len(self.w.media)), (1, 1))
        self.assertIn("POST_013", self.w.state["published"])

    def test_reply_lost_before_publish_stops(self):
        self.on()
        self.w.fail = "drop_before"
        self.assertEqual(self.pub().run(), 1)
        self.assertEqual((self.w.publish_calls, len(self.w.issues), self.w.media), (1, 1, []))

    def test_rejected_post_stops_everything(self):
        self.on()
        self.w.fail = "reject"
        self.assertEqual(self.pub().run(), 1)
        self.w.fail = None
        self.day(6)
        self.pub().run()
        self.assertEqual((self.w.publish_calls, self.w.media, len(self.w.issues)), (1, [], 1))

    def test_bad_container_stops(self):
        self.on()
        self.w.fail = "container"
        self.assertEqual(self.pub().run(), 1)
        self.assertEqual(self.w.publish_calls, 0)

    def test_killed_mid_way_is_settled_from_the_account(self):
        self.on()
        s = self.w.state
        s["in_flight"] = {"id": "POST_013", "at": "x", "container": "c9"}
        self.w.containers["c9"] = {"status": "PUBLISHED"}
        self.w.media.append({"id": "m1", "caption": self.queue[0]["caption"], "permalink": "p", "timestamp": "2027-01-04T18:00:00+0000"})
        self.pub().run()                               # أمس نزل 13، واليوم ينزل 14
        self.assertEqual(sorted(self.w.state["published"]), ["POST_013", "POST_014"])
        self.assertEqual(self.w.publish_calls, 1)

    def test_killed_mid_way_unknown_stops_and_stays_locked(self):
        self.on()
        self.w.state["in_flight"] = {"id": "POST_013", "at": "x", "container": "c9"}
        self.w.containers["c9"] = {"status": "PUBLISHED"}
        self.assertEqual(self.pub().run(), 1)
        self.assertEqual(self.w.publish_calls, 0)
        with self.assertRaises(P.Stop):
            self.pub().switch(True)

    def test_already_on_the_account(self):
        self.on()
        self.w.media.append({"id": "old", "caption": "السَّطر الأوّل رقم 13\n\nقديم".replace("ّ", "").replace("َ", ""), "permalink": "p", "timestamp": "2026-11-20T18:00:00+0000"})
        self.assertEqual(self.pub().run(), 1)
        self.assertEqual(self.w.publish_calls, 0)

    def test_changed_picture_stops(self):
        self.on()
        self.w.files["POST_013/s1.jpg"] = JPG + b"x"
        self.assertEqual(self.pub().run(), 1)
        self.assertEqual(self.w.containers, {})

    def test_switch_off_while_waiting(self):
        self.on()
        self.clock.on_sleep = lambda: self.pub().switch(False)
        self.assertEqual(self.pub().run(), 0)
        self.assertEqual(self.w.publish_calls, 0)

    def test_two_runs_at_once(self):
        self.on()
        a = self.pub()
        self.clock.on_sleep = lambda: self.pub().run()
        a.run()
        self.assertEqual((self.w.publish_calls, len(self.w.media)), (1, 1))

    def test_state_conflict_publishes_nothing(self):
        self.on()
        self.w.fail = "conflict"
        with self.assertRaises(P.urllib.error.HTTPError):
            self.pub().run()
        self.assertEqual(self.w.publish_calls, 0)

    def test_outside_the_window(self):
        self.on()
        for h, m in ((9, 0), (23, 45)):
            self.day(5, h, m)
            self.pub().run()
        self.assertEqual(self.w.publish_calls, 0)
        self.day(5, 23, 0)
        self.pub().run()
        self.assertEqual(self.w.publish_calls, 1)

    def test_token_near_its_end_warns_once(self):
        self.queue += [item(n) for n in range(20, 30)]
        self.on()
        self.clock.t += timedelta(days=52)
        self.pub().run()
        self.clock.t += timedelta(days=1)
        self.pub().run()
        self.assertEqual(len([i for i in self.w.issues if "رمز" in i["title"]]), 1)

    def test_text_rules(self):
        q = item(1)
        for cap in ("x" * 126, "a\n" + "#w " * 6, "a\nhttps://x.y", "{{الرقم}}", ""):
            self.assertTrue(P.text_problems({**q, "caption": cap}), cap)
        self.assertEqual(P.text_problems(q), [])

    def test_real_queue_is_clean(self):
        f = HERE / "queue.json"
        for q in json.loads(f.read_text(encoding="utf-8")) if f.exists() else []:
            self.assertEqual(P.text_problems(q), [], q["id"])
            self.assertTrue(all(0 < len(m["alt"]) <= 1000 for m in q["media"]))

    def test_changed_text_loses_its_approval(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            posts, media = Path(t, "p"), Path(t, "m", "POST_013")
            posts.mkdir()
            media.mkdir(parents=True)
            (media / "slide_01.jpg").write_bytes(JPG)
            post = {"type": "static", "title": "t", "caption": "a", "hashtags": "#b", "sources": [1], "slides": [{"headline": "h"}]}
            f = posts / "POST_013.json"
            f.write_text(json.dumps(post))
            q = make_queue.build(posts, media.parent, "c1", [])
            self.assertFalse(q[0]["approved"])
            q[0]["approved"] = True
            self.assertTrue(make_queue.build(posts, media.parent, "c2", q)[0]["approved"])
            f.write_text(json.dumps({**post, "caption": "changed"}))
            self.assertFalse(make_queue.build(posts, media.parent, "c3", q)[0]["approved"])


if __name__ == "__main__":
    unittest.main()
