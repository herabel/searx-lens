#!/usr/bin/env python3
"""Universal local search frontend & domain-ranking proxy over SearXNG + optional Kiwix/LLM."""

import concurrent.futures
import html as html_lib
import http.server
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

PORT = int(os.environ.get("SEARCH_PORT", "8889"))
SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://127.0.0.1:8888").rstrip("/")
DEFAULT_KIWIX_URL = os.environ.get("KIWIX_URL", "").rstrip("/")
DEFAULT_LLM_URL = os.environ.get("LLM_URL", "http://127.0.0.1:8086").rstrip("/")
DEFAULT_LLM_MODEL = os.environ.get("LLM_MODEL", "").strip()
DEFAULT_LLM_API_KEY = os.environ.get("LLM_API_KEY", "").strip()
CONFIG_DIR = os.path.expanduser(os.environ.get("SEARCH_CONFIG_DIR", "~/.config/local-search"))
RULES_FILE = os.path.join(CONFIG_DIR, "rules.json")
PREFS_FILE = os.path.join(CONFIG_DIR, "prefs.json")
STATIC_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_BANGS = {
    "w": ("Wikipedia (EN)", "https://en.wikipedia.org/w/index.php?search={q}"),
    "wr": ("Wikipedia (RU)", "https://ru.wikipedia.org/w/index.php?search={q}"),
    "yt": ("YouTube", "https://www.youtube.com/results?search_query={q}"),
    "gh": ("GitHub", "https://github.com/search?q={q}&type=repositories"),
    "rd": ("Reddit", "https://www.reddit.com/search/?q={q}"),
    "hn": ("Hacker News", "https://hn.algolia.com/?q={q}"),
    "so": ("StackOverflow", "https://stackoverflow.com/search?q={q}"),
    "arch": ("ArchWiki", "https://wiki.archlinux.org/index.php?search={q}"),
    "rs": ("docs.rs", "https://docs.rs/releases/search?query={q}"),
    "cr": ("crates.io", "https://crates.io/search?q={q}"),
    "kx": ("Kiwix", f"{DEFAULT_KIWIX_URL}/search?pattern={{q}}"),
    "tr": ("Translate", "https://translate.google.com/?sl=auto&tl=en&text={q}"),
    "osm": ("OpenStreetMap", "https://www.openstreetmap.org/search?query={q}"),
}

DEFAULT_LENSES = {
    "all": {"label": "All", "suffix": "", "categories": "general"},
    "forums": {
        "label": "Forums",
        "suffix": " (site:reddit.com OR site:news.ycombinator.com OR site:stackoverflow.com OR site:lobste.rs)",
        "categories": "general",
    },
    "code": {"label": "Code & Docs", "suffix": "", "categories": "it"},
    "news": {"label": "News", "suffix": "", "categories": "news"},
    "images": {"label": "Images", "suffix": "", "categories": "images"},
    "videos": {"label": "Videos", "suffix": "", "categories": "videos"},
    "science": {"label": "Science", "suffix": "", "categories": "science"},
}

DEFAULT_RULES = {"boost": [], "lower": [], "block": []}


def load_json(path: str, default: dict) -> dict:
    if not os.path.exists(path):
        return dict(default)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return dict(default)


def save_json(path: str, data: dict, mode: int | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    if mode is not None:
        os.chmod(path, mode)


def _keyring_get() -> str:
    if not shutil.which("secret-tool"):
        return ""
    try:
        p = subprocess.run(
            ["secret-tool", "lookup", "service", "searx-lens", "key", "llm_api_key"],
            capture_output=True, text=True, timeout=1.0,
        )
        return p.stdout.strip() if p.returncode == 0 else ""
    except Exception:
        return ""


def _keyring_set(val: str) -> bool:
    if not shutil.which("secret-tool"):
        return False
    try:
        if val:
            p = subprocess.run(
                ["secret-tool", "store", "--label=searx-lens LLM API key", "service", "searx-lens", "key", "llm_api_key"],
                input=val, text=True, capture_output=True, timeout=1.5,
            )
        else:
            p = subprocess.run(
                ["secret-tool", "clear", "service", "searx-lens", "key", "llm_api_key"],
                capture_output=True, timeout=1.5,
            )
        return p.returncode == 0
    except Exception:
        return False


def get_llm_api_key(prefs: dict) -> str:
    return DEFAULT_LLM_API_KEY or _keyring_get() or (prefs.get("llm_api_key") or "")


def load_rules() -> dict:
    data = load_json(RULES_FILE, DEFAULT_RULES)
    for k in ("boost", "lower", "block"):
        data.setdefault(k, [])
    return data


def load_prefs() -> dict:
    data = load_json(
        PREFS_FILE,
        {
            "llm_url": DEFAULT_LLM_URL,
            "llm_model": DEFAULT_LLM_MODEL,
            "llm_api_key": DEFAULT_LLM_API_KEY,
            "kiwix_url": DEFAULT_KIWIX_URL,
            "custom_bangs": {},
            "custom_lenses": {},
        },
    )
    data.setdefault("llm_url", DEFAULT_LLM_URL)
    data.setdefault("llm_model", DEFAULT_LLM_MODEL)
    data.setdefault("llm_api_key", DEFAULT_LLM_API_KEY)
    data.setdefault("kiwix_url", DEFAULT_KIWIX_URL)
    data.setdefault("custom_bangs", {})
    data.setdefault("custom_lenses", {})
    return data


def get_bangs(prefs: dict | None = None) -> dict[str, tuple[str, str]]:
    p = prefs or load_prefs()
    merged = dict(DEFAULT_BANGS)
    kx = (p.get("kiwix_url") or "").strip().rstrip("/")
    if kx:
        merged["kx"] = ("Kiwix", f"{kx}/search?pattern={{q}}")
    else:
        merged.pop("kx", None)
    for k, v in (p.get("custom_bangs") or {}).items():
        if isinstance(v, list) and len(v) == 2 and v[1]:
            merged[k.lower()] = (str(v[0] or k), str(v[1]))
    return merged


def get_lenses(prefs: dict | None = None) -> dict[str, dict]:
    p = prefs or load_prefs()
    merged = {k: dict(v) for k, v in DEFAULT_LENSES.items()}
    for k, v in (p.get("custom_lenses") or {}).items():
        if isinstance(v, dict) and v.get("label"):
            merged[k.lower()] = {
                "label": str(v["label"]),
                "categories": str(v.get("categories") or "general"),
                "suffix": (" " + str(v.get("suffix") or "").strip()) if v.get("suffix") else "",
            }
    return merged


def llm_endpoint(llm_url: str, path: str) -> str:
    base = (llm_url or "").strip().rstrip("/")
    if base.endswith("/v1"):
        return f"{base}{path}"
    return f"{base}/v1{path}"


def llm_headers(api_key: str = "") -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def check_llm(llm_url: str, api_key: str = "") -> bool:
    if not llm_url:
        return False
    try:
        req = urllib.request.Request(llm_endpoint(llm_url, "/models"), headers=llm_headers(api_key))
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            resp.read(256)
        return True
    except Exception:
        return False


def domain_of(url: str) -> str:
    host = urllib.parse.urlparse(url).hostname or ""
    return host.lower().removeprefix("www.")


def breadcrumb_of(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    path = urllib.parse.unquote(parsed.path or "").strip("/")
    if not path:
        return ""
    parts = [p for p in path.split("/") if p][:3]
    crumb = " › ".join(parts)
    if len(crumb) > 52:
        crumb = crumb[:51] + "…"
    return crumb


def match_rule(host: str, domains: list[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def is_safe_public_url(url: str) -> bool:
    try:
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return False
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except Exception:
        return False


def fetch_page_text(url: str, max_chars: int = 2200) -> str:
    if not is_safe_public_url(url):
        return ""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) LocalSearch/1.1",
                "Accept": "text/html, text/plain;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "html" not in ctype and "text/plain" not in ctype:
                return ""
            raw = resp.read(140_000).decode("utf-8", "ignore")
        raw = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", raw)
        text = html_lib.unescape(re.sub(r"<[^>]+>", " ", raw))
        text = re.sub(r"\s+", " ", text).strip()
        return text[:max_chars]
    except Exception:
        return ""


def query_searxng(
    q: str,
    lens_id: str,
    lenses: dict[str, dict],
    time_range: str = "",
    lang: str = "",
    page: int = 1,
    safesearch: str = "0",
) -> tuple[dict, str]:
    lens = lenses.get(lens_id, lenses["all"])
    full_q = q + lens.get("suffix", "")
    params = {
        "q": full_q,
        "format": "json",
        "categories": lens.get("categories", "general"),
        "pageno": max(1, page),
    }
    if time_range in ("day", "week", "month", "year"):
        params["time_range"] = time_range
    if lang and lang != "all":
        params["language"] = lang
    if safesearch in ("0", "1", "2"):
        params["safesearch"] = safesearch
    url = f"{SEARXNG_URL}/search?{urllib.parse.urlencode(params)}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "LocalSearch/1.1"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data, ""
    except Exception as e:
        return {}, f"SearXNG unavailable ({SEARXNG_URL}): {e}"


def query_suggest(q: str) -> list[str]:
    if not q or len(q) < 2:
        return []
    url = f"{SEARXNG_URL}/autocompleter?{urllib.parse.urlencode({'q': q})}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "LocalSearch/1.1"})
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, list) and len(data) >= 2 and isinstance(data[1], list):
            return [str(x) for x in data[1][:7] if x]
        return []
    except Exception:
        return []


_KIWIX_CACHE: dict[str, tuple[float, list[str]]] = {}


def _kiwix_books(base: str) -> list[str]:
    now = time.monotonic()
    cached = _KIWIX_CACHE.get(base)
    if cached and now - cached[0] < 300:
        return cached[1]
    try:
        with urllib.request.urlopen(f"{base}/catalog/v2/entries?count=100", timeout=2.5) as resp:
            xml = resp.read().decode("utf-8", "ignore")
        books = list(dict.fromkeys(re.findall(r'href="/content/([^"/]+)"', xml)))
        _KIWIX_CACHE[base] = (now, books)
        return books
    except Exception:
        return []


def _kiwix_search_one(base: str, q: str, book: str | None) -> list[dict]:
    params = {"pattern": q, "pageLength": "3" if book else "6"}
    if book:
        params["content"] = book
    url = f"{base}/search?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=2.5) as resp:
            raw_html = resp.read().decode("utf-8", "ignore")
        items = []
        for m in re.finditer(r'<a[^>]+href="(/content/[^"]+)"[^>]*>(.*?)</a>', raw_html, re.S):
            href = base + m.group(1)
            title = html_lib.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
            title = re.sub(r"\s+", " ", title)
            if title and not title.startswith("Next") and len(items) < 4:
                items.append({"title": title, "url": href})
        return items
    except Exception:
        return []


def query_kiwix(q: str, kiwix_url: str) -> list[dict]:
    if not kiwix_url:
        return []
    base = kiwix_url.rstrip("/")
    books = _kiwix_books(base)
    if not books:
        return _kiwix_search_one(base, q, None)

    words = [w.lower() for w in re.findall(r"[a-z0-9]{2,}", q.lower())]
    scored = []
    for idx, b in enumerate(books):
        bl = b.lower()
        score = sum(3 for w in words if w in bl)
        if any(k in bl for k in ("archlinux", "devhints", "mankier", "algomaster")):
            score += 1
        scored.append((-score, idx, b))
    scored.sort()
    targets = [b for _, _, b in scored[:5]]

    items = []
    seen = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        for res in ex.map(lambda b: _kiwix_search_one(base, q, b), targets):
            for it in res:
                if it["url"] not in seen:
                    seen.add(it["url"])
                    items.append(it)
                    if len(items) >= 6:
                        return items
    return items


def rank_results(results: list[dict], rules: dict) -> tuple[list[dict], int]:
    out = []
    blocked_count = 0
    for idx, r in enumerate(results):
        url = r.get("url", "")
        dom = domain_of(url)
        if match_rule(dom, rules["block"]):
            blocked_count += 1
            continue
        tier = 0
        if match_rule(dom, rules["boost"]):
            tier = 1
        elif match_rule(dom, rules["lower"]):
            tier = -1
        out.append({
            "title": r.get("title", url),
            "url": url,
            "domain": dom,
            "path": breadcrumb_of(url),
            "content": r.get("content", ""),
            "engines": r.get("engines", []),
            "publishedDate": r.get("publishedDate") or r.get("pubdate") or "",
            "author": r.get("author", ""),
            "length": r.get("length", ""),
            "views": r.get("views", ""),
            "resolution": r.get("resolution", ""),
            "img_src": r.get("img_src", ""),
            "thumbnail_src": r.get("thumbnail_src") or r.get("thumbnail") or "",
            "tier": tier,
            "_idx": idx,
        })
    out.sort(key=lambda x: (-x["tier"], x["_idx"]))
    for item in out:
        item.pop("_idx", None)
    return out, blocked_count


def build_chat_payload(
    q: str, results: list[dict], messages: list[dict] | None, deep: bool, stream: bool, model: str = ""
) -> tuple[dict, int]:
    pages_read = 0
    page_texts: dict[int, str] = {}
    if deep and results:
        top = results[:3]
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            futs = {ex.submit(fetch_page_text, r.get("url", "")): i for i, r in enumerate(top)}
            for f, i in futs.items():
                txt = f.result()
                if txt:
                    page_texts[i] = txt
                    pages_read += 1

    ctx_lines = []
    for i, r in enumerate(results[:8], 1):
        extra = f"\nPage excerpt: {page_texts[i - 1]}" if (i - 1) in page_texts else ""
        ctx_lines.append(f"[{i}] {r.get('title', '')} ({r.get('url', '')})\n{r.get('content', '')}{extra}")

    sys_msg = (
        "You are a concise, factual search assistant. Answer in the same language as the user, "
        "primarily using the provided search results. Cite sources inline as [1], [2], etc.\n\n"
        f"Search query: {q}\n\nSearch results:\n" + "\n\n".join(ctx_lines)
    )
    chat_msgs = [{"role": "system", "content": sys_msg}]
    if messages:
        for m in messages[-12:]:
            if m.get("role") in ("user", "assistant") and m.get("content"):
                chat_msgs.append({"role": m["role"], "content": str(m["content"])})
    else:
        chat_msgs.append({"role": "user", "content": q})

    payload = {
        "messages": chat_msgs,
        "temperature": 0.2,
        "max_tokens": 1100,
        "stream": stream,
    }
    if model:
        payload["model"] = model
    return payload, pages_read


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def send_json(self, obj: object, code: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_sse(self, obj: dict) -> None:
        chunk = f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")
        self.wfile.write(chunk)
        self.wfile.flush()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            with open(os.path.join(STATIC_DIR, "index.html"), "rb") as f:
                raw = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif parsed.path == "/opensearch.xml":
            xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">
  <ShortName>Search</ShortName>
  <Description>Local SearXNG Search</Description>
  <InputEncoding>UTF-8</InputEncoding>
  <Url type="text/html" template="http://127.0.0.1:{PORT}/?q={{searchTerms}}"/>
</OpenSearchDescription>'''.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/opensearchdescription+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(xml)))
            self.end_headers()
            self.wfile.write(xml)
        elif parsed.path == "/api/config":
            prefs = load_prefs()
            bangs = get_bangs(prefs)
            lenses = get_lenses(prefs)
            llm_url = prefs.get("llm_url") or DEFAULT_LLM_URL
            llm_key = get_llm_api_key(prefs)
            self.send_json({
                "lenses": {k: v["label"] for k, v in lenses.items()},
                "custom_lenses": prefs.get("custom_lenses", {}),
                "bangs": {k: v[0] for k, v in sorted(bangs.items())},
                "custom_bangs": prefs.get("custom_bangs", {}),
                "rules": load_rules(),
                "llm_url": llm_url,
                "llm_model": prefs.get("llm_model") or "",
                "llm_api_key_set": bool(llm_key),
                "kiwix_url": prefs.get("kiwix_url", DEFAULT_KIWIX_URL),
                "llm_available": check_llm(llm_url, llm_key),
            })
        elif parsed.path == "/api/suggest":
            qs = urllib.parse.parse_qs(parsed.query)
            q = (qs.get("q") or [""])[0].strip()
            self.send_json({"suggestions": query_suggest(q)})
        elif parsed.path == "/api/search":
            t0 = time.monotonic()
            qs = urllib.parse.parse_qs(parsed.query)
            q = (qs.get("q") or [""])[0].strip()
            lens = (qs.get("lens") or ["all"])[0]
            tr = (qs.get("time") or [""])[0]
            lang = (qs.get("lang") or [""])[0]
            safe = (qs.get("safe") or ["0"])[0]
            try:
                page = max(1, int((qs.get("page") or ["1"])[0]))
            except ValueError:
                page = 1

            prefs = load_prefs()
            bangs = get_bangs(prefs)
            lenses = get_lenses(prefs)

            bm = (
                re.match(r"^!([a-z0-9_-]+)\s+(.+)$", q, re.I)
                or re.match(r"^(.+?)\s+!([a-z0-9_-]+)$", q, re.I)
                or re.match(r"^!([a-z0-9_-]+)$", q, re.I)
            )
            if bm:
                if bm.lastindex == 1:
                    b_key, b_q = bm.group(1).lower(), ""
                else:
                    g1, g2 = bm.group(1), bm.group(2)
                    b_key, b_q = (g1.lower(), g2) if g1.lower() in bangs else (g2.lower(), g1)
                if b_key in bangs:
                    if b_key == "kx":
                        kx = (prefs.get("kiwix_url") or "").strip().rstrip("/")
                        if kx:
                            if not b_q:
                                target = kx + "/"
                            else:
                                books = _kiwix_books(kx)
                                words = [w.lower() for w in re.findall(r"[a-z0-9]{2,}", b_q.lower())]
                                best = max(books, key=lambda b: sum(1 for w in words if w in b.lower()), default="") if books else ""
                                target = f"{kx}/search?pattern={urllib.parse.quote(b_q)}" + (f"&content={urllib.parse.quote(best)}" if best else "")
                            self.send_json({"redirect": target})
                            return
                    self.send_json({"redirect": bangs[b_key][1].format(q=urllib.parse.quote(b_q))})
                    return

            if not q:
                self.send_json({
                    "results": [], "kiwix": [], "answers": [], "infoboxes": [],
                    "suggestions": [], "blocked_count": 0, "elapsed_ms": 0, "error": "",
                })
                return

            rules = load_rules()
            kiwix_url = (prefs.get("kiwix_url") or "").strip()
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                f_sx = ex.submit(query_searxng, q, lens, lenses, tr, lang, page, safe)
                f_kx = (
                    ex.submit(query_kiwix, q, kiwix_url)
                    if (kiwix_url and page == 1 and lens not in ("images", "videos", "news") and len(q) >= 3)
                    else None
                )
                sx_data, err = f_sx.result()
                kx_res = f_kx.result() if f_kx else []

            ranked, blocked_count = rank_results(sx_data.get("results", []), rules)
            self.send_json({
                "results": ranked,
                "blocked_count": blocked_count,
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
                "answers": sx_data.get("answers", []) if page == 1 else [],
                "infoboxes": sx_data.get("infoboxes", [])[:1] if page == 1 else [],
                "suggestions": sx_data.get("suggestions", [])[:8] if page == 1 else [],
                "kiwix": kx_res,
                "error": err,
                "rules": rules,
            })
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        ln = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}")
        if self.path == "/api/rules":
            action = body.get("action")
            domain = (body.get("domain") or "").strip().lower().removeprefix("www.")
            rules = load_rules()
            if action == "save_all":
                for k in ("boost", "lower", "block"):
                    rules[k] = [d.strip().lower() for d in body.get(k, []) if d.strip()]
            elif domain:
                was_in = action in ("boost", "lower", "block") and domain in rules[action]
                for k in ("boost", "lower", "block"):
                    if domain in rules[k]:
                        rules[k].remove(domain)
                if action in ("boost", "lower", "block") and not was_in:
                    rules[action].append(domain)
            save_json(RULES_FILE, rules)
            self.send_json(rules)
        elif self.path == "/api/prefs":
            prefs = load_prefs()
            if "llm_url" in body:
                prefs["llm_url"] = (body.get("llm_url") or "").strip().rstrip("/") or DEFAULT_LLM_URL
            if "llm_model" in body:
                prefs["llm_model"] = (body.get("llm_model") or "").strip()
            if body.get("clear_llm_api_key"):
                _keyring_set("")
                prefs["llm_api_key"] = ""
            elif (body.get("llm_api_key") or "").strip():
                raw_key = (body.get("llm_api_key") or "").strip()
                prefs["llm_api_key"] = "" if _keyring_set(raw_key) else raw_key
            if "kiwix_url" in body:
                prefs["kiwix_url"] = (body.get("kiwix_url") or "").strip().rstrip("/")
            if "custom_bangs" in body and isinstance(body["custom_bangs"], dict):
                cleaned = {}
                for k, v in body["custom_bangs"].items():
                    key = re.sub(r"[^a-z0-9_-]", "", str(k).lower())
                    if key and isinstance(v, list) and len(v) == 2 and v[1]:
                        cleaned[key] = [str(v[0] or key).strip(), str(v[1]).strip()]
                prefs["custom_bangs"] = cleaned
            if "custom_lenses" in body and isinstance(body["custom_lenses"], dict):
                cleaned_l = {}
                for k, v in body["custom_lenses"].items():
                    key = re.sub(r"[^a-z0-9_-]", "", str(k).lower())
                    if key and isinstance(v, dict) and v.get("label"):
                        cleaned_l[key] = {
                            "label": str(v["label"]).strip(),
                            "categories": str(v.get("categories") or "general").strip(),
                            "suffix": str(v.get("suffix") or "").strip(),
                        }
                prefs["custom_lenses"] = cleaned_l
            save_json(PREFS_FILE, prefs, mode=0o600)
            bangs = get_bangs(prefs)
            lenses = get_lenses(prefs)
            llm_url = prefs["llm_url"]
            llm_key = get_llm_api_key(prefs)
            self.send_json({
                "llm_url": llm_url,
                "llm_model": prefs.get("llm_model") or "",
                "llm_api_key_set": bool(llm_key),
                "kiwix_url": prefs["kiwix_url"],
                "llm_available": check_llm(llm_url, llm_key),
                "lenses": {k: v["label"] for k, v in lenses.items()},
                "custom_lenses": prefs["custom_lenses"],
                "bangs": {k: v[0] for k, v in sorted(bangs.items())},
                "custom_bangs": prefs["custom_bangs"],
            })
        elif self.path == "/api/answer":
            q = (body.get("q") or "").strip()
            results = body.get("results") or []
            messages = body.get("messages")
            deep = bool(body.get("deep"))
            prefs = load_prefs()
            llm_url = prefs.get("llm_url") or DEFAULT_LLM_URL
            llm_model = prefs.get("llm_model") or ""
            llm_key = get_llm_api_key(prefs)
            try:
                payload, pages_read = build_chat_payload(q, results, messages, deep, stream=False, model=llm_model)
                req = urllib.request.Request(
                    llm_endpoint(llm_url, "/chat/completions"),
                    data=json.dumps(payload).encode("utf-8"),
                    headers=llm_headers(llm_key),
                )
                with urllib.request.urlopen(req, timeout=45) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                content = (data["choices"][0]["message"]["content"] or "").strip()
                self.send_json({"answer": content, "model": data.get("model", llm_model), "pages_read": pages_read})
            except Exception as e:
                self.send_json({"error": f"LLM error ({llm_url}): {e}"}, 502)
        elif self.path == "/api/answer/stream":
            q = (body.get("q") or "").strip()
            results = body.get("results") or []
            messages = body.get("messages")
            deep = bool(body.get("deep"))
            prefs = load_prefs()
            llm_url = prefs.get("llm_url") or DEFAULT_LLM_URL
            llm_model = prefs.get("llm_model") or ""
            llm_key = get_llm_api_key(prefs)

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                if deep:
                    self.send_sse({"status": "reading"})
                payload, pages_read = build_chat_payload(q, results, messages, deep, stream=True, model=llm_model)
                if deep:
                    self.send_sse({"status": "read_done", "pages_read": pages_read})
                req = urllib.request.Request(
                    llm_endpoint(llm_url, "/chat/completions"),
                    data=json.dumps(payload).encode("utf-8"),
                    headers=llm_headers(llm_key),
                )
                sent_model = False
                with urllib.request.urlopen(req, timeout=60) as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8", "ignore").strip()
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except Exception:
                            continue
                        if not sent_model and chunk.get("model"):
                            self.send_sse({"model": chunk["model"]})
                            sent_model = True
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        if delta.get("reasoning_content"):
                            self.send_sse({"thinking": delta["reasoning_content"]})
                        if delta.get("content"):
                            self.send_sse({"delta": delta["content"]})
                self.send_sse({"done": True})
            except BrokenPipeError:
                pass
            except Exception as e:
                try:
                    self.send_sse({"error": f"LLM error ({llm_url}): {e}"})
                except Exception:
                    pass
        else:
            self.send_error(404)

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
