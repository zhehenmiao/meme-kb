"""Multi-platform Chinese hot-list scraper (Bilibili, Weibo, Zhihu, Douyin + optional DailyHotApi)."""

import logging
from typing import Dict, List, Tuple
import httpx

from app.config import settings

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def _fetch_via_dailyhot(client: httpx.Client) -> Tuple[List[Dict[str, str]], List[str]]:
    items: List[Dict[str, str]] = []
    errors: List[str] = []
    endpoints = [
        ("bilibili", "B站"),
        ("douyin", "抖音"),
        ("weibo", "微博"),
        ("zhihu", "知乎"),
        ("tieba", "贴吧"),
    ]
    for path, label in endpoints:
        url = f"{settings.DAILYHOT_API_URL}/{path}"
        try:
            resp = client.get(url)
            resp.raise_for_status()
            data = resp.json().get("data") or []
            for row in data[:20]:
                title = (row.get("title") or "").strip()
                if title:
                    items.append({"platform": label, "title": title})
        except Exception as e:
            errors.append(f"DailyHotApi/{path}: {e}")
    return items, errors


def _fetch_bilibili(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r1 = client.get("https://api.bilibili.com/x/web-interface/wbi/search/square?limit=25")
    if r1.status_code == 200:
        trending = (r1.json().get("data") or {}).get("trending") or {}
        for item in trending.get("list") or []:
            kw = (item.get("show_name") or item.get("keyword") or "").strip()
            if kw:
                out.append({"platform": "B站", "title": kw})
    r2 = client.get("https://api.bilibili.com/x/web-interface/popular?ps=15&pn=1")
    if r2.status_code == 200:
        for item in (r2.json().get("data") or {}).get("list") or []:
            title = (item.get("title") or "").strip()
            if title:
                out.append({"platform": "B站", "title": title})
    return out


def _fetch_weibo(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://weibo.com/ajax/side/hotSearch", headers={**HEADERS, "Referer": "https://weibo.com/"})
    if r.status_code == 200:
        realtime = (r.json().get("data") or {}).get("realtime") or []
        for item in realtime[:25]:
            word = (item.get("word") or item.get("note") or "").strip()
            if word:
                out.append({"platform": "微博", "title": word})
    return out


def _fetch_douyin(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/")
    if r.status_code == 200:
        for item in (r.json().get("word_list") or [])[:25]:
            word = (item.get("word") or "").strip()
            if word:
                out.append({"platform": "抖音", "title": word})
    return out


def _fetch_zhihu(client: httpx.Client) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    r = client.get("https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=20")
    if r.status_code == 200:
        for item in (r.json().get("data") or [])[:20]:
            title = ((item.get("target") or {}).get("title") or "").strip()
            if title:
                out.append({"platform": "知乎", "title": title})
    return out


def fetch_all_hot_topics(timeout: float = 15.0) -> Tuple[List[Dict[str, str]], List[str]]:
    """Fetch trending topics across platforms. Returns (deduped_items, error_messages)."""
    items: List[Dict[str, str]] = []
    errors: List[str] = []

    with httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=True) as client:
        if settings.DAILYHOT_API_URL:
            dh_items, dh_errors = _fetch_via_dailyhot(client)
            items.extend(dh_items)
            errors.extend(dh_errors)

        if not items:
            fetchers = [
                ("B站", _fetch_bilibili),
                ("抖音", _fetch_douyin),
                ("微博", _fetch_weibo),
                ("知乎", _fetch_zhihu),
            ]
            for name, fn in fetchers:
                try:
                    items.extend(fn(client))
                except Exception as e:
                    msg = f"{name}抓取失败: {e}"
                    logger.warning(msg)
                    errors.append(msg)

    # Deduplicate by title while preserving order
    seen = set()
    deduped: List[Dict[str, str]] = []
    for it in items:
        t = it["title"]
        if t not in seen:
            seen.add(t)
            deduped.append(it)

    return deduped, errors
