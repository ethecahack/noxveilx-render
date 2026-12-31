#!/usr/bin/env python3
"""يحدّث queue.json من ملفات posts والصور المصمَّمة. كل منشور جديد يدخل بدون موافقة.

الاستخدام: python instagram/make_queue.py <مجلد الصور> <رقم حفظة فرع الصور>
المنشور المعتمد لا يتغير إلا إذا تغيّر نصه أو صوره، وعندها تسقط الموافقة.
"""
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIND = {"static": "image", "interactive": "image", "carousel": "carousel", "reel": "reel"}


def alt(slide):
    parts = [slide.get("headline"), slide.get("headline_gold")]
    if slide.get("stat"):
        parts.append(f"{slide['stat']} {slide.get('stat_label', '')}")
    parts += [slide.get("text"), slide.get("sub"), slide.get("quote")]
    parts += [f"{r['k']}: {r['v']}" for r in slide.get("rows", [])]
    parts += [f"{p['title']}: {p['text']}" for p in slide.get("points", [])]
    parts += slide.get("options", [])
    return ("تصميم عليه نص: " + "، ".join(re.sub(r"\*\*", "", p).strip(" .،") for p in parts if p))[:900]


def build(posts_dir, media_dir, commit, old):
    old = {q["id"]: q for q in old}
    out = []
    for f in sorted(posts_dir.glob("POST_*.json")):
        p = json.loads(f.read_text(encoding="utf-8"))
        files = sorted((media_dir / f.stem).glob("*.jpg")) + sorted((media_dir / f.stem).glob("*.mp4"))
        if not files:
            if f.stem in old:
                out.append(old[f.stem])
            continue
        slides = p.get("slides", [])
        media = [{"file": f"{f.stem}/{m.name}", "sha256": hashlib.sha256(m.read_bytes()).hexdigest(),
                  "alt": alt(slides[i]) if i < len(slides) else p["title"]} for i, m in enumerate(files)]
        item = {"id": f.stem, "title": p["title"], "type": KIND[p["type"]], "approved": False,
                "caption": p["caption"].strip() + "\n\n" + p.get("hashtags", ""), "media_commit": commit,
                "media": media, "sources": p["sources"]}
        was = old.get(f.stem)
        same = was and was["caption"] == item["caption"] and [m["sha256"] for m in was["media"]] == [m["sha256"] for m in media]
        out.append(was if same else item)
    return out


if __name__ == "__main__":
    q = HERE / "queue.json"
    old = json.loads(q.read_text(encoding="utf-8")) if q.exists() else []
    new = build(HERE / "posts", Path(sys.argv[1]), sys.argv[2], old)
    q.write_text(json.dumps(new, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(new)} posts, approved: {sum(i['approved'] for i in new)}")
