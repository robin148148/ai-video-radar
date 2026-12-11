"""
AI Video Radar - YouTube API v3 + Channel RSS + Transcript Fetchers.

Thu thập video công khai từ YouTube theo 5 nhóm từ khóa chính:
#claude, #antigravity, #chatgpt, #codex, #cowork (tiếng Anh & tiếng Việt).
Mỗi nguồn được bọc try/except độc lập với timeout=15s.
"""

from __future__ import annotations

import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import feedparser
import requests

logger = logging.getLogger("yt_radar.fetchers")

REQUEST_TIMEOUT = 15
DEFAULT_USER_AGENT = "AIVideoRadarBot/1.0 (+https://github.com/ai-video-radar)"

VI_CHAR_PATTERN = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]",
    re.IGNORECASE,
)
ISO_DURATION_PATTERN = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")
CHAPTER_LINE_PATTERN = re.compile(r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\s+[-–—:]?\s*.+$", re.MULTILINE)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_to_iso_utc(value: Any, fallback: str) -> str:
    if not value:
        return fallback
    try:
        if isinstance(value, time.struct_time):
            dt = datetime.fromtimestamp(time.mktime(value), tz=timezone.utc)
            return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        s = str(value).strip()
        if not s:
            return fallback
        if s.endswith("Z"):
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        except ValueError:
            dt = parsedate_to_datetime(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except Exception:
        return fallback


def parse_iso8601_duration(dur: str | None) -> int:
    """Chuyển đổi thời lượng chuẩn ISO-8601 của YouTube (vd: PT12M34S) sang giây."""
    if not dur:
        return 0
    m = ISO_DURATION_PATTERN.match(dur.strip())
    if not m:
        return 0
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    seconds = int(m.group(3) or 0)
    return hours * 3600 + minutes * 60 + seconds


def format_duration(seconds: int) -> str:
    if seconds <= 0:
        return ""
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def detect_language(title: str, description: str, api_lang: str = "", hint: str = "") -> str:
    api_l = (api_lang or "").lower()
    if api_l.startswith("vi"):
        return "vi"
    if VI_CHAR_PATTERN.search(title or "") or len(VI_CHAR_PATTERN.findall(description or "")) >= 4:
        return "vi"
    if hint == "vi" and not api_l.startswith("en"):
        return "vi"
    return "en"


def extract_chapters(description: str, max_lines: int = 8) -> list[str]:
    if not description:
        return []
    matches = CHAPTER_LINE_PATTERN.findall(description)
    return [re.sub(r"\s+", " ", line).strip()[:100] for line in matches[:max_lines]]


def infer_tool_group(text: str, default_group: str = "Claude") -> str:
    low = (text or "").lower()
    if "antigravity" in low:
        return "Antigravity"
    if "cowork" in low:
        return "Cowork"
    if "codex" in low:
        return "Codex"
    if "claude" in low or "anthropic" in low:
        return "Claude"
    if "chatgpt" in low or "openai" in low or "gpt-" in low:
        return "ChatGPT"
    return default_group


def _fetch_video_details_batch(api_key: str, video_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Gọi videos.list theo lô 50 video (chỉ tốn 1 unit/lô) để lấy views, likes, duration, description."""
    details: dict[str, dict[str, Any]] = {}
    if not api_key or not video_ids:
        return details

    for i in range(0, len(video_ids), 50):
        chunk = video_ids[i : i + 50]
        try:
            resp = requests.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={
                    "part": "snippet,contentDetails,statistics",
                    "id": ",".join(chunk),
                    "key": api_key,
                },
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            for item in resp.json().get("items", []):
                vid = item.get("id")
                if vid:
                    details[vid] = item
        except Exception as exc:
            logger.warning("YouTube videos.list batch failed: %s", exc)
    return details


def _pick_thumbnail(thumbnails: dict[str, Any], video_id: str) -> str:
    for key in ("maxres", "standard", "high", "medium", "default"):
        url = (thumbnails.get(key) or {}).get("url")
        if url:
            return url
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def fetch_youtube_api(cfg: dict[str, Any], fetched_at: str) -> list[dict[str, Any]]:
    """Thu thập video bằng YouTube Data API v3 theo các truy vấn đã khử nhiễu."""
    if not cfg.get("enabled", True):
        return []

    api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        logger.warning("Missing YOUTUBE_API_KEY; skipping YouTube Data API v3 fetch (will rely on RSS).")
        return []

    hours_back = int(cfg.get("hours_back", 120))
    max_per_query = int(cfg.get("max_results_per_query", 12))
    min_dur = int(cfg.get("min_duration_sec", 30))
    max_dur = int(cfg.get("max_duration_sec", 3600))
    min_views = int(cfg.get("min_views", 50))
    foreign_min_views = int(cfg.get("foreign_min_views", 1000))
    published_after = (
        (datetime.now(timezone.utc) - timedelta(hours=hours_back))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )

    raw_hits: dict[str, dict[str, Any]] = {}
    queries = cfg.get("queries", [])

    for q_cfg in queries:
        q_str = (q_cfg.get("q") or "").strip()
        if not q_str:
            continue
        try:
            params: dict[str, Any] = {
                "part": "snippet",
                "type": "video",
                "q": q_str,
                "order": "relevance",
                "publishedAfter": published_after,
                "maxResults": int(q_cfg.get("max_results", max_per_query)),
                "key": api_key,
            }
            if q_cfg.get("relevance_language"):
                params["relevanceLanguage"] = q_cfg["relevance_language"]
            if q_cfg.get("region_code"):
                params["regionCode"] = q_cfg["region_code"]

            resp = requests.get(
                "https://www.googleapis.com/youtube/v3/search",
                params=params,
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code == 403:
                logger.warning("YouTube API quota/permission error (403) on query '%s': %s", q_str[:50], resp.text[:200])
                break
            resp.raise_for_status()

            for item in resp.json().get("items", []):
                vid = (item.get("id") or {}).get("videoId")
                if not vid or vid in raw_hits:
                    continue
                raw_hits[vid] = {
                    "tool_hint": q_cfg.get("tool_group", "Claude"),
                    "lang_hint": q_cfg.get("lang_hint", "en"),
                }
        except Exception as exc:
            logger.warning("YouTube API search failed for '%s': %s", q_str[:50], exc)

    if not raw_hits:
        logger.info("YouTube API returned 0 candidate video IDs.")
        return []

    details_map = _fetch_video_details_batch(api_key, list(raw_hits.keys()))
    results: list[dict[str, Any]] = []

    for vid, meta in raw_hits.items():
        detail = details_map.get(vid)
        if not detail:
            continue
        snippet = detail.get("snippet") or {}
        content = detail.get("contentDetails") or {}
        stats = detail.get("statistics") or {}

        # Bỏ qua livestream đang phát hoặc sắp chiếu
        if snippet.get("liveBroadcastContent") in ("live", "upcoming"):
            continue

        dur_sec = parse_iso8601_duration(content.get("duration"))
        if dur_sec < min_dur or dur_sec > max_dur:
            continue

        views = int(stats.get("viewCount") or 0)
        likes = int(stats.get("likeCount") or 0)

        title = (snippet.get("title") or "").strip()
        desc = (snippet.get("description") or "").strip()
        channel = (snippet.get("channelTitle") or "YouTube Channel").strip()
        api_lang = snippet.get("defaultAudioLanguage") or snippet.get("defaultLanguage") or ""
        lang = detect_language(title, desc, api_lang=api_lang, hint=meta["lang_hint"])

        # Ưu tiên giữ video tiếng Việt từ ngưỡng view thấp; video nước ngoài lọc kỹ hơn để làm nguồn NotebookLM chất lượng
        required_views = min_views if lang == "vi" else foreign_min_views
        if views < required_views:
            continue
        tool_group = infer_tool_group(f"{title} {desc[:300]}", default_group=meta["tool_hint"])
        chapters = extract_chapters(desc)
        raw_tags = (snippet.get("tags") or [])[:5]
        published = parse_to_iso_utc(snippet.get("publishedAt"), fetched_at)

        results.append(
            {
                "id": vid,
                "title": title[:220],
                "url": f"https://www.youtube.com/watch?v={vid}",
                "embed_url": f"https://www.youtube.com/embed/{vid}",
                "thumbnail": _pick_thumbnail(snippet.get("thumbnails") or {}, vid),
                "channel": channel,
                "source": "YouTube API",
                "tool_group": tool_group,
                "language": lang,
                "duration_sec": dur_sec,
                "duration_text": format_duration(dur_sec),
                "is_short": dur_sec <= 65,
                "views": views,
                "likes": likes,
                "description": desc[:1000],
                "chapters": chapters,
                "transcript_snippet": "",
                "tags": raw_tags,
                "published_at": published,
                "fetched_at": fetched_at,
            }
        )

    logger.info("YouTube API fetched %d filtered videos from %d search hits.", len(results), len(raw_hits))
    return results


def fetch_youtube_rss(
    channels: list[dict[str, Any]],
    keywords_filter: list[str],
    fetched_at: str,
) -> list[dict[str, Any]]:
    """Thu thập video từ các kênh YouTube RSS chọn lọc (0 quota) và lọc theo từ khóa."""
    if not channels:
        return []

    kw_lower = [k.lower().strip() for k in keywords_filter if k.strip()]
    raw_entries: dict[str, dict[str, Any]] = {}

    for ch in channels:
        if not ch.get("enabled", True):
            continue
        cid = (ch.get("channel_id") or "").strip()
        name = (ch.get("name") or "YouTube Channel").strip()
        limit = int(ch.get("limit", 6))
        if not cid:
            continue

        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
        try:
            resp = requests.get(
                rss_url,
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)

            for entry in feed.entries[:limit]:
                vid = (entry.get("yt_videoid") or "").strip()
                if not vid:
                    link = entry.get("link") or ""
                    m = re.search(r"v=([A-Za-z0-9_-]{11})", link)
                    vid = m.group(1) if m else ""
                if not vid or vid in raw_entries:
                    continue

                title = (entry.get("title") or "").strip()
                summary = (entry.get("summary") or "").strip()
                combined = f"{title} {summary}".lower()
                if kw_lower and not any(k in combined for k in kw_lower):
                    continue

                published = parse_to_iso_utc(
                    entry.get("published") or entry.get("updated") or entry.get("published_parsed"),
                    fetched_at,
                )
                raw_entries[vid] = {
                    "id": vid,
                    "title": title[:220],
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "embed_url": f"https://www.youtube.com/embed/{vid}",
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    "channel": name,
                    "source": "YouTube RSS",
                    "tool_group": infer_tool_group(f"{title} {summary[:300]}", default_group="Claude"),
                    "language": detect_language(title, summary),
                    "duration_sec": 0,
                    "duration_text": "",
                    "is_short": False,
                    "views": 0,
                    "likes": 0,
                    "description": summary[:1000],
                    "chapters": extract_chapters(summary),
                    "transcript_snippet": "",
                    "tags": [name],
                    "published_at": published,
                    "fetched_at": fetched_at,
                }
        except Exception as exc:
            logger.warning("YouTube RSS fetch failed for '%s' (%s): %s", name, cid, exc)

    # Nếu có YOUTUBE_API_KEY, bổ sung duration/views/likes cho video RSS chỉ bằng 1 unit!
    api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if api_key and raw_entries:
        details_map = _fetch_video_details_batch(api_key, list(raw_entries.keys()))
        for vid, item in raw_entries.items():
            detail = details_map.get(vid)
            if not detail:
                continue
            snippet = detail.get("snippet") or {}
            content = detail.get("contentDetails") or {}
            stats = detail.get("statistics") or {}
            dur_sec = parse_iso8601_duration(content.get("duration"))
            item["duration_sec"] = dur_sec
            item["duration_text"] = format_duration(dur_sec)
            item["is_short"] = 0 < dur_sec <= 65
            item["views"] = int(stats.get("viewCount") or 0)
            item["likes"] = int(stats.get("likeCount") or 0)
            item["thumbnail"] = _pick_thumbnail(snippet.get("thumbnails") or {}, vid)
            if snippet.get("description"):
                item["description"] = snippet["description"][:1000]
                item["chapters"] = extract_chapters(snippet["description"])

    logger.info("YouTube RSS fetched %d keyword-matched videos across %d channels.", len(raw_entries), len(channels))
    return list(raw_entries.values())


def enrich_transcripts(candidates: list[dict[str, Any]], cfg: dict[str, Any]) -> None:
    """Thử lấy đoạn phụ đề đầu video (best-effort) để AI chấm điểm chống clickbait chính xác hơn."""
    if not cfg.get("enabled", True) or not candidates:
        return

    max_videos = int(cfg.get("max_videos", 20))
    max_chars = int(cfg.get("max_chars", 1500))

    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except Exception:
        logger.info("youtube-transcript-api not available; using title + description + chapters.")
        return

    fetched_count = 0
    for item in candidates[:max_videos]:
        vid = item["id"]
        langs = ["vi", "en"] if item.get("language") == "vi" else ["en", "vi"]
        try:
            # Hỗ trợ cả v1.x (instance.fetch) và v0.6.x (static get_transcript)
            if hasattr(YouTubeTranscriptApi, "get_transcript"):
                segments = YouTubeTranscriptApi.get_transcript(vid, languages=langs)
                text = " ".join(seg.get("text", "") for seg in segments)
            else:
                ytt = YouTubeTranscriptApi()
                fetched = ytt.fetch(vid, languages=langs)
                text = " ".join(getattr(seg, "text", "") for seg in fetched)

            clean = re.sub(r"\s+", " ", text).strip()
            if clean:
                item["transcript_snippet"] = clean[:max_chars]
                fetched_count += 1
        except Exception:
            # IP datacenter có thể bị chặn transcript -> bỏ qua êm, dùng description + chapters
            continue

    logger.info("Transcripts enriched for %d/%d candidates.", fetched_count, min(len(candidates), max_videos))


def fetch_all_videos(config: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Thu thập và gộp video từ YouTube Data API v3 + YouTube Channel RSS."""
    fetched_at = utc_now_iso()
    stats: dict[str, int] = {}

    api_videos = fetch_youtube_api(config.get("youtube_api", {}), fetched_at)
    stats["YouTube API"] = len(api_videos)

    rss_videos = fetch_youtube_rss(
        config.get("rss_channels", []),
        config.get("rss_keywords_filter", []),
        fetched_at,
    )
    stats["YouTube RSS"] = len(rss_videos)

    # Gộp & chống trùng theo video_id (ưu tiên bản từ YouTube API vì đủ metadata)
    merged: dict[str, dict[str, Any]] = {}
    for item in api_videos + rss_videos:
        vid = item.get("id")
        if vid and vid not in merged:
            merged[vid] = item

    return list(merged.values()), stats
