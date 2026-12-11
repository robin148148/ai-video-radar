# AI Video Radar — Săn Tip, Mẹo & Workflow YouTube Tự động

**AI Video Radar** là Webapp không máy chủ (**Zero-Server**) tự động quét YouTube mỗi sáng để săn lọc các video hướng dẫn, mẹo và thủ thuật thực chiến cho 5 từ khóa trọng tâm: **`#claude`**, **`#antigravity`**, **`#chatgpt`**, **`#codex`**, **`#cowork`** (cả tiếng Anh & tiếng Việt).

## Kiến trúc 3 tầng (0 đồng vận hành)
1. **GitHub Actions (`.github/workflows/yt-radar.yml`)**: Chạy tự động lúc **06:30 sáng giờ Việt Nam** (`23:30 UTC`) kết hợp **YouTube Data API v3** (~700/10.000 units miễn phí/ngày) + **YouTube Channel RSS Feed** + trích xuất mô tả/chapters/transcript.
2. **Gemini AI (`gemini-3.8-flash` → fallback `gemini-3.6-flash` → `gemini-3.5-flash-lite`)**: Tự động lọc video clickbait/đọc tin suông, chấm điểm 1–10 (chỉ giữ `>= 7`), phân nhóm 5 công cụ, tóm tắt tiếng Việt và rút gọn **3 mẹo cốt lõi** giúp đọc lướt 15 giây là nắm ý chính.
3. **GitHub Pages (`index.html`)**: Giao diện Single-File Mobile-First, thẻ Video 16:9, hỗ trợ **Xem nhanh ngay trên trang (YouTube Embed)**, lọc theo 5 từ khóa/ngôn ngữ/thời lượng, Dark/Light mode và lưu danh sách **Xem sau** (`LocalStorage`).

## Cấu hình GitHub Secrets
Trong **Settings → Secrets and variables → Actions**, thêm 2 khóa:
- `YOUTUBE_API_KEY`: API Key bật *YouTube Data API v3* trên Google Cloud Console.
- `GEMINI_API_KEY`: API Key từ [Google AI Studio](https://aistudio.google.com/apikey).

## Chạy thử cục bộ
```powershell
pip install -r requirements.txt
$env:YOUTUBE_API_KEY="your-youtube-key"
$env:GEMINI_API_KEY="your-gemini-key"
python scripts/main.py
# Mở trực tiếp index.html hoặc chạy: python -m http.server 8000
```
