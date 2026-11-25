"""Configurable multi-platform Chinese news & hot-list scraper.
Supports 17 selectable platforms via DailyHotApi + built-in direct fallbacks.
"""

import html as html_lib
import json
import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
import httpx

from app.config import DEFAULT_ENABLED_PLATFORMS, PLATFORM_CATALOG, settings
from app.db import get_all_app_settings
from app.dedup import is_similar_title, is_timestamp_fresh, normalize_title, normalize_url

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

PLATFORM_MAP = {p["id"]: p for p in PLATFORM_CATALOG}


def get_enabled_platforms(db_path: Optional[str] = None) -> List[str]:
    saved = get_all_app_settings(db_path=db_path)
    raw = saved.get("enabled_platforms")
    if raw:
        try:
            arr = json.loads(raw)
            valid = [p for p in arr if p in PLATFORM_MAP]
            if valid:
                return valid
        except Exception:
            pass
    return list(DEFAULT_ENABLED_PLATFORMS)


def _fetch_one_via_dailyhot(
    client: httpx.Client,
    platform_id: str,
    limit: int = 20,
) -> List[Dict[str, str]]:
    meta = PLATFORM_MAP.get(platform_id, {"name": platform_id, "kind": "both"})
    url = f"{settings.DAILYHOT_API_URL}/{platform_id}"
    resp = client.get(url)
    resp.raise_for_status()
    data = resp.json().get("data") or []
    out: List[Dict[str, str]] = []
    for row in data[:limit]:
        title = (row.get("title") or "").strip()
        if not title:
            continue
        ts_val = row.get("timestamp") or row.get("time") or row.get("pubDate")
        if ts_val and not is_timestamp_fresh(ts_val, max_age_hours=30):
            continue
        out.append(
            {
                "platform_id": platform_id,
                "platform": meta["name"],
                "kind": meta["kind"],
                "title": title,
                "url": (row.get("url") or row.get("mobileUrl") or "").strip(),
            }
        )
    return out


# ---------- Built-in Direct Fallbacks (when DailyHotApi is not running) ----------


def _direct_bilibili(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r1 = client.get("https://api.bilibili.com/x/web-interface/wbi/search/square?limit=25")
    if r1.status_code == 200:
        trending = (r1.json().get("data") or {}).get("trending") or {}
        for item in trending.get("list") or []:
            kw = (item.get("show_name") or item.get("keyword") or "").strip()
            if kw:
                out.append({"platform_id": "bilibili", "platform": "B站热门/热搜", "kind": "both", "title": kw, "url": ""})
    r2 = client.get("https://api.bilibili.com/x/web-interface/popular?ps=15&pn=1")
    if r2.status_code == 200:
        for item in (r2.json().get("data") or {}).get("list") or []:
            title = (item.get("title") or "").strip()
            bvid = (item.get("bvid") or "").strip()
            if item.get("pubdate") and not is_timestamp_fresh(item.get("pubdate"), max_age_hours=36):
                continue
            if title:
                out.append(
                    {
                        "platform_id": "bilibili",
                        "platform": "B站热门/热搜",
                        "kind": "both",
                        "title": title,
                        "url": f"https://www.bilibili.com/video/{bvid}" if bvid else "",
                    }
                )
    return out


def _direct_weibo(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://weibo.com/ajax/side/hotSearch", headers={**HEADERS, "Referer": "https://weibo.com/"})
    if r.status_code == 200:
        for item in ((r.json().get("data") or {}).get("realtime") or [])[:25]:
            word = (item.get("word") or item.get("note") or "").strip()
            if word:
                out.append({"platform_id": "weibo", "platform": "微博热搜", "kind": "both", "title": word, "url": ""})
    return out


def _direct_douyin(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/")
    if r.status_code == 200:
        for item in (r.json().get("word_list") or [])[:25]:
            word = (item.get("word") or "").strip()
            if word:
                out.append({"platform_id": "douyin", "platform": "抖音热点", "kind": "both", "title": word, "url": ""})
    return out


def _direct_zhihu(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=20")
    if r.status_code == 200:
        for item in (r.json().get("data") or [])[:20]:
            target = item.get("target") or {}
            title = (target.get("title") or "").strip()
            if title:
                out.append(
                    {
                        "platform_id": "zhihu",
                        "platform": "知乎热榜",
                        "kind": "both",
                        "title": title,
                        "url": (target.get("url") or "").replace("api.zhihu.com/questions", "www.zhihu.com/question"),
                    }
                )
    return out


def _direct_toutiao(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc")
    if r.status_code == 200:
        for item in (r.json().get("data") or [])[:20]:
            title = (item.get("Title") or "").strip()
            if title:
                out.append(
                    {
                        "platform_id": "toutiao",
                        "platform": "今日头条",
                        "kind": "news",
                        "title": title,
                        "url": (item.get("Url") or "").strip(),
                    }
                )
    return out


def _direct_thepaper(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar")
    if r.status_code == 200:
        for item in ((r.json().get("data") or {}).get("hotNews") or [])[:20]:
            title = (item.get("name") or "").strip()
            cid = str(item.get("contId") or "").strip()
            if title:
                out.append(
                    {
                        "platform_id": "thepaper",
                        "platform": "澎湃新闻",
                        "kind": "news",
                        "title": title,
                        "url": f"https://www.thepaper.cn/newsDetail_forward_{cid}" if cid else "",
                    }
                )
    return out


def _direct_36kr(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.post(
        "https://gateway.36kr.com/api/mis/nav/home/nav/rank/hot",
        json={"partner_id": "wap", "param": {"siteId": 1, "platformId": 2}},
    )
    if r.status_code == 200:
        for item in ((r.json().get("data") or {}).get("hotRankList") or [])[:20]:
            tm = item.get("templateMaterial") or {}
            title = (tm.get("widgetTitle") or "").strip()
            if title:
                out.append({"platform_id": "36kr", "platform": "36氪快讯", "kind": "news", "title": title, "url": ""})
    return out


def _direct_baidu(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://top.baidu.com/api/board?platform=wise&tab=realtime")
    if r.status_code == 200:
        cards = (r.json().get("data") or {}).get("cards") or []
        if cards:
            for item in (cards[0].get("content") or [])[:20]:
                word = (item.get("word") or item.get("query") or "").strip()
                if word:
                    out.append(
                        {
                            "platform_id": "baidu",
                            "platform": "百度热搜",
                            "kind": "news",
                            "title": word,
                            "url": (item.get("url") or "").strip(),
                        }
                    )
    return out


def _parse_rss_or_atom(xml_text: str, platform_id: str, platform_name: str, limit: int = 18) -> List[Dict[str, str]]:
    """Lightweight stdlib parser for RSS 2.0 and Atom XML feeds."""
    out: List[Dict[str, str]] = []
    root = ET.fromstring(xml_text)

    # RSS 2.0: <channel><item>
    items = root.findall(".//item")
    if items:
        for item in items[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date") or "").strip()
            if pub and not is_timestamp_fresh(pub, max_age_hours=30):
                continue
            if title:
                out.append(
                    {
                        "platform_id": platform_id,
                        "platform": platform_name,
                        "kind": "news",
                        "title": title,
                        "url": link,
                    }
                )
        return out

    # Atom: <entry>
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    entries = root.findall("atom:entry", ns) or root.findall(".//entry")
    for entry in entries[:limit]:
        title_el = entry.find("atom:title", ns)
        if title_el is None:
            title_el = entry.find("title")
        link_el = entry.find("atom:link", ns)
        if link_el is None:
            link_el = entry.find("link")
        pub_el = (
            entry.find("atom:published", ns)
            or entry.find("published")
            or entry.find("atom:updated", ns)
            or entry.find("updated")
        )
        pub_txt = (pub_el.text or "").strip() if pub_el is not None else ""
        if pub_txt and not is_timestamp_fresh(pub_txt, max_age_hours=30):
            continue
        title = (title_el.text or "").strip() if title_el is not None else ""
        link = (link_el.attrib.get("href") or (link_el.text or "")).strip() if link_el is not None else ""
        if title:
            out.append(
                {
                    "platform_id": platform_id,
                    "platform": platform_name,
                    "kind": "news",
                    "title": title,
                    "url": link,
                }
            )
    return out


def _direct_hackernews(client: httpx.Client) -> List[Dict[str, str]]:
    r = client.get("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=20")
    out: List[Dict[str, str]] = []
    if r.status_code == 200:
        for h in r.json().get("hits") or []:
            if h.get("created_at_i") and not is_timestamp_fresh(h.get("created_at_i"), max_age_hours=30):
                continue
            title = (h.get("title") or "").strip()
            url = (h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID', '')}").strip()
            if title:
                out.append(
                    {
                        "platform_id": "hackernews",
                        "platform": "Hacker News",
                        "kind": "news",
                        "title": title,
                        "url": url,
                    }
                )
    return out


def _direct_techcrunch(client: httpx.Client) -> List[Dict[str, str]]:
    r = client.get("https://techcrunch.com/feed/")
    return _parse_rss_or_atom(r.text, "techcrunch", "TechCrunch") if r.status_code == 200 else []


def _direct_theverge(client: httpx.Client) -> List[Dict[str, str]]:
    r = client.get("https://www.theverge.com/rss/index.xml")
    return _parse_rss_or_atom(r.text, "theverge", "The Verge") if r.status_code == 200 else []


def _direct_producthunt(client: httpx.Client) -> List[Dict[str, str]]:
    r = client.get("https://www.producthunt.com/feed")
    return _parse_rss_or_atom(r.text, "producthunt", "Product Hunt") if r.status_code == 200 else []


def _direct_arstechnica(client: httpx.Client) -> List[Dict[str, str]]:
    r = client.get("https://feeds.arstechnica.com/arstechnica/technology-lab")
    return _parse_rss_or_atom(r.text, "arstechnica", "Ars Technica") if r.status_code == 200 else []


def _direct_hf_papers(client: httpx.Client) -> List[Dict[str, str]]:
    r = client.get("https://huggingface.co/api/daily_papers")
    out: List[Dict[str, str]] = []
    if r.status_code == 200:
        for item in (r.json() or [])[:15]:
            paper = item.get("paper") or {}
            pub_at = item.get("publishedAt") or paper.get("publishedAt")
            if pub_at and not is_timestamp_fresh(pub_at, max_age_hours=36):
                continue
            title = (item.get("title") or paper.get("title") or "").strip()
            pid = (paper.get("id") or "").strip()
            if title:
                out.append(
                    {
                        "platform_id": "hf-papers",
                        "platform": "Hugging Face AI论文",
                        "kind": "news",
                        "title": title,
                        "url": f"https://huggingface.co/papers/{pid}" if pid else "",
                    }
                )
    return out


def _direct_arxiv_ai(client: httpx.Client) -> List[Dict[str, str]]:
    r = client.get("https://rss.arxiv.org/rss/cs.AI")
    if r.status_code == 200 and "<item>" in r.text:
        return _parse_rss_or_atom(r.text, "arxiv-ai", "arXiv AI论文", limit=15)
    r2 = client.get(
        "https://export.arxiv.org/api/query?search_query=cat:cs.AI&sortBy=submittedDate&sortOrder=descending&max_results=15"
    )
    return _parse_rss_or_atom(r2.text, "arxiv-ai", "arXiv AI论文", limit=15) if r2.status_code == 200 else []


DIRECT_FETCHERS = {
    "bilibili": _direct_bilibili,
    "weibo": _direct_weibo,
    "douyin": _direct_douyin,
    "zhihu": _direct_zhihu,
    "toutiao": _direct_toutiao,
    "thepaper": _direct_thepaper,
    "36kr": _direct_36kr,
    "baidu": _direct_baidu,
    "hackernews": _direct_hackernews,
    "techcrunch": _direct_techcrunch,
    "theverge": _direct_theverge,
    "producthunt": _direct_producthunt,
    "arstechnica": _direct_arstechnica,
    "hf-papers": _direct_hf_papers,
    "arxiv-ai": _direct_arxiv_ai,
}

# Foreign sources always use built-in official APIs / RSS directly (DailyHotApi does not host them)
DIRECT_ONLY_PLATFORMS = {"hackernews", "techcrunch", "theverge", "producthunt", "arstechnica", "hf-papers", "arxiv-ai"}


def fetch_all_hot_topics(
    platform_ids: Optional[List[str]] = None,
    timeout: float = 15.0,
) -> Tuple[List[Dict[str, str]], List[str]]:
    """Fetch trending topics across all enabled platforms. Returns (deduped_items, error_messages)."""
    selected = platform_ids or get_enabled_platforms()
    items: List[Dict[str, str]] = []
    errors: List[str] = []

    with httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=True) as client:
        for pid in selected:
            fetched: List[Dict[str, str]] = []
            # 1. Prefer DailyHotApi for domestic platforms when configured
            if settings.DAILYHOT_API_URL and pid not in DIRECT_ONLY_PLATFORMS:
                try:
                    fetched = _fetch_one_via_dailyhot(client, pid)
                except Exception as e:
                    errors.append(f"DailyHotApi/{pid}: {e}")

            # 2. Automatic direct HTTP fallback for core platforms
            if not fetched and pid in DIRECT_FETCHERS:
                try:
                    fetched = DIRECT_FETCHERS[pid](client)
                except Exception as e:
                    msg = f"{PLATFORM_MAP.get(pid, {}).get('name', pid)} 直连抓取失败: {e}"
                    logger.warning(msg)
                    errors.append(msg)

            items.extend(fetched)

    # Cross-platform fuzzy deduplication while preserving order
    seen_norm = set()
    seen_urls = set()
    deduped: List[Dict[str, str]] = []
    for it in items:
        t = it["title"]
        nt = normalize_title(t)
        nu = normalize_url(it.get("url") or "")
        if (nt and nt in seen_norm) or (nu and nu in seen_urls):
            continue
        if any(is_similar_title(t, prev["title"], dice_thresh=0.58, overlap_thresh=0.68, min_shared=3) for prev in deduped):
            continue
        if nt:
            seen_norm.add(nt)
        if nu:
            seen_urls.add(nu)
        deduped.append(it)

    return deduped, errors


# ---------- Article Body Deep-Enrichment (Fact Grounding for Selected News) ----------

_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript|svg|header|footer|nav|aside)[^>]*>[\s\S]*?</\1>", re.I)
_P_TAG_RE = re.compile(r"<p[^>]*>([\s\S]*?)</p>", re.I)
_ALL_TAGS_RE = re.compile(r"<[^>]+>")
_MULTI_SPACE_RE = re.compile(r"\s+")


def _extract_readable_excerpt(html_text: str, max_chars: int = 750) -> str:
    """Extract clean article body text from raw HTML without external dependencies."""
    if not html_text:
        return ""
    cleaned = _SCRIPT_STYLE_RE.sub(" ", html_text)
    paras: List[str] = []
    for m in _P_TAG_RE.finditer(cleaned):
        txt = html_lib.unescape(_ALL_TAGS_RE.sub("", m.group(1)))
        txt = _MULTI_SPACE_RE.sub(" ", txt).strip()
        if len(txt) >= 18 and not txt.startswith(("Copyright", "版权所有", "免责声明", "登录", "扫码")):
            paras.append(txt)
            if sum(len(p) for p in paras) >= max_chars + 150:
                break
    if paras:
        return " ".join(paras)[:max_chars].strip()
    # Fallback: stripped body text
    plain = html_lib.unescape(_ALL_TAGS_RE.sub(" ", cleaned))
    plain = _MULTI_SPACE_RE.sub(" ", plain).strip()
    return plain[:max_chars].strip() if len(plain) >= 60 else ""


def _fetch_single_body(url: str, max_chars: int = 750, timeout: float = 5.5) -> str:
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        with httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code != 200:
                return ""
            ctype = (r.headers.get("content-type") or "").lower()
            if "text/html" not in ctype and "text/plain" not in ctype and "application/xhtml" not in ctype:
                return ""
            return _extract_readable_excerpt(r.text[:160000], max_chars=max_chars)
    except Exception:
        return ""


def enrich_news_items_with_body(
    news_items: List[Dict[str, Any]],
    max_chars: int = 750,
    timeout: float = 5.5,
) -> List[Dict[str, Any]]:
    """Concurrently fetch brief article body excerpts for selected news URLs to ground DeepSeek facts.
    Always non-blocking / graceful: failed URLs simply keep their original summary & angle.
    """
    if not news_items:
        return []
    enriched = [dict(n) for n in news_items]
    targets = [
        (idx, str(n.get("source_url") or "").strip())
        for idx, n in enumerate(enriched)
        if str(n.get("source_url") or "").strip().startswith(("http://", "https://"))
        and not n.get("body_excerpt")
    ]
    if not targets:
        return enriched

    with ThreadPoolExecutor(max_workers=min(5, len(targets))) as pool:
        futs = {
            pool.submit(_fetch_single_body, url, max_chars, timeout): idx
            for idx, url in targets
        }
        for fut, idx in futs.items():
            try:
                excerpt = fut.result(timeout=timeout + 1.5)
                if excerpt:
                    enriched[idx]["body_excerpt"] = excerpt
            except Exception:
                continue
    return enriched
