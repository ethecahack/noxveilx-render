# -*- coding: utf-8 -*-
"""Writes NoxveilX scripts with Gemini directly (no n8n): research with Google Search, write, then fact-check."""
import json
import os
import re
import time

import requests

KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()
MODELS = ["gemini-2.5-flash", "gemini-flash-latest", "gemini-2.0-flash", "gemini-2.5-flash-lite",
          "gemini-flash-lite-latest"]
_log = print


def set_logger(fn):
    global _log
    _log = fn


def repair_json(t):
    """Escapes stray quotes / raw newlines inside JSON strings (Gemini sometimes writes "Big Crunch" unescaped)."""
    out, in_str, esc = [], False, False
    i = 0
    while i < len(t):
        c = t[i]
        if in_str:
            if esc:
                out.append(c); esc = False
            elif c == "\\":
                out.append(c); esc = True
            elif c == '"':
                j = i + 1
                while j < len(t) and t[j].isspace():
                    j += 1
                if j >= len(t) or t[j] in ",}]:":
                    in_str = False; out.append(c)
                else:
                    out.append('\\"')
            elif c == "\n":
                out.append("\\n")
            elif c in "\r\t":
                out.append(" ")
            else:
                out.append(c)
        else:
            if c == '"':
                in_str = True
            out.append(c)
        i += 1
    return "".join(out)


def parse_json(text):
    text = re.sub(r"^```[a-zA-Z]*\s*|```\s*$", "", (text or "").strip()).strip()
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e < 0:
        raise ValueError("no JSON in the answer")
    chunk = text[s:e + 1]
    try:
        return json.loads(chunk)
    except Exception:  # noqa
        return json.loads(repair_json(chunk))


def ask(prompt, search=True, temperature=0.8, tokens=8192):
    if not KEY:
        raise RuntimeError("GEMINI_API_KEY is missing")
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": tokens}}
    if search:
        body["tools"] = [{"google_search": {}}]
    last, errs = None, []
    for model in MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={KEY}"
        for attempt in range(4):
            try:
                r = requests.post(url, json=body, timeout=180)
            except Exception as e:  # noqa
                last = str(e); time.sleep(10); continue
            if r.status_code in (400, 404):
                last = f"{model}: {r.status_code} {r.text[:150]}"
                break
            if r.status_code == 429 or r.status_code >= 500:
                last = f"{model}: {r.status_code} {r.text[:220]}"
                errs.append(last)
                if "PerDay" in r.text or "per day" in r.text.lower():
                    break  # daily quota for this model is used up: try the next model
                time.sleep(20 * (attempt + 1)); continue
            if r.status_code != 200:
                last = f"{model}: {r.status_code} {r.text[:150]}"
                break
            cand = (r.json().get("candidates") or [{}])[0]
            text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
            if text.strip():
                return text
            last = f"{model}: empty answer"
            time.sleep(5)
    for e in errs[-6:]:
        _log("   " + e.replace("\n", " ")[:240])
    if search:
        _log("  Google Search grounding unavailable, retrying without it ...")
        return ask(prompt, False, temperature, tokens)
    raise RuntimeError(f"Gemini unavailable ({last})")


RULES = """Channel: NoxveilX, an English faceless YouTube channel of "midnight curiosity questions": real mysteries,
strange history, science and nature puzzles, each answered with verified facts.
Hard rules:
- Every fact must be true and checkable with Google Search. No invented quotes, numbers, names or dates.
- No women or girls anywhere: not in the story's visuals, not in image_prompt, not in stock_query
  (prefer landscapes, objects, places, animals, space, machines, hands, silhouettes of men if a person is needed).
- Family friendly, no gore. Avoid the words blood, cursed, demon, ritual, satanic, illuminati.
- Natural human voice: short punchy sentences, a strong hook in the first sentence, a payoff at the end.
- stock_query: 2-4 plain English words a stock-video site would match (e.g. "foggy forest night").
- SEO: title under 70 characters with the main keyword early; description 3 short paragraphs with keywords,
  then 5 hashtags on the last line; 15-20 tags mixing broad and long-tail searches.
"""


def _short_prompt(avoid):
    return RULES + f"""
Task: search Google for what people are curious about right now and pick ONE fresh topic that fits the channel.
Do not repeat or closely resemble any of these past titles: {json.dumps(avoid[-60:])}
Write a YouTube Short (45-58 seconds of narration, 125-150 words; count them). End the narration with:
"Follow NoxveilX for a new question every day."
Return ONLY JSON:
{{"title": "...", "narration": "...",
  "scenes": [{{"caption": "3-5 words", "stock_query": "...", "image_prompt": "vertical cinematic shot of ..."}}],
  "thumbnail_text": "2-5 punchy words that make sense on their own", "description": "...", "tags": ["..."]}}
Use 7-9 scenes in story order."""


def _long_prompt(avoid):
    return RULES + f"""
Task: search Google and pick ONE deep topic people search for (a mystery, discovery or strange event) with enough
verified material for an 8-10 minute video. Do not repeat or closely resemble these past titles: {json.dumps(avoid[-60:])}
Write 5-7 sections; total narration 1100-1400 words. Section 1 opens with a hook and a promise; the last section
gives the answer and ends with "Subscribe to NoxveilX for a new question every day."
Return ONLY JSON:
{{"title": "...", "thumbnail_text": "2-5 punchy words that make sense on their own", "thumbnail_prompt": "wide dramatic image of ...",
  "sections": [{{"heading": "short chapter name", "narration": "...",
                "scenes": [{{"caption": "...", "stock_query": "...", "image_prompt": "wide cinematic shot of ..."}}]}}],
  "description": "...", "tags": ["..."]}}
Give every section 5-7 scenes."""


def _check_prompt(draft):
    return RULES + f"""
You are the fact-checker. Verify every factual claim in this draft with Google Search.
Fix anything wrong or unverifiable (rewrite or remove it), keep the same JSON structure and keys, keep stock_query
fields, and make sure no women or girls appear in any visual field. If the topic itself is false or cannot be
verified, answer {{"verdict": "reject"}}. Otherwise answer ONLY the corrected JSON with an extra key "verdict": "ok".
Draft:
{json.dumps(draft, ensure_ascii=False)}"""


def _clean(s, n):
    return re.sub(r"[<>]", "", str(s or "")).strip()[:n]


def _ok_scene(sc):
    return isinstance(sc, dict) and (sc.get("image_prompt") or sc.get("stock_query"))


def make_script(fmt, avoid, sid):
    """Returns a script dict in the same shape the renderer has always used."""
    for attempt in range(1, 4):
        try:
            _log(f"Writing a new {fmt} script (try {attempt}) ...")
            draft = parse_json(ask(_short_prompt(avoid) if fmt == "short" else _long_prompt(avoid), True, 0.9))
            if draft.get("title") in avoid:
                raise ValueError("repeated topic")
            _log(f"  draft: {draft.get('title')}; fact-checking ...")
            d = parse_json(ask(_check_prompt(draft), True, 0.2))
            if d.get("verdict") != "ok":
                raise ValueError("fact-check rejected the topic")
            tags = d.get("tags") or draft.get("tags") or []
            tags = ",".join(_clean(t, 60) for t in (tags if isinstance(tags, list) else str(tags).split(",")))
            desc = _clean(d.get("description") or draft.get("description"), 4500)
            if fmt == "short":
                scenes = [s for s in (d.get("scenes") or []) if _ok_scene(s)][:10]
                narration = _clean(d.get("narration"), 2000)
                if len(scenes) < 4 or len(narration.split()) < 105:
                    raise ValueError("script too thin")
                if not re.search(r"follow", narration[-160:], re.I):
                    narration += " Follow NoxveilX for a new question every day."
                if "#" not in desc:
                    desc += "\n\n#Shorts #NoxveilX #Mystery #Curiosity #Facts"
                elif "#shorts" not in desc.lower():
                    desc = desc.rstrip() + " #Shorts"
                return {"id": sid, "format": "short", "title": _clean(d.get("title"), 95),
                        "narration": narration, "scenes": json.dumps(scenes, ensure_ascii=False),
                        "thumbnail_text": _clean(d.get("thumbnail_text") or draft.get("thumbnail_text"), 40),
                        "description": desc, "tags": tags}
            sections = []
            for x in d.get("sections") or []:
                if isinstance(x, dict) and x.get("narration") and isinstance(x.get("scenes"), list):
                    sc = [s for s in x["scenes"] if _ok_scene(s)][:8]
                    if sc:
                        sections.append({"heading": _clean(x.get("heading"), 60), "narration": str(x["narration"]),
                                         "scenes": sc})
            words = sum(len(s["narration"].split()) for s in sections)
            if len(sections) < 4 or words < 800:
                raise ValueError(f"long script too thin ({len(sections)} sections, {words} words)")
            return {"id": sid, "format": "long", "title": _clean(d.get("title"), 95),
                    "narration": "\n\n".join(s["narration"] for s in sections),
                    "scenes": json.dumps({"sections": sections,
                                          "thumbnail_text": _clean(d.get("thumbnail_text") or draft.get("thumbnail_text"), 40),
                                          "thumbnail_prompt": str(d.get("thumbnail_prompt") or draft.get("thumbnail_prompt") or "")},
                                         ensure_ascii=False),
                    "description": desc, "tags": tags}
        except Exception as e:  # noqa
            _log(f"  script attempt {attempt} failed: {e}")
            time.sleep(30)
    raise RuntimeError(f"could not write a {fmt} script after 3 tries")
