"""Runs the uploader against a local stand-in for YouTube. Never reaches the real one."""
import json, re, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import upload

BODY = """## شورت
### العنوان
```
A Test Title
```

### الوصف
```
Line one.

#Tag
```

### الكلمات المفتاحية (Tags)
```
one,two words,three
```

### إعدادات الرفع في يوتيوب
- الجمهور: لا، غير موجّه للأطفال
- المحتوى المعدّل أو الاصطناعي: نعم
"""
ENV = dict(YT_CLIENT_ID="cid", YT_CLIENT_SECRET="SECRET-A", YT_REFRESH_TOKEN="SECRET-B", CHANNEL_HANDLE="@NoxveilX2026")


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def out(self, code, obj=None, **h):
        b = json.dumps(obj or {}).encode(); self.send_response(code)
        for k, v in h.items(): self.send_header(k, v)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self): return self.rfile.read(int(self.headers.get("Content-Length") or 0))
    def do_GET(self):
        s, p = self.server.s, urlparse(self.path).path
        if p.endswith("/channels"): return self.out(200, {"items": [{"snippet": {"title": "NoxveilX", "customUrl": s["handle"]}, "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})
        if p.endswith("/playlistItems"): return self.out(200, {"items": [{"snippet": {"title": t, "resourceId": {"videoId": "old1"}}} for t in s["titles"]]})
        s["polls"] += 1
        self.out(200, {"items": [{"processingDetails": {"processingStatus": "succeeded" if s["polls"] > 1 else "processing"}}]})
    def do_POST(self):
        s, p, b = self.server.s, urlparse(self.path), self.body()
        if p.path == "/token":
            s["token"] = parse_qs(b.decode())
            return self.out(200, {"access_token": "SECRET-C"}) if not s["grant"] else self.out(400, {"error": s["grant"]})
        assert self.headers["Authorization"] == "Bearer SECRET-C"
        if p.path.endswith("/thumbnails/set"): s["thumb"] = b; return self.out(s["thumb_code"], {"error": {"errors": [{"reason": "forbidden"}]}})
        s["starts"] += 1; s["res"] = json.loads(b); s["size"] = int(self.headers["X-Upload-Content-Length"])
        if s["start_code"] != 200: return self.out(s["start_code"], {"error": {"errors": [{"reason": "quotaExceeded"}]}})
        self.out(200, Location=f"http://127.0.0.1:{self.server.server_port}/session")
    def do_PUT(self):
        s, rng = self.server.s, self.headers.get("Content-Range", "")
        if rng.startswith("bytes */"):
            self.body(); s["asks"] += 1; n = len(s["got"])
            if n == s["size"]: return self.out(201, {"id": "vid123"})
            return self.out(308, **({"Range": f"bytes=0-{n - 1}"} if n else {}))
        if rng: assert int(re.match(r"bytes (\d+)-", rng)[1]) == len(s["got"]), "gap in upload"
        fail = s["fails"].pop(0) if s["fails"] else None
        if fail == "drop": s["got"] += self.rfile.read(300_000); self.close_connection = True; self.connection.close(); return
        s["got"] += self.body()
        if fail == "lost": self.close_connection = True; self.connection.close(); return
        if fail: s["got"] = s["got"][:0] if fail == 503 else s["got"]; return self.out(fail, {"error": {"errors": [{"reason": "backendError"}]}})
        self.out(201, {"id": "vid123"})


class Upload(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake); threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.s = self.srv.s = dict(handle="@noxveilx2026", titles=["Another"], grant="", start_code=200, thumb_code=200, fails=[], got=b"", starts=0, asks=0, polls=0, thumb=None, res=None)
        base = f"http://127.0.0.1:{self.srv.server_port}"
        self.old = upload.TOKEN, upload.API, upload.UPLOAD
        upload.TOKEN, upload.API, upload.UPLOAD = base + "/token", base + "/v3", base + "/upload/v3"
        self.tmp = tempfile.TemporaryDirectory(); self.d = Path(self.tmp.name); self.log = []
        self.video = bytes(range(256)) * 4096
        (self.d / "video.mp4").write_bytes(self.video); (self.d / "thumbnail.jpg").write_bytes(b"jpegdata"); (self.d / "body.md").write_text(BODY, encoding="utf-8")
    def tearDown(self):
        upload.TOKEN, upload.API, upload.UPLOAD = self.old; self.srv.shutdown(); self.srv.server_close(); self.tmp.cleanup()
        self.assertNotIn("SECRET", "\n".join(self.log))
    def go(self, **e): return upload.run(ENV | e, self.d, wait=lambda s: None, say=self.log.append)
    def stops(self, text, **e):
        with self.assertRaises(upload.Stop) as c: self.go(**e)
        self.assertIn(text, str(c.exception)); self.assertNotIn("SECRET", str(c.exception))

    def test_default_uploads_nothing(self): self.go(); self.assertEqual(self.s["starts"], 0)
    def test_connection_check_without_release(self): (self.d / "body.md").unlink(); self.go(); self.assertEqual(self.s["starts"], 0)
    def test_public(self):
        self.assertEqual(self.go(MODE="public"), "vid123"); st = self.s["res"]["status"]
        self.assertEqual(self.s["got"], self.video); self.assertEqual(self.s["thumb"], b"jpegdata")
        self.assertEqual(st, {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True})
        self.assertEqual(self.s["res"]["snippet"]["tags"], ["one", "two words", "three"])
        self.assertEqual((self.d / "youtube.txt").read_text().strip(), "https://youtu.be/vid123")
    def test_private(self): self.go(MODE="private"); self.assertEqual(self.s["res"]["status"]["privacyStatus"], "private")
    def test_resumes_after_drop(self): self.s["fails"] = ["drop"]; self.go(MODE="public"); self.assertEqual(self.s["got"], self.video); self.assertEqual(self.s["starts"], 1)
    def test_server_error(self): self.s["fails"] = [503, 503]; self.go(MODE="public"); self.assertEqual(self.s["got"], self.video)
    def test_lost_answer_is_not_sent_twice(self): self.s["fails"] = ["lost"]; self.assertEqual(self.go(MODE="public"), "vid123"); self.assertEqual((self.s["starts"], len(self.s["got"])), (1, len(self.video)))
    def test_refusal_is_final(self): self.s["fails"] = [403]; self.stops("الرفع توقف", MODE="public"); self.assertEqual(self.s["starts"], 1)
    def test_quota(self): self.s["start_code"] = 403; self.stops("quotaExceeded", MODE="public")
    def test_same_title(self): self.s["titles"] = ["a test title "]; self.stops("بنفس العنوان", MODE="public"); self.assertEqual(self.s["starts"], 0)
    def test_wrong_channel(self): self.s["handle"] = "@someoneelse"; self.stops("القناة المربوطة", MODE="public"); self.assertEqual(self.s["starts"], 0)
    def test_expired(self): self.s["grant"] = "invalid_grant"; self.stops("انتهى", MODE="public")
    def test_missing_secret(self): self.stops("YT_REFRESH_TOKEN", YT_REFRESH_TOKEN="")
    def test_thumbnail_refusal_keeps_upload(self): self.s["thumb_code"] = 403; self.assertEqual(self.go(MODE="public"), "vid123")
    def test_unknown_mode(self): self.stops("وضع", MODE="yes")
    def test_texts(self):
        with self.assertRaises(upload.Stop): upload.parse(BODY.replace("A Test Title", "x" * 101))
        with self.assertRaises(upload.Stop): upload.parse(BODY.replace("Line one.", "a < b"))
        with self.assertRaises(upload.Stop): upload.parse(BODY.replace("غير موجّه للأطفال", "موجّه للأطفال"))
        self.assertFalse(upload.parse(BODY.replace("الاصطناعي: نعم", "الاصطناعي: لا"))["synthetic"])
        self.assertTrue(upload.parse(BODY.replace("- المحتوى المعدّل أو الاصطناعي: نعم\n", ""))["synthetic"])
        many = upload.parse(BODY.replace("one,two words,three", ",".join(f"tag number {i}" for i in range(80))))["tags"]
        self.assertLessEqual(len(",".join(f'"{t}"' for t in many)), 500)


if __name__ == "__main__": unittest.main()
