#!/usr/bin/env python3
"""Zero-dependency overseas tech news collector worker.

Deploy this single file on any overseas Linux VPS (or GitHub Actions) with Python 3.8+
— no pip install required! It scrapes Hacker News, TechCrunch, The Verge, Product Hunt,
Ars Technica, and Hugging Face Daily Papers, then pushes the raw headlines to your main
Meme KB server (e.g. https://meme.cgzhm.top/api/ingest/topics), where DeepSeek translates
and distills them into Chinese news cards automatically.

Usage:
    python3 overseas_worker.py --target https://meme.cgzhm.top --api-key mkb_xxx
    # Or via env vars:
    MEME_KB_URL=https://meme.cgzhm.top MEME_KB_API_KEY=mkb_xxx python3 overseas_worker.py
"""

import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, application/xml, text/xml, */*",
}


def http_get(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def is_timestamp_fresh(ts_val: Any, max_age_hours: int = 30) -> bool:
    """Reject stale RSS/API items older than max_age_hours (default 30h)."""
    if ts_val is None or ts_val == "":
        return True
    try:
        dt = None
        if isinstance(ts_val, (int, float)):
            num = float(ts_val)
            if num > 1e12:
                num /= 1000.0
            dt = datetime.fromtimestamp(num, tz=timezone.utc)
        else:
            s = str(ts_val).strip()
            if s.isdigit():
                num = float(s)
                if num > 1e12:
                    num /= 1000.0
                dt = datetime.fromtimestamp(num, tz=timezone.utc)
            else:
                try:
                    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                except Exception:
                    dt = parsedate_to_datetime(s)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
        if dt is None:
            return True
        return (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() <= max_age_hours * 3600
    except Exception:
        return True


def parse_rss_or_atom(xml_text: str, platform_id: str, platform_name: str, limit: int = 18) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    root = ET.fromstring(xml_text)

    items = root.findall(".//item")
    if items:
        for item in items[:limit]:
            pub = (item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date") or "").strip()
            if pub and not is_timestamp_fresh(pub, max_age_hours=30):
                continue
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if title:
                out.append({"platform_id": platform_id, "platform": platform_name, "kind": "news", "title": title, "url": link})
        return out

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    entries = root.findall("atom:entry", ns) or root.findall(".//entry")
    for entry in entries[:limit]:
        pub_el = (
            entry.find("atom:published", ns)
            or entry.find("published")
            or entry.find("atom:updated", ns)
            or entry.find("updated")
        )
        pub_txt = (pub_el.text or "").strip() if pub_el is not None else ""
        if pub_txt and not is_timestamp_fresh(pub_txt, max_age_hours=30):
            continue
        title_el = entry.find("atom:title", ns)
        if title_el is None:
            title_el = entry.find("title")
        link_el = entry.find("atom:link", ns)
        if link_el is None:
            link_el = entry.find("link")
        title = (title_el.text or "").strip() if title_el is not None else ""
        link = (link_el.attrib.get("href") or (link_el.text or "")).strip() if link_el is not None else ""
        if title:
            out.append({"platform_id": platform_id, "platform": platform_name, "kind": "news", "title": title, "url": link})
    return out


def fetch_hackernews() -> List[Dict[str, str]]:
    data = json.loads(http_get("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=20"))
    out = []
    for h in data.get("hits") or []:
        if h.get("created_at_i") and not is_timestamp_fresh(h.get("created_at_i"), max_age_hours=30):
            continue
        title = (h.get("title") or "").strip()
        url = (h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID', '')}").strip()
        if title:
            out.append({"platform_id": "hackernews", "platform": "Hacker News", "kind": "news", "title": title, "url": url})
    return out


def fetch_techcrunch() -> List[Dict[str, str]]:
    return parse_rss_or_atom(http_get("https://techcrunch.com/feed/"), "techcrunch", "TechCrunch")


def fetch_theverge() -> List[Dict[str, str]]:
    return parse_rss_or_atom(http_get("https://www.theverge.com/rss/index.xml"), "theverge", "The Verge")


def fetch_producthunt() -> List[Dict[str, str]]:
    return parse_rss_or_atom(http_get("https://www.producthunt.com/feed"), "producthunt", "Product Hunt")


def fetch_arstechnica() -> List[Dict[str, str]]:
    return parse_rss_or_atom(http_get("https://feeds.arstechnica.com/arstechnica/technology-lab"), "arstechnica", "Ars Technica")


def fetch_hf_papers() -> List[Dict[str, str]]:
    data = json.loads(http_get("https://huggingface.co/api/daily_papers"))
    out = []
    for item in (data or [])[:15]:
        paper = item.get("paper") or {}
        pub_at = item.get("publishedAt") or paper.get("publishedAt")
        if pub_at and not is_timestamp_fresh(pub_at, max_age_hours=36):
            continue
        title = (item.get("title") or paper.get("title") or "").strip()
        pid = (paper.get("id") or "").strip()
        if title:
            out.append({
                "platform_id": "hf-papers",
                "platform": "Hugging Face AI论文",
                "kind": "news",
                "title": title,
                "url": f"https://huggingface.co/papers/{pid}" if pid else "",
            })
    return out


def fetch_arxiv_ai() -> List[Dict[str, str]]:
    try:
        xml_text = http_get("https://rss.arxiv.org/rss/cs.AI")
        if "<item>" in xml_text:
            return parse_rss_or_atom(xml_text, "arxiv-ai", "arXiv AI论文", limit=15)
    except Exception:
        pass
    xml_text = http_get(
        "https://export.arxiv.org/api/query?search_query=cat:cs.AI&sortBy=submittedDate&sortOrder=descending&max_results=15"
    )
    return parse_rss_or_atom(xml_text, "arxiv-ai", "arXiv AI论文", limit=15)


FETCHERS = {
    "hackernews": fetch_hackernews,
    "techcrunch": fetch_techcrunch,
    "theverge": fetch_theverge,
    "producthunt": fetch_producthunt,
    "arstechnica": fetch_arstechnica,
    "hf-papers": fetch_hf_papers,
    "arxiv-ai": fetch_arxiv_ai,
}


def push_to_main_server(target_url: str, api_key: str, topics: List[Dict[str, str]], label: str) -> Dict:
    endpoint = f"{target_url.rstrip('/')}/api/ingest/topics"
    payload = json.dumps(
        {"topics": topics, "mode": "news", "source_label": label},
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "MemeKB-OverseasWorker/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Overseas tech news collector -> push to Meme KB server")
    parser.add_argument("--target", default=os.getenv("MEME_KB_URL", "https://meme.cgzhm.top"), help="Main server URL")
    parser.add_argument("--api-key", default=os.getenv("MEME_KB_API_KEY", ""), help="Bearer API_KEY from settings")
    parser.add_argument(
        "--platforms",
        default=os.getenv("OVERSEAS_PLATFORMS", ",".join(FETCHERS.keys())),
        help="Comma-separated platforms: " + ",".join(FETCHERS.keys()),
    )
    parser.add_argument("--label", default="海外采集节点", help="Worker label shown in logs")
    parser.add_argument("--dry-run", action="store_true", help="Only scrape and print count without uploading")
    args = parser.parse_args()

    selected = [p.strip() for p in args.platforms.split(",") if p.strip() in FETCHERS]
    all_topics: List[Dict[str, str]] = []
    seen = set()

    for pid in selected:
        try:
            batch = FETCHERS[pid]()
            added = 0
            for it in batch:
                if it["title"] not in seen:
                    seen.add(it["title"])
                    all_topics.append(it)
                    added += 1
            print(f"[OK] {pid}: {added} items")
        except Exception as e:
            print(f"[WARN] {pid} failed: {e}", file=sys.stderr)

    print(f"Total overseas topics collected: {len(all_topics)}")
    if not all_topics:
        return 1

    if args.dry_run:
        print("Dry-run sample:", json.dumps(all_topics[:3], ensure_ascii=False, indent=2))
        return 0

    try:
        res = push_to_main_server(args.target, args.api_key, all_topics, args.label)
        print("Upload accepted:", json.dumps(res, ensure_ascii=False))
        return 0
    except urllib.error.HTTPError as e:
        print(f"[ERROR] HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"[ERROR] Upload failed: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
