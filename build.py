"""
Web tin GameFi tự cập nhật + AI viết sẵn bài để bạn tự đăng.

1. Đọc RSS trong feeds.json (chủ đề có "filter": true chỉ giữ tin chứa từ khóa trong "keywords").
2. Lấy lại bài AI đã viết ở lần chạy trước (từ news.json của chính trang web, qua PREV_URL)
   để không viết lại, không tốn lượt gọi AI.
3. Tin mới chưa có bài: Gemini (free tier) viết bài tiếng Việt ngắn, hợp để đăng X.
4. Tạo site/index.html + site/news.json (GitHub Actions deploy lên GitHub Pages).

Chạy:  python build.py
Yêu cầu: Python >= 3.10, feedparser 6.0.12, requests 2.34.2.
Biến môi trường: GEMINI_API_KEY (không có thì chỉ hiện tin, không viết bài), PREV_URL,
MAX_AGE_DAYS, MAX_ITEMS, WRITE_MAX, GEMINI_MODEL, POST_STYLE, SITE_TITLE, TIMEZONE.
"""
from __future__ import annotations

import calendar
import html
import json
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import feedparser
import requests

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "site"
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Ho_Chi_Minh"))
MAX_AGE_DAYS = float(os.getenv("MAX_AGE_DAYS", "7"))      # tin GameFi ra chậm nên giữ 7 ngày
MAX_ITEMS = int(os.getenv("MAX_ITEMS", "80"))             # tối đa số tin hiển thị
WRITE_MAX = int(os.getenv("WRITE_MAX", "10"))             # số tin mỗi lần gọi AI
MAX_BATCHES = int(os.getenv("MAX_BATCHES", "4"))          # tối đa số lần gọi AI mỗi lần chạy
GN_MAX = int(os.getenv("GN_MAX", "15"))      # tối đa số tin Google News tìm link gốc mỗi lần
THREAD_MIN = int(os.getenv("THREAD_MIN", "7"))  # tin từ điểm này trở lên có thêm bản thread
THREAD_MAX = int(os.getenv("THREAD_MAX", "8"))  # tối đa số thread viết mới mỗi lần
PREV_MODEL = ""
WARNINGS: list[str] = []  # ghi vào news.json để xem lỗi mà không cần mở log Actions
IMG_MAX = int(os.getenv("IMG_MAX", "40"))                 # tối đa số bài tải trang để lấy ảnh nét mỗi lần             # tối đa số bài AI viết mỗi lần chạy
SITE_TITLE = os.getenv("SITE_TITLE", "GameFi News")
PREV_URL = os.getenv("PREV_URL", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# Thử lần lượt; nếu tất cả lỗi, tự hỏi Google danh sách model "flash" còn dùng được rồi thử tiếp.
GEMINI_MODELS = [m.strip() for m in os.getenv("GEMINI_MODEL", "gemini-flash-latest,gemini-flash-lite-latest,gemini-3.5-flash,gemini-3.5-flash-lite").split(",") if m.strip()]
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
AI_STATUS = {"ok": None, "model": "", "error": ""}
POST_STYLE = os.getenv("POST_STYLE", (
    "An English post for X (Twitter). Natural, engaging but neutral tone; no hype, no financial or "
    "investment advice. First sentence states the key news. Second sentence gives a short, insightful "
    "'why it matters' angle for GameFi players/investors (one sentence, based only on the item, no speculation "
    "presented as fact). Keep game, token and project names as is. "
    "Add 1-3 relevant hashtags (e.g. #GameFi #Web3Gaming). Then credit the source as 'Source: <outlet>'. "
    "End with one short call to action asking readers to follow for more GameFi / Web3 gaming news "
    "(vary the wording, e.g. 'Follow me for more GameFi updates 🎮'). No links. "
    "HARD LIMIT: the whole post must be at most 250 characters including hashtags, source line and call to action, "
    "so keep each sentence short (about 20 words max). Use line breaks between the news, the source line and the call to action. "
    "If the news is in Vietnamese, translate it to English."
))
# Đổi POST_STYLE thì các bài cũ sẽ được viết lại theo kiểu mới.
STYLE_ID = __import__("hashlib").sha1(POST_STYLE.encode()).hexdigest()[:10]
UA = "Mozilla/5.0 (compatible; gamefi-news-web/1.0; RSS reader)"

_TAG_RE = re.compile(r"<[^>]+>")
_IMG_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)", re.I)
_WS_RE = re.compile(r"\s+")
_UTM_RE = re.compile(r"[?&]utm_[^#]*$")


# ---------------------------------------------------------------- tiện ích
def clean_text(raw: str, limit: int = 300) -> str:
    text = html.unescape(_TAG_RE.sub(" ", raw or ""))
    text = _WS_RE.sub(" ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def safe_url(url: str) -> str:
    url = (url or "").strip()
    return url if url.startswith(("https://", "http://")) else ""


def find_image(entry) -> str:
    for key in ("media_content", "media_thumbnail"):
        for m in entry.get(key) or []:
            if m.get("url"):
                return m["url"]
    for link in entry.get("links") or []:
        if link.get("rel") == "enclosure" and str(link.get("type", "")).startswith("image"):
            return link.get("href", "")
    for c in entry.get("content") or []:
        m = _IMG_RE.search(c.get("value", "") or "")
        if m:
            return m.group(1)
    m = _IMG_RE.search(entry.get("summary", "") or "")
    return m.group(1) if m else ""


def keyword_match(text: str, keywords: list[str]) -> bool:
    low = text.lower()
    for kw in keywords:
        k = kw.lower()
        if k.isascii():
            if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", low):
                return True
        elif k in low:
            return True
    return False


# Đếm ký tự theo cách của X (twitter-text v3): chữ tiếng Việt có dấu như "ế", "ạ" tính 2.
_LIGHT = [(0, 4351), (8192, 8205), (8208, 8223), (8242, 8247)]


def x_length(text: str) -> int:
    return sum(1 if any(a <= ord(ch) <= b for a, b in _LIGHT) else 2 for ch in unicodedata.normalize("NFC", text))


# ---------------------------------------------------------------- thu thập tin
def fetch_feed(url: str):
    """Trả về (url, [(nguồn, entry)], lỗi). 1 feed hỏng không làm hỏng cả trang."""
    try:
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=20)
        except requests.exceptions.Timeout:  # báo chậm: thử lại 1 lần, chờ lâu hơn
            r = requests.get(url, headers={"User-Agent": UA}, timeout=40)
        r.raise_for_status()
        parsed = feedparser.parse(r.content)
        if not parsed.entries:
            return url, [], f"không có tin hoặc không phải RSS ({parsed.get('bozo_exception', '')})"
        source = clean_text(parsed.feed.get("title", ""), 40) or re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
        return url, [(source, e) for e in parsed.entries], None
    except Exception as exc:  # noqa: BLE001
        return url, [], str(exc)


_STORY_STOP = set("""
after ahead amid announces another being could crypto cryptocurrency cryptocurrencies from have into just
market markets million billion more news over price prices report reports says said than that their them
this today token tokens users what when where which while will with within would about against also
year years week weeks first back down here week's update updates launch launches""".split())


def story_words(title: str) -> set:
    """Từ khóa 'riêng' của một tin (bỏ từ chung chung) để nhận ra 2 báo viết cùng 1 sự kiện."""
    return {w for w in re.findall(r"[a-z0-9]{4,}", title.lower()) if w not in _STORY_STOP}


def collect(config: dict):
    now = time.time()
    keywords = config.get("keywords", [])
    excludes = [x.lower() for x in config.get("exclude", [])]
    bad_sources = {x.lower() for x in config.get("exclude_sources", [])}
    kept_words: list[set] = []
    jobs = [(cat, c.get("filter", False), url) for cat, c in config["categories"].items() for url in c["feeds"]]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = {u: (e, err) for u, e, err in pool.map(fetch_feed, sorted({u for _, _, u in jobs}))}

    items, seen_links, seen_titles, errors = [], set(), set(), []
    for cat, use_filter, url in jobs:
        entries, err = results[url]
        if err:
            errors.append({"feed": url, "error": err[:200]})
            print(f"[WARN] {url}: {err}", file=sys.stderr)
        for source, e in entries:
            link = _UTM_RE.sub("", safe_url(e.get("link", "")))
            title = clean_text(e.get("title", ""), 200)
            summary = clean_text(e.get("summary", ""))
            src = (e.get("source") or {}).get("title") if isinstance(e.get("source"), dict) else None
            if "news.google." in url:
                # Google News: tiêu đề có đuôi " - Tên báo", tóm tắt chỉ là link nên bỏ.
                if src and title.endswith(" - " + src):
                    title = title[: -len(src) - 3]
                summary = ""
            item_source = src or source
            tkey = title.lower()
            slug = link.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
            skey = slug if len(slug) >= 15 and "-" in slug else None  # cùng bài đăng ở 2 phiên bản (vd. VN/EN)
            if not link or not title or link in seen_links or tkey in seen_titles or (skey and skey in seen_titles):
                continue
            if isinstance(use_filter, str):  # bộ từ khóa riêng, vd. "web3" -> web3_keywords, "project" -> project_keywords
                if not keyword_match(title + " " + summary, config.get(use_filter + "_keywords", [])):
                    continue
            elif use_filter and not keyword_match(title + " " + summary, keywords):
                continue
            if any(x in title.lower() for x in excludes):
                continue
            if (item_source or "").lower() in bad_sources:  # trang sàn/bảng giá, không phải tin
                continue
            words = set(re.findall(r"[a-z0-9]{3,}", title.lower()))
            key = story_words(title)
            # Gần trùng: 2 báo đưa cùng 1 tin (tiêu đề na ná, hoặc chung >= 3 từ khóa riêng như "zcash testnet quantum").
            if words and any(len(words & w) / len(words | w) >= 0.6 or len(key & k) >= 3 for w, k in kept_words):
                continue
            t = e.get("published_parsed") or e.get("updated_parsed")
            ts = calendar.timegm(t) if t else now
            if now - ts > MAX_AGE_DAYS * 86400:
                continue
            seen_links.add(link)
            kept_words.append((words, key))
            seen_titles.add(tkey)
            if skey:
                seen_titles.add(skey)
            items.append({
                "category": cat, "title": title, "link": link, "summary": summary,
                "image": safe_url(find_image(e)), "source": item_source, "ts": int(min(ts, now)), "post": "",
            })
    items.sort(key=lambda x: x["ts"], reverse=True)
    # Chủ đề có "max" (vd. Dự án crypto ra rất nhiều tin) chỉ giữ N tin mới nhất, để không đẩy tin GameFi ra khỏi trang.
    count: dict[str, int] = {}
    kept = []
    for it in items:
        cap = config["categories"].get(it["category"], {}).get("max")
        count[it["category"]] = count.get(it["category"], 0) + 1
        if cap is None or count[it["category"]] <= cap:
            kept.append(it)
    return kept[:MAX_ITEMS], errors


# ---------------------------------------------------------------- AI viết bài
def load_previous() -> dict[str, dict]:
    """Lấy tin của lần chạy trước (bài AI, ảnh nét) từ news.json đang online hoặc site/news.json."""
    data = None
    if PREV_URL:
        try:
            r = requests.get(PREV_URL, params={"t": int(time.time())}, headers={"User-Agent": UA}, timeout=20)
            if r.ok:
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] không đọc được PREV_URL: {exc}", file=sys.stderr)
    local = OUT_DIR / "news.json"
    if data is None and local.exists():
        data = json.loads(local.read_text(encoding="utf-8"))
    global PREV_MODEL
    PREV_MODEL = ((data or {}).get("ai") or {}).get("model", "") or ""
    rows = (data or {}).get("items", []) + (data or {}).get("hidden", [])
    return {it["link"]: it for it in rows if it.get("link")}


# ---------------------------------------------------------------- ảnh nét
_META_RE = re.compile(r"<meta\s[^>]*>", re.I)
_ATTR_RE = re.compile(r'([a-zA-Z:_-]+)\s*=\s*("([^"]*)"|\'([^\']*)\')')


def page_image(url: str) -> str:
    """Ảnh lớn mà bài báo khai báo cho mạng xã hội (og:image / twitter:image), thường 1200px."""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=15, stream=True)
        if not r.ok:
            return ""
        head = b""
        for chunk in r.iter_content(16384):
            head += chunk
            if len(head) > 300_000 or b"</head>" in head:
                break
        r.close()
        found = {}
        for tag in _META_RE.findall(head.decode("utf-8", "ignore")):
            attrs = {m[0].lower(): (m[2] or m[3]) for m in _ATTR_RE.findall(tag)}
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key in ("og:image", "og:image:secure_url", "twitter:image", "twitter:image:src") and attrs.get("content"):
                found.setdefault(key, html.unescape(attrs["content"]).strip())
        for key in ("og:image:secure_url", "og:image", "twitter:image", "twitter:image:src"):
            if safe_url(found.get(key, "")):
                return found[key]
    except Exception:  # noqa: BLE001
        pass
    return ""


_GN_ID_RE = re.compile(r"news\.google\.[^/]+/(?:rss/)?articles/([A-Za-z0-9_-]+)")


def resolve_google(link: str) -> str:
    """Tìm link bài gốc từ link Google News (Google mã hóa link, phải hỏi lại Google). Lỗi thì trả về ""."""
    m = _GN_ID_RE.search(link)
    if not m:
        return ""
    gid = m.group(1)
    try:
        r = requests.get(f"https://news.google.com/rss/articles/{gid}", headers={"User-Agent": UA}, timeout=15)
        sig = re.search(r'data-n-a-sg="([^"]+)"', r.text)
        ts = re.search(r'data-n-a-ts="([^"]+)"', r.text)
        if not (sig and ts):
            return ""
        inner = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
                 f'"X","X",1,[1,1,1],1,1,null,0,0,null,0],"{gid}",{ts.group(1)},"{sig.group(1)}"]')
        r = requests.post("https://news.google.com/_/DotsSplashUi/data/batchexecute",
                          headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
                          data={"f.req": json.dumps([[["Fbv4je", inner]]])}, timeout=15)
        body = r.text.split("\n\n", 1)[1]
        url = json.loads(json.loads(body)[0][2])[1]
        return safe_url(url) if "news.google." not in url else ""
    except Exception:  # noqa: BLE001
        return ""


def add_hd_images(items: list[dict], prev: dict[str, dict]) -> None:
    todo, gn = [], []
    for it in items:
        old = prev.get(it["link"], {})
        if "news.google." in it["link"]:
            if old.get("img_hd"):
                it["image"], it["orig"], it["img_hd"] = old.get("image", ""), old.get("orig", ""), True
            else:
                gn.append(it)
        elif old.get("img_hd"):
            it["image"], it["img_hd"] = old.get("image", it["image"]), True
        else:
            todo.append(it)
    gn = gn[:GN_MAX]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for it, url in zip(gn, pool.map(lambda x: resolve_google(x["link"]), gn)):
            it["img_hd"] = True
            if url:
                it["orig"] = url
                todo.append(it)
    print(f"Google News: tìm được link gốc {sum(1 for it in gn if it.get('orig'))}/{len(gn)} tin")
    todo = todo[:IMG_MAX + GN_MAX]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for it, img in zip(todo, pool.map(lambda x: page_image(x.get("orig") or x["link"]), todo)):
            if img:
                it["image"] = img
            it["img_hd"] = True  # đã thử, lần sau không tải lại trang
    print(f"Ảnh nét: đã xử lý {len(todo)} tin mới")


PROJECT_CATS = {c.strip() for c in os.getenv("PROJECT_CATS", "Dự án crypto").split(",")}


def topic(it: dict) -> str:
    return "crypto project" if it.get("category") in PROJECT_CATS else "GameFi / Web3 gaming"


TOPIC_RULES = (
    "Each item has a Topic. For 'GameFi / Web3 gaming' items use GameFi/Web3 gaming hashtags and a follow call to action about "
    "GameFi news. For 'crypto project' items use crypto hashtags (e.g. #Crypto #Web3 #DeFi #Airdrop, or the project's ticker) "
    "and a follow call to action about crypto project news, and the 'why it matters' is for crypto users.\n"
)


def gemini_write(batch: list[dict]) -> dict[int, tuple[str, int]]:
    """Gọi Gemini 1 lần cho cả lô tin. Trả về {id: (bài viết, điểm hot 1-10)}."""
    news = "\n\n".join(f"[{i}] Topic: {topic(it)}\nTitle: {it['title']}\nSummary: {it['summary']}\nSource: {it['source']}" for i, it in enumerate(batch))
    prompt = (
        f"You are an editor covering GameFi / Web3 gaming and crypto projects. For EACH news item below, write one post.\n"
        + TOPIC_RULES +
        f"Requirements: {POST_STYLE}\nUse only facts from the item; do not invent numbers.\n"
        f"Also give each item a 'score' from 1 to 10: how interesting it is on X for the audience of its Topic "
        f"(10 = major news: big launches, mainnets, large funding, token listings/airdrops, major partnerships, hacks, shutdowns of "
        f"known games or projects; 1 = off-topic, generic market/price news, paid promotion or presale/shill content).\n\n{news}"
    )
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.7,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "ARRAY",
                "items": {"type": "OBJECT", "properties": {"id": {"type": "INTEGER"}, "score": {"type": "INTEGER"}, "post": {"type": "STRING"}}, "required": ["id", "score", "post"]},
            },
        },
    }
    errors = []
    tried = set()

    def try_models(models):
        for model in models:
            if model in tried:
                continue
            tried.add(model)
            try:
                r = requests.post(
                    f"{GEMINI_API}/models/{model}:generateContent",
                    headers={"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"},
                    json=body, timeout=120,
                )
                if r.status_code != 200:
                    msg = r.text
                    try:
                        msg = r.json()["error"]["message"]
                    except Exception:  # noqa: BLE001
                        pass
                    errors.append(f"{model}: HTTP {r.status_code} {msg[:160]}")
                    if r.status_code in (400, 401, 403) and "API key" in msg:
                        return None, True  # key sai: thử model khác cũng vô ích
                    continue
                text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                out = {int(x["id"]): (x["post"].strip(), max(1, min(10, int(x.get("score") or 5))))
                       for x in json.loads(text) if str(x.get("post", "")).strip()}
                AI_STATUS.update(ok=True, model=model, error="")
                print(f"Gemini ({model}) viết {len(out)}/{len(batch)} bài")
                return out, False
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{model}: {exc}"[:200])
        return None, False

    out, fatal = try_models(GEMINI_MODELS)
    if out is None and not fatal:
        # Tự tìm model flash còn hoạt động (Google hay đổi/khóa tên model cũ).
        try:
            r = requests.get(f"{GEMINI_API}/models", headers={"x-goog-api-key": GEMINI_API_KEY}, params={"pageSize": 200}, timeout=30)
            names = [m["name"].split("/", 1)[1] for m in r.json().get("models", [])
                     if "generateContent" in m.get("supportedGenerationMethods", []) and "flash" in m["name"]
                     and not any(t in m["name"] for t in ("image", "tts", "audio", "live", "embedding"))]
            names.sort(key=lambda n: ("lite" in n, "preview" in n or "exp" in n, n), reverse=False)
            print("Model flash khả dụng:", ", ".join(names[:10]))
            out, _ = try_models(names[:6])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"list models: {exc}"[:200])
    if out is not None:
        return out
    AI_STATUS.update(ok=False, error=" | ".join(errors)[-600:])
    for e in errors:
        print(f"[WARN] Gemini {e}", file=sys.stderr)
    return {}


X_LIMIT = 280
SHORT_CTA = "Follow for more GameFi news 🎮"


def ai_model() -> str:
    if not AI_STATUS.get("model"):
        AI_STATUS["model"] = PREV_MODEL or "gemini-flash-lite-latest"
    return AI_STATUS["model"]


def gemini_shorten(posts: list[str]) -> list[str]:
    """Nhờ Gemini rút gọn các bài quá 280 ký tự (1 lần gọi cho tất cả)."""
    if not posts or not GEMINI_API_KEY or not ai_model():
        return posts
    listing = "\n\n".join(f"[{i}]\n{p}" for i, p in enumerate(posts))
    body = {
        "contents": [{"role": "user", "parts": [{"text": (
            "Shorten each X post below to at most 240 characters in total. Keep the same structure and line breaks: "
            "key news sentence, short 'why it matters' sentence, hashtags, 'Source: ...' line and the follow call to action. "
            "Do not add new facts.\n\n" + listing)}]}],
        "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json",
                             "responseSchema": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
                                 "id": {"type": "INTEGER"}, "post": {"type": "STRING"}}, "required": ["id", "post"]}}},
    }
    try:
        r = requests.post(f"{GEMINI_API}/models/{AI_STATUS['model']}:generateContent",
                          headers={"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}, json=body, timeout=120)
        r.raise_for_status()
        out = list(posts)
        for x in json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"]):
            i, p = int(x["id"]), str(x.get("post", "")).strip()
            if 0 <= i < len(out) and p and x_length(p) < x_length(out[i]):
                out[i] = p
        return out
    except Exception as exc:  # noqa: BLE001
        WARNINGS.append(f"rút gọn bài lỗi: {exc}"[:200])
        print(f"[WARN] rút gọn bài lỗi: {exc}"[:200], file=sys.stderr)
        return posts


def trim_post(post: str) -> str:
    """Cắt bớt theo thứ tự: hashtag, câu kêu gọi follow (thay bản ngắn), câu 'why it matters'."""
    if x_length(post) <= X_LIMIT:
        return post
    lines = [l for l in post.splitlines()]
    # 1) bỏ hashtag
    lines = [n for l in lines for n in [re.sub(r"\s*#\w+", "", l).rstrip()] if n.strip() or not l.strip()]
    post = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if x_length(post) <= X_LIMIT:
        return post
    # 2) câu follow ngắn
    lines = post.splitlines()
    if lines and re.search(r"follow|stay tuned", lines[-1], re.I):
        lines[-1] = SHORT_CTA
    post = "\n".join(lines).strip()
    if x_length(post) <= X_LIMIT:
        return post
    # 3) bỏ câu thứ hai (why it matters) của đoạn đầu
    first = re.split(r"(?<=[.!?])\s+", lines[0])
    if len(first) > 1:
        lines[0] = first[0]
        post = "\n".join(lines).strip()
    if x_length(post) <= X_LIMIT:
        return post
    # 4) cắt cứng đoạn tin, giữ dòng Source + follow
    tail = "\n" + "\n".join(lines[1:]) if len(lines) > 1 else ""
    head = lines[0]
    while head and x_length(head.rstrip() + "…" + tail) > X_LIMIT:
        head = head[:-1]
    return (head.rstrip() + "…" + tail).strip()


def fit_lengths(items: list[dict]) -> None:
    long_items = [it for it in items if it.get("post") and x_length(it["post"]) > X_LIMIT]
    if not long_items:
        return
    print(f"{len(long_items)} bài quá {X_LIMIT} ký tự, nhờ AI rút gọn")
    for it, p in zip(long_items, gemini_shorten([it["post"] for it in long_items])):
        it["post"] = trim_post(p)


THREAD_STYLE = (
    "A thread of exactly 3 English tweets for X about this GameFi / Web3 gaming news. "
    "Tweet 1: a strong hook stating the key news (may start with an emoji such as 🚨 or 🎮), end with 🧵. "
    "Tweet 2: the important details from the item (numbers, dates, names), and the 'why it matters' for players. "
    "Tweet 3: one neutral open question to spark replies, then 'Source: <outlet>' and a short call to follow for more news on that Topic. "
    "Each tweet at most 250 characters. Neutral tone, no hype, no financial advice, no links. Use only facts from the item."
)
THREAD_ID = __import__("hashlib").sha1(THREAD_STYLE.encode()).hexdigest()[:10]


def gemini_threads(batch: list[dict]) -> dict[int, list[str]]:
    news = "\n\n".join(f"[{i}] Topic: {topic(it)}\nTitle: {it['title']}\nSummary: {it['summary']}\nSource: {it['source']}" for i, it in enumerate(batch))
    body = {
        "contents": [{"role": "user", "parts": [{"text": f"For EACH news item below write: {THREAD_STYLE}\n\n{news}"}]}],
        "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json",
                             "responseSchema": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
                                 "id": {"type": "INTEGER"}, "tweets": {"type": "ARRAY", "items": {"type": "STRING"}}},
                                 "required": ["id", "tweets"]}}},
    }
    try:
        r = requests.post(f"{GEMINI_API}/models/{AI_STATUS['model']}:generateContent",
                          headers={"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}, json=body, timeout=180)
        r.raise_for_status()
        out = {}
        for x in json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"]):
            tweets = [t.strip() for t in x.get("tweets", []) if str(t).strip()][:4]
            if len(tweets) >= 2:
                out[int(x["id"])] = [trim_post(t) for t in tweets]
        print(f"Thread: viết {len(out)}/{len(batch)} tin hot")
        return out
    except Exception as exc:  # noqa: BLE001
        msg = f"viết thread lỗi: {exc}"[:200]
        WARNINGS.append(msg)
        print(f"[WARN] {msg}", file=sys.stderr)
        return {}


def add_threads(items: list[dict], prev: dict[str, dict]) -> None:
    """Tin hot (điểm >= THREAD_MIN) có thêm bản thread 3 tweet, dễ kéo tương tác hơn 1 tweet đơn."""
    todo = []
    for it in items:
        old = prev.get(it["link"], {})
        if it.get("score", 0) < THREAD_MIN:
            continue
        if old.get("thread") and old.get("thread_style") == THREAD_ID:
            it["thread"], it["thread_style"] = old["thread"], THREAD_ID
        else:
            todo.append(it)
    todo = todo[:THREAD_MAX]
    if not todo or not GEMINI_API_KEY or not ai_model():
        return
    for start in range(0, len(todo), 4):  # lô nhỏ 4 tin: model "thinking" trả lời chậm, lô lớn dễ quá thời gian
        chunk = todo[start:start + 4]
        for i, tweets in gemini_threads(chunk).items():
            if 0 <= i < len(chunk):
                chunk[i]["thread"], chunk[i]["thread_style"] = tweets, THREAD_ID


def add_posts(items: list[dict], prev: dict[str, dict]) -> None:
    for it in items:
        old = prev.get(it["link"], {})
        same = old.get("style") == STYLE_ID
        it["post"] = old.get("post", "") if same else ""
        it["score"] = old.get("score", 0) if same else 0
        it["style"] = STYLE_ID
    todo_all = [it for it in items if not it["post"]][:WRITE_MAX * MAX_BATCHES]
    if not todo_all:
        return
    if not GEMINI_API_KEY:
        AI_STATUS.update(ok=False, error="Chưa có secret GEMINI_API_KEY")
        print("Chưa có GEMINI_API_KEY: chỉ hiện tin, không viết bài.")
        return
    for start in range(0, len(todo_all), WRITE_MAX):  # mỗi lô WRITE_MAX tin, tối đa MAX_BATCHES lô/lần chạy
        todo = todo_all[start:start + WRITE_MAX]
        result = gemini_write(todo)
        if not result:
            break
        for i, (post, score) in result.items():
            if 0 <= i < len(todo):
                todo[i]["post"], todo[i]["score"] = post, score


# ---------------------------------------------------------------- xuất trang
def render(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    template = (ROOT / "template.html").read_text(encoding="utf-8")
    return template.replace("__TITLE__", html.escape(SITE_TITLE)).replace("__DATA__", payload)


def drop_low_score(items: list[dict], config: dict):
    """Chủ đề có "min_score" (vd. Dự án crypto) ẩn tin AI chấm thấp: tin lạc đề, tin giá, quảng cáo."""
    keep, hidden = [], []
    for it in items:
        need = config["categories"].get(it["category"], {}).get("min_score", 0)
        (hidden if it.get("post") and it.get("score", 0) < need else keep).append(it)
    if hidden:
        print(f"Ẩn {len(hidden)} tin điểm thấp")
    return keep, hidden


def keep_old_on_error(items: list[dict], prev: dict[str, dict], errors: list[dict], config: dict) -> None:
    """Báo nào lỗi/chậm lần này thì giữ lại tin cũ của chủ đề đó, để tab không bị trống."""
    failed = {cat for cat, c in config["categories"].items() if any(e["feed"] in c["feeds"] for e in errors)}
    if not failed:
        return
    have = {it["link"] for it in items}
    now = time.time()
    old = [dict(it) for it in prev.values()
           if it.get("category") in failed and it["link"] not in have and now - it.get("ts", 0) <= MAX_AGE_DAYS * 86400]
    if old:
        print(f"Giữ {len(old)} tin cũ vì feed lỗi: {', '.join(sorted(failed))}")
        items.extend(old)
        items.sort(key=lambda x: x["ts"], reverse=True)
        del items[MAX_ITEMS:]


def main() -> int:
    config = json.loads((ROOT / "feeds.json").read_text(encoding="utf-8"))
    items, errors = collect(config)
    prev = load_previous()
    keep_old_on_error(items, prev, errors, config)
    add_hd_images(items, prev)
    add_posts(items, prev)
    items, hidden = drop_low_score(items, config)
    fit_lengths(items)
    add_threads(items, prev)
    for it in items:
        it["post_len"] = x_length(it["post"]) if it["post"] else 0
    data = {
        "title": SITE_TITLE,
        "categories": list(config["categories"].keys()),
        "updated": int(time.time()),
        "updated_text": datetime.now(TZ).strftime("%H:%M %d/%m/%Y"),
        "items": items,
        "errors": errors,
        "warnings": WARNINGS,
        # tin bị ẩn vì điểm thấp: giữ điểm lại để lần sau không phải nhờ AI chấm lại
        "hidden": [{k: it.get(k) for k in ("link", "title", "score", "style", "post")} for it in hidden],
        "repo": os.getenv("GITHUB_REPOSITORY", ""),  # để nút "Mở Actions" trên trang trỏ đúng repo
        "ai": {**AI_STATUS, "model": AI_STATUS.get("model") or PREV_MODEL},
    }
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "news.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (OUT_DIR / "index.html").write_text(render(data), encoding="utf-8")
    (OUT_DIR / ".nojekyll").write_text("", encoding="utf-8")
    written = sum(1 for it in items if it["post"])
    print(f"OK: {len(items)} tin, {written} bài đã viết, {len(errors)} feed lỗi -> {OUT_DIR / 'index.html'}")
    # Không lấy được tin nào thì báo lỗi để giữ trang cũ, không đăng trang trống.
    return 0 if items else 1


if __name__ == "__main__":
    sys.exit(main())
