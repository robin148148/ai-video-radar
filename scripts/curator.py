"""
AI Video Radar - Gemini AI Video Curator.

Chấm điểm (1-10), loại bỏ video clickbait/tin tức suông, chỉ giữ video >= 7,
phân nhóm theo 5 từ khóa chính (Claude, Antigravity, ChatGPT, Codex, Cowork),
tóm tắt tiếng Việt và rút gọn 3 mẹo thực chiến cốt lõi.
Hỗ trợ retry với exponential backoff + fallback model 3.x an toàn.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from collections import defaultdict
from typing import Any

logger = logging.getLogger("yt_radar.curator")

VALID_TOOL_GROUPS = (
    "Claude",
    "Antigravity",
    "ChatGPT",
    "Codex",
    "Cowork",
)

VALID_FORMATS = (
    "Mẹo nhanh",
    "Workflow thực chiến",
    "Prompt & Cấu hình",
    "Deep Dive",
)

TOOL_ALIASES = {
    "claude": "Claude",
    "claude code": "Claude",
    "anthropic": "Claude",
    "antigravity": "Antigravity",
    "google antigravity": "Antigravity",
    "chatgpt": "ChatGPT",
    "openai": "ChatGPT",
    "gpt": "ChatGPT",
    "codex": "Codex",
    "openai codex": "Codex",
    "cowork": "Cowork",
    "claude cowork": "Cowork",
}


def _priority_score(item: dict[str, Any]) -> float:
    """Ưu tiên mạnh video Tiếng Việt; video nước ngoài chỉ lấy nguồn chất lượng cao cho NotebookLM."""
    views = max(0, int(item.get("views") or 0))
    likes = max(0, int(item.get("likes") or 0))
    base = math.log10(views + 10) * 2.0 + math.log10(likes + 10) * 1.2

    bonus = 0.0
    if item.get("language") == "vi":
        bonus += 5.0
    if item.get("chapters"):
        bonus += 1.5
    if item.get("transcript_snippet"):
        bonus += 1.0
    if item.get("source") == "YouTube RSS":
        bonus += 0.8
    if not item.get("is_short"):
        bonus += 0.6
    return base + bonus


def select_top_candidates(candidates: list[dict[str, Any]], max_candidates: int = 40) -> list[dict[str, Any]]:
    """Cân bằng ứng viên giữa 5 nhóm từ khóa để không bị 1 từ khóa lấn át."""
    if len(candidates) <= max_candidates:
        return sorted(candidates, key=_priority_score, reverse=True)

    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in candidates:
        by_group[item.get("tool_group", "Claude")].append(item)

    for grp in by_group:
        by_group[grp].sort(key=_priority_score, reverse=True)

    selected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    per_group = max(5, max_candidates // max(1, len(by_group)))

    for grp in by_group:
        for item in by_group[grp][:per_group]:
            if item["id"] not in seen_ids and len(selected) < max_candidates:
                selected.append(item)
                seen_ids.add(item["id"])

    if len(selected) < max_candidates:
        rest = [c for c in candidates if c["id"] not in seen_ids]
        rest.sort(key=_priority_score, reverse=True)
        for item in rest:
            if len(selected) >= max_candidates:
                break
            selected.append(item)
            seen_ids.add(item["id"])

    return selected


def _normalize_tool_group(raw: str | None, fallback: str) -> str:
    if raw:
        c = raw.strip()
        if c in VALID_TOOL_GROUPS:
            return c
        mapped = TOOL_ALIASES.get(c.lower())
        if mapped:
            return mapped
    return fallback if fallback in VALID_TOOL_GROUPS else "Claude"


def _normalize_format(raw: str | None, is_short: bool) -> str:
    if raw and raw.strip() in VALID_FORMATS:
        return raw.strip()
    return "Mẹo nhanh" if is_short else "Workflow thực chiến"


def _clean_tags(raw_tags: Any, fallback_tags: list[str]) -> list[str]:
    if isinstance(raw_tags, list):
        src = [str(t).strip() for t in raw_tags if str(t).strip()]
    elif isinstance(raw_tags, str):
        src = [t.strip() for t in raw_tags.split(",") if t.strip()]
    else:
        src = []
    if not src:
        src = [str(t).strip() for t in fallback_tags if str(t).strip()]

    out: list[str] = []
    seen: set[str] = set()
    for t in src:
        clean = re.sub(r"^#+", "", t).strip()[:24]
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            out.append(clean)
        if len(out) >= 3:
            break
    return out


def _is_transient_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    markers = (
        "503",
        "429",
        "500",
        "502",
        "504",
        "unavailable",
        "resource_exhausted",
        "deadline_exceeded",
        "overloaded",
        "high demand",
        "timeout",
        "timed out",
        "connection",
    )
    return any(m in msg for m in markers)


def _build_gemini_prompt(candidates: list[dict[str, Any]], min_score: int) -> str:
    compact = [
        {
            "id": c["id"],
            "title": c["title"],
            "channel": c["channel"],
            "tool_hint": c["tool_group"],
            "language": c["language"],
            "duration": c["duration_text"],
            "views": c["views"],
            "likes": c["likes"],
            "chapters": c.get("chapters", [])[:6],
            "description": (c.get("description") or "")[:450],
            "transcript": (c.get("transcript_snippet") or "")[:650],
        }
        for c in candidates
    ]

    return f"""Bạn là Biên tập viên Video AI thực chiến cho hệ thống "AI Video Radar" phục vụ **người dùng Việt Nam** (tập trung 5 công cụ: Claude, Antigravity, ChatGPT, Codex, Cowork).

NGUYÊN TẮC ƯU TIÊN NGÔN NGỮ:
- **Video Tiếng Việt (`language: "vi"`):** Đây là nội dung XEM CHÍNH cho người Việt. Ưu tiên giữ lại mọi video có hướng dẫn, mẹo, cách dùng thực tế rõ ràng (`score >= {min_score}`).
- **Video Tiếng nước ngoài (`language: "en"`):** Chỉ dùng làm **NGUỒN THAM KHẢO ĐƯA VÀO NOTEBOOKLM** để phân tích chuyên sâu thành bản tiếng Việt. Hãy chấm khắt khe hơn — chỉ giữ lại những video nước ngoài thực sự sâu sắc, nhiều kỹ thuật/workflow mới đáng đưa vào NotebookLM.

Nhiệm vụ của bạn khi thẩm định danh sách video YouTube bên dưới:
1. LOẠI BỎ TRIỆT ĐỂ:
   - Video clickbait, giật tít, chỉ đọc tin tức công nghệ hoặc phản ứng (reaction) mà KHÔNG có mẹo, thao tác, prompt hay workflow thực hành.
   - Video lạc đề (game, nhạc, phim, không gian văn phòng coworking truyền thống, khoa học viễn tưởng không liên quan AI).
2. CHẤM ĐIỂM `score` (số nguyên 1-10) dựa trên: tính ứng dụng thực tế, độ rõ ràng của hướng dẫn/workflow, và giá trị cho người dùng AI Việt Nam.
3. CHỈ GIỮ LẠI các video đạt `score >= {min_score}`.
4. PHÂN NHÓM CHÍNH XÁC mỗi video vào ĐÚNG 1 trong 5 `tool_group`:
   - "Claude" | "Antigravity" | "ChatGPT" | "Codex" | "Cowork"
5. PHÂN LOẠI `format` vào 1 trong 4 dạng:
   - "Mẹo nhanh" | "Workflow thực chiến" | "Prompt & Cấu hình" | "Deep Dive"
6. VIẾT TIẾNG VIỆT tự nhiên, súc tích:
   - `title`: Tiêu đề tiếng Việt gọn, rõ ý (không giật tít).
   - `summary_vi`: 2 câu súc tích video dạy gì (nếu là video nước ngoài, nêu rõ lý do đáng đưa vào NotebookLM phân tích).
   - `key_tips_vi`: Mảng 2 đến 3 gạch đầu dòng ngắn gọn, cụ thể các mẹo/ý chính trong video.
   - `apply_now_vi`: 1 câu gợi ý áp dụng ngay (nếu là video nước ngoài, gợi ý câu hỏi hay nên hỏi NotebookLM).
   - `tags`: Tối đa 3 từ khóa ngắn gọn (không dấu `#`).

ĐỊNH DẠNG JSON BẮT BUỘC:
{{
  "items": [
    {{
      "id": "giữ nguyên video id từ đầu vào",
      "title": "Tiêu đề gọn rõ bằng tiếng Việt",
      "tool_group": "Claude | Antigravity | ChatGPT | Codex | Cowork",
      "format": "Mẹo nhanh | Workflow thực chiến | Prompt & Cấu hình | Deep Dive",
      "score": 8,
      "summary_vi": "2 câu tóm tắt...",
      "key_tips_vi": ["Mẹo 1...", "Mẹo 2...", "Mẹo 3..."],
      "apply_now_vi": "1 câu gợi ý áp dụng ngay...",
      "tags": ["tag1", "tag2", "tag3"]
    }}
  ]
}}

DANH SÁCH VIDEO ỨNG VIÊN ({len(compact)} video):
{json.dumps(compact, ensure_ascii=False)}
"""


def _parse_json_response(raw_text: str) -> list[dict[str, Any]]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            data = json.loads(text[start : end + 1])
        else:
            raise
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("items", "videos", "results", "data"):
            if isinstance(data.get(key), list):
                return [x for x in data[key] if isinstance(x, dict)]
    return []


DEFAULT_OPENROUTER_MODELS = (
    # Tầng 2A: Miễn phí ($0) — ưu tiên gọi trước
    "openrouter/free",
    "google/gemma-4-31b-it:free",
    # Tầng 2B: Dự phòng trả phí siêu rẻ (~$0.0005-$0.001/lần) — đảm bảo 100% uptime
    "google/gemini-2.5-flash-lite",
    "openai/gpt-4o-mini",
)


def _call_openrouter_fallback(
    prompt: str,
    api_key: str,
    models: list[str] | tuple[str, ...] = DEFAULT_OPENROUTER_MODELS,
    app_title: str = "AI Video Radar",
    app_referer: str = "https://github.com/robin148148/ai-video-radar",
) -> tuple[str, str]:
    """Gọi OpenRouter (chuẩn OpenAI) làm tầng dự phòng khi toàn bộ model Gemini lỗi."""
    import requests

    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": app_referer,
        "X-Title": app_title,
    }
    last_exc: Exception | None = None

    for m_name in models:
        for attempt in range(1, 3):
            payload: dict[str, Any] = {
                "model": m_name,
                "messages": [
                    {
                        "role": "system",
                        "content": "Bạn là biên tập viên AI. Luôn trả về đúng một đối tượng JSON hợp lệ, không kèm giải thích ngoài JSON.",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.2,
            }
            if attempt == 1:
                payload["response_format"] = {"type": "json_object"}
            try:
                logger.info(
                    "Calling OpenRouter fallback (%s, attempt %d/2)...",
                    m_name,
                    attempt,
                )
                resp = requests.post(url, headers=headers, json=payload, timeout=120)
                if resp.status_code == 400 and attempt == 1 and "response_format" in payload:
                    logger.warning(
                        "OpenRouter model '%s' rejected response_format (400). Retrying without response_format...",
                        m_name,
                    )
                    continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    err_msg = f"HTTP {resp.status_code}: {resp.text[:300]}"
                    last_exc = RuntimeError(err_msg)
                    if attempt < 2:
                        logger.warning("OpenRouter '%s' transient error (%s). Retrying in 10s...", m_name, err_msg)
                        time.sleep(10)
                        continue
                    logger.warning("OpenRouter '%s' failed (%s). Trying next model...", m_name, err_msg)
                    break
                resp.raise_for_status()
                body = resp.json()
                choices = body.get("choices") or []
                content = ""
                if choices and isinstance(choices[0], dict):
                    content = str((choices[0].get("message") or {}).get("content") or "").strip()
                if not content:
                    raise RuntimeError(f"Empty content from OpenRouter model '{m_name}'")
                served_model = str(body.get("model") or m_name)
                return content, served_model
            except Exception as exc:
                last_exc = exc
                if _is_transient_error(exc) and attempt < 2:
                    logger.warning("OpenRouter '%s' transient error (%s). Retrying in 10s...", m_name, exc)
                    time.sleep(10)
                    continue
                logger.warning("OpenRouter '%s' failed (%s). Trying next model...", m_name, exc)
                break

    raise last_exc or RuntimeError("All OpenRouter fallback models failed.")


def fallback_curate(candidates: list[dict[str, Any]], min_score: int = 7, max_items: int = 24) -> list[dict[str, Any]]:
    """Chế độ dự phòng an toàn khi chạy thử cục bộ không có GEMINI_API_KEY."""
    selected = select_top_candidates(candidates, max_candidates=max_items)
    out: list[dict[str, Any]] = []

    for idx, c in enumerate(selected):
        views = int(c.get("views") or 0)
        score = 9 if (views >= 20000 or idx < 4) else (8 if (views >= 3000 or idx < 12) else max(7, min_score))
        desc = (c.get("description") or "").strip().replace("\n", " ")[:240]
        chapters = c.get("chapters") or []
        tips = chapters[:3] if chapters else [
            f"Xem hướng dẫn chi tiết trên kênh {c['channel']}.",
            f"Tập trung vào mẹo & quy trình áp dụng cho {c['tool_group']}.",
        ]
        out.append(
            {
                "id": c["id"],
                "title": c["title"],
                "url": c["url"],
                "embed_url": c["embed_url"],
                "thumbnail": c["thumbnail"],
                "channel": c["channel"],
                "source": c["source"],
                "tool_group": _normalize_tool_group(c.get("tool_group"), "Claude"),
                "format": "Mẹo nhanh" if c.get("is_short") else "Workflow thực chiến",
                "language": c.get("language", "en"),
                "duration_sec": int(c.get("duration_sec") or 0),
                "duration_text": c.get("duration_text") or "",
                "is_short": bool(c.get("is_short")),
                "views": views,
                "likes": int(c.get("likes") or 0),
                "score": score,
                "summary_vi": f"[Chế độ lọc thô - chưa qua Gemini AI] {desc or c['title']}",
                "key_tips_vi": tips,
                "apply_now_vi": f"Mở xem nhanh video để áp dụng mẹo thực chiến cho {c['tool_group']}.",
                "tags": _clean_tags(c.get("tags"), [c["tool_group"]]),
                "published_at": c["published_at"],
                "fetched_at": c["fetched_at"],
                "is_curated": False,
            }
        )

    out.sort(key=lambda x: (x["score"], x["views"]), reverse=True)
    return out


def curate_videos(
    candidates: list[dict[str, Any]],
    config: dict[str, Any],
    force_fallback: bool = False,
) -> tuple[list[dict[str, Any]] | None, bool]:
    """Lọc thô -> gọi Gemini AI (retry + fallback model 3.x) -> chuẩn hóa schema."""
    if not candidates:
        return [], True

    cur_cfg = config.get("curation", {})
    model_name = cur_cfg.get("model", "gemini-3.8-flash")
    fallback_models = cur_cfg.get("fallback_models", ["gemini-3.6-flash", "gemini-3.5-flash-lite"])
    models_to_try = list(dict.fromkeys([model_name] + list(fallback_models)))
    max_retries = max(1, int(cur_cfg.get("max_retries_per_model", 3)))
    max_candidates = int(cur_cfg.get("max_candidates", 40))
    min_score = int(cur_cfg.get("min_score", 7))

    shortlist = select_top_candidates(candidates, max_candidates=max_candidates)
    logger.info("Pre-filtered %d -> %d top videos for AI curation.", len(candidates), len(shortlist))

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    openrouter_models = list(cur_cfg.get("openrouter_models", DEFAULT_OPENROUTER_MODELS))

    if force_fallback or (not api_key and not openrouter_key):
        reason = "--no-ai flag" if force_fallback else "missing GEMINI_API_KEY and OPENROUTER_API_KEY"
        logger.warning("Running in safe fallback mode (%s). Output videos will have is_curated=false.", reason)
        return fallback_curate(shortlist, min_score=min_score), False

    try:
        prompt = _build_gemini_prompt(shortlist, min_score=min_score)
        raw_text = ""
        used_provider = ""
        gemini_exc: Exception | None = None

        if api_key:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            response = None
            used_model = model_name
            retry_delays = (5, 15, 30)

            for m_name in models_to_try:
                for attempt in range(1, max_retries + 1):
                    try:
                        logger.info(
                            "Calling Gemini API (%s, attempt %d/%d) with %d videos...",
                            m_name,
                            attempt,
                            max_retries,
                            len(shortlist),
                        )
                        response = client.models.generate_content(
                            model=m_name,
                            contents=prompt,
                            config=types.GenerateContentConfig(
                                response_mime_type="application/json",
                                temperature=0.2,
                            ),
                        )
                        used_model = m_name
                        break
                    except Exception as model_exc:
                        gemini_exc = model_exc
                        if _is_transient_error(model_exc) and attempt < max_retries:
                            wait_s = retry_delays[min(attempt - 1, len(retry_delays) - 1)]
                            logger.warning("Model '%s' hit transient error (%s). Retrying in %ds...", m_name, model_exc, wait_s)
                            time.sleep(wait_s)
                            continue
                        logger.warning("Model '%s' failed (%s). Trying next fallback model...", m_name, model_exc)
                        break
                if response is not None:
                    break

            if response is not None:
                raw_text = response.text or ""
                used_provider = f"Gemini ({used_model})"
                logger.info("Gemini API succeeded using model '%s'.", used_model)

        if not raw_text:
            if openrouter_key:
                logger.warning("Gemini unavailable (%s). Falling back to OpenRouter...", gemini_exc or "no GEMINI_API_KEY")
                raw_text, or_model = _call_openrouter_fallback(
                    prompt=prompt,
                    api_key=openrouter_key,
                    models=openrouter_models,
                    app_title="AI Video Radar",
                    app_referer="https://github.com/robin148148/ai-video-radar",
                )
                used_provider = f"OpenRouter ({or_model})"
                logger.info("OpenRouter API succeeded using model '%s'.", or_model)
            else:
                raise gemini_exc or RuntimeError("All configured Gemini models failed and OPENROUTER_API_KEY is not set.")

        raw_ai_items = _parse_json_response(raw_text)
        by_id = {c["id"]: c for c in shortlist}

        curated: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for ai_item in raw_ai_items:
            vid = str(ai_item.get("id") or "").strip()
            orig = by_id.get(vid)
            if not orig or vid in seen_ids:
                continue

            try:
                score = int(round(float(ai_item.get("score", 0))))
            except (TypeError, ValueError):
                score = 0
            if score < min_score:
                continue
            score = min(10, max(min_score, score))

            tips_raw = ai_item.get("key_tips_vi")
            if isinstance(tips_raw, list):
                tips = [str(t).strip() for t in tips_raw if str(t).strip()][:3]
            else:
                tips = []
            if not tips:
                tips = [f"Xem hướng dẫn chi tiết cách tối ưu {orig['tool_group']} trong video."]

            summary_vi = str(ai_item.get("summary_vi") or "").strip() or orig["title"]
            apply_now_vi = str(ai_item.get("apply_now_vi") or "").strip() or "Áp dụng ngay workflow này vào công việc AI hằng ngày."

            curated.append(
                {
                    "id": orig["id"],
                    "title": str(ai_item.get("title") or orig["title"]).strip()[:200],
                    "url": orig["url"],
                    "embed_url": orig["embed_url"],
                    "thumbnail": orig["thumbnail"],
                    "channel": orig["channel"],
                    "source": orig["source"],
                    "tool_group": _normalize_tool_group(ai_item.get("tool_group"), orig["tool_group"]),
                    "format": _normalize_format(ai_item.get("format"), bool(orig.get("is_short"))),
                    "language": orig.get("language", "en"),
                    "duration_sec": int(orig.get("duration_sec") or 0),
                    "duration_text": orig.get("duration_text") or "",
                    "is_short": bool(orig.get("is_short")),
                    "views": int(orig.get("views") or 0),
                    "likes": int(orig.get("likes") or 0),
                    "score": score,
                    "summary_vi": summary_vi,
                    "key_tips_vi": tips,
                    "apply_now_vi": apply_now_vi,
                    "tags": _clean_tags(ai_item.get("tags"), orig.get("tags", [])),
                    "published_at": orig["published_at"],
                    "fetched_at": orig["fetched_at"],
                    "is_curated": True,
                }
            )
            seen_ids.add(vid)

        # Sắp xếp ưu tiên video Tiếng Việt lên đầu, sau đó theo điểm AI và lượt xem
        curated.sort(key=lambda x: (1 if x["language"] == "vi" else 0, x["score"], x["views"]), reverse=True)
        logger.info(
            "AI (%s) curated %d videos (VI=%d, Foreign/NotebookLM=%d) with score >= %d.",
            used_provider,
            len(curated),
            sum(1 for x in curated if x["language"] == "vi"),
            sum(1 for x in curated if x["language"] != "vi"),
            min_score,
        )
        return curated, True

    except Exception as exc:
        logger.error("All AI providers (Gemini + OpenRouter) failed (%s). Preserving existing data/ untouched.", exc)
        return None, False
