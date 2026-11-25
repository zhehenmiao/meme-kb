"""Multi-layer freshness & deduplication utilities for daily news scraping.

Provides:
1. Consistent Asia/Shanghai date helpers (avoiding UTC vs Beijing date drift).
2. Publish-timestamp freshness filtering (rejecting stale >30h RSS/API items).
3. URL normalization (stripping tracking query params).
4. Chinese/English title & summary fuzzy similarity (bigram Dice + overlap) to block
   multi-day hot-board reruns and LLM-paraphrased duplicates both before & after extraction.
"""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

# Generic Chinese news filler words that inflate false similarity between unrelated stories
_NEWS_STOPWORDS = (
    "重磅", "突发", "刚刚", "曝光", "回应", "热议", "引发", "网友", "今日", "今天",
    "最新", "宣布", "正式", "官方", "发布", "推出", "消息", "事件", "大瓜", "全网",
    "竟然", "居然", "到底", "怎么", "如何", "为何", "什么", "一个", "视频", "报道",
    "热搜", "冲上", "登上", "刷屏", "疯传", "网传", "官宣", "辟谣", "确认", "表示",
    "称", "被", "了", "的", "在", "是", "将", "已", "为", "与", "和", "对", "把", "又", "再",
)

_TRACKING_PARAM_PREFIXES = ("utm_", "spm", "vd_source", "share_", "from", "ref", "is_story_h5", "mid", "source")

_BRACKET_RE = re.compile(r"[【\[\(（#][^】\]\)）#]{1,12}[】\]\)）#]")
_KEEP_CHARS_RE = re.compile(r"[^\u4e00-\u9fff0-9a-zA-Z]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def shanghai_today() -> str:
    return shanghai_now().strftime("%Y-%m-%d")


def shanghai_date_offset(days: int) -> str:
    return (shanghai_now() - timedelta(days=max(0, days))).strftime("%Y-%m-%d")


def normalize_url(url: str) -> str:
    """Normalize a news URL by stripping fragments and noisy tracking query parameters."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return raw.lower().rstrip("/")
        clean_qs = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if not any(k.lower().startswith(p) for p in _TRACKING_PARAM_PREFIXES)
        ]
        clean_qs.sort()
        normalized = urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                parsed.path.rstrip("/"),
                "",
                urlencode(clean_qs),
                "",
            )
        )
        return normalized
    except Exception:
        return raw.lower().rstrip("/")


def normalize_title(title: str) -> str:
    """Lowercase and strip punctuation/spaces/emojis while preserving CJK + alphanumeric content."""
    t = str(title or "").strip().lower()
    if not t:
        return ""
    # Remove leading/inline editorial tags like 【突发】 or #热搜#
    t_no_brackets = _BRACKET_RE.sub("", t)
    cleaned = _KEEP_CHARS_RE.sub("", t_no_brackets)
    if len(cleaned) < 4:
        cleaned = _KEEP_CHARS_RE.sub("", t)
    return cleaned


def extract_core_bigrams(text: str) -> Set[str]:
    """Extract informative CJK 2-grams and alphanumeric tokens after removing generic news stopwords."""
    raw = str(text or "").strip().lower()
    if not raw:
        return set()
    # Remove stopwords (longest first)
    cleaned = raw
    for sw in _NEWS_STOPWORDS:
        if len(sw) >= 2:
            cleaned = cleaned.replace(sw, " ")
    # Single-char stopwords only stripped inside CJK normalization
    tokens: Set[str] = set()

    # ASCII / number words (e.g. "openai", "gpt5", "blg", "10")
    for w in _ASCII_TOKEN_RE.findall(cleaned):
        if len(w) >= 2:
            tokens.add(w)
            if len(w) >= 5:
                for i in range(len(w) - 2):
                    tokens.add(w[i : i + 3])

    # CJK character 2-grams
    for run in _CJK_RUN_RE.findall(cleaned):
        run_stripped = "".join(ch for ch in run if ch not in {"称", "被", "了", "的", "在", "是", "将", "已", "为", "与", "和", "对", "把", "又", "再"})
        if len(run_stripped) == 1:
            tokens.add(run_stripped)
        elif len(run_stripped) >= 2:
            for i in range(len(run_stripped) - 1):
                tokens.add(run_stripped[i : i + 2])

    return tokens


def bigram_metrics(a: Set[str], b: Set[str]) -> Tuple[float, float, int]:
    """Return (dice_coeff, overlap_coeff, shared_count)."""
    if not a or not b:
        return 0.0, 0.0, 0
    shared = len(a & b)
    if shared == 0:
        return 0.0, 0.0, 0
    dice = (2.0 * shared) / (len(a) + len(b))
    overlap = shared / min(len(a), len(b))
    return dice, overlap, shared


def is_similar_title(
    title_a: str,
    title_b: str,
    dice_thresh: float = 0.46,
    overlap_thresh: float = 0.56,
    min_shared: int = 3,
) -> bool:
    """Determine if two news titles refer to the same event."""
    na = normalize_title(title_a)
    nb = normalize_title(title_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 6 and shorter in longer:
        return True

    ba = extract_core_bigrams(title_a)
    bb = extract_core_bigrams(title_b)
    dice, overlap, shared = bigram_metrics(ba, bb)
    if dice >= dice_thresh and shared >= 2:
        return True
    if overlap >= overlap_thresh and shared >= min_shared:
        return True
    return False


def is_duplicate_news(
    candidate: Dict[str, Any],
    existing_items: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Check if an extracted news item duplicates any existing item from recent days or same batch.
    Returns the matched existing dict if duplicate, else None.
    """
    cand_url = normalize_url(candidate.get("source_url") or "")
    cand_title = str(candidate.get("title") or "").strip()
    cand_summary = str(candidate.get("summary") or "").strip()
    if not cand_title:
        return None

    cand_title_bg = extract_core_bigrams(cand_title)
    cand_full_bg = extract_core_bigrams(f"{cand_title} {cand_summary}") if cand_summary else cand_title_bg

    for ex in existing_items:
        ex_url = normalize_url(ex.get("source_url") or "")
        if cand_url and ex_url and cand_url == ex_url:
            return ex

        ex_title = str(ex.get("title") or "").strip()
        if not ex_title:
            continue

        if is_similar_title(cand_title, ex_title, dice_thresh=0.46, overlap_thresh=0.56, min_shared=3):
            return ex

        # Secondary check: different clickbait headlines describing the exact same summary facts
        ex_summary = str(ex.get("summary") or "").strip()
        if cand_summary and ex_summary:
            ex_title_bg = extract_core_bigrams(ex_title)
            _, title_ov, title_shared = bigram_metrics(cand_title_bg, ex_title_bg)
            ex_full_bg = extract_core_bigrams(f"{ex_title} {ex_summary}")
            full_dice, full_ov, full_shared = bigram_metrics(cand_full_bg, ex_full_bg)
            if full_dice >= 0.44 and full_shared >= 6 and (title_ov >= 0.25 or title_shared >= 2):
                return ex
            if full_ov >= 0.58 and full_shared >= 8:
                return ex

    return None


def filter_unseen_raw_topics(
    topics: List[Dict[str, str]],
    seen_topics: List[Dict[str, Any]],
    recent_news: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, str]], int]:
    """Pre-filter scraped raw topics against recent seen_topics & recent daily_news,
    and fuzzy-deduplicate within the current batch before calling DeepSeek.
    Returns (fresh_topics, skipped_count).
    """
    seen_urls: Set[str] = set()
    seen_norm_titles: Set[str] = set()
    known_titles: List[str] = []

    for row in seen_topics:
        u = normalize_url(row.get("norm_url") or row.get("url") or "")
        if u:
            seen_urls.add(u)
        nt = row.get("norm_title") or normalize_title(row.get("raw_title") or "")
        if nt:
            seen_norm_titles.add(nt)
        rt = row.get("raw_title") or nt
        if rt:
            known_titles.append(rt)

    for n in recent_news:
        u = normalize_url(n.get("source_url") or "")
        if u:
            seen_urls.add(u)
        t = str(n.get("title") or "").strip()
        if t:
            nt = normalize_title(t)
            if nt:
                seen_norm_titles.add(nt)
            known_titles.append(t)

    fresh: List[Dict[str, str]] = []
    batch_urls: Set[str] = set()
    batch_titles: List[str] = []
    skipped = 0

    for item in topics:
        title = str(item.get("title") or "").strip()
        if not title:
            skipped += 1
            continue
        nt = normalize_title(title)
        nu = normalize_url(item.get("url") or "")

        # 1. Exact URL / normalized title match against history or current batch
        if (nu and (nu in seen_urls or nu in batch_urls)) or (nt and nt in seen_norm_titles):
            skipped += 1
            continue

        # 2. Fuzzy title match against recent seen_topics & recent daily_news
        if any(is_similar_title(title, kt, dice_thresh=0.52, overlap_thresh=0.62, min_shared=3) for kt in known_titles):
            skipped += 1
            continue

        # 3. Fuzzy dedup within this batch (cross-platform same hot search)
        if any(is_similar_title(title, bt, dice_thresh=0.54, overlap_thresh=0.64, min_shared=3) for bt in batch_titles):
            skipped += 1
            continue

        fresh.append(item)
        if nu:
            batch_urls.add(nu)
        if nt:
            seen_norm_titles.add(nt)
        batch_titles.append(title)

    return fresh, skipped


def parse_timestamp_utc(ts_val: Any) -> Optional[datetime]:
    """Parse Unix epoch (s or ms), RFC 2822 (RSS pubDate), or ISO-8601 string into UTC datetime."""
    if ts_val is None or ts_val == "":
        return None
    try:
        # Numeric epoch (int, float, or numeric string)
        if isinstance(ts_val, (int, float)):
            num = float(ts_val)
            if num <= 0:
                return None
            if num > 1e12:  # milliseconds
                num /= 1000.0
            return datetime.fromtimestamp(num, tz=timezone.utc)

        s = str(ts_val).strip()
        if not s:
            return None
        if s.isdigit():
            num = float(s)
            if num <= 0:
                return None
            if num > 1e12:
                num /= 1000.0
            return datetime.fromtimestamp(num, tz=timezone.utc)

        # ISO-8601 (e.g. 2026-11-24T08:30:00Z or +08:00)
        try:
            iso = s.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=SHANGHAI_TZ)
            return dt.astimezone(timezone.utc)
        except Exception:
            pass

        # RFC 2822 (RSS pubDate, e.g. "Mon, 24 Nov 2026 09:00:00 +0000")
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def is_timestamp_fresh(ts_val: Any, max_age_hours: int = 30, now_utc: Optional[datetime] = None) -> bool:
    """Return True if timestamp is missing/unparseable OR within max_age_hours of now.
    Rejects stale articles from 2+ days ago at scrape time.
    """
    dt = parse_timestamp_utc(ts_val)
    if dt is None:
        return True
    ref = now_utc or datetime.now(timezone.utc)
    age_seconds = (ref - dt).total_seconds()
    # Allow minor clock skew (up to 6h in future), reject anything older than max_age_hours
    if age_seconds > max_age_hours * 3600:
        return False
    return True
