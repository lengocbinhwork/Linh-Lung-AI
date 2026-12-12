# Guild AI Discord Bot (Multi-Character & SQLite WAL Edition)

Bot Discord đa nhân vật tích hợp Gemini AI (xoay vòng API key pool), bộ nhớ SQLite WAL nhẹ RAM, phân tích ảnh/GIF/link, nhắc lịch sự kiện bang hội và tự động sao lưu Google Drive.

## 1. Kiến trúc thư mục
- `main.py`: Điểm khởi chạy bot.
- `config.py`: Nạp `.env`, pool Gemini API key và hot-reload cấu hình `data/*.json` theo `mtime`.
- `utils.py`: Tiện ích thời gian (`Asia/Ho_Chi_Minh`), lọc rác tri thức, chặn tìm kiếm web rác, từ điển đồng nghĩa.
- `memory_engine.py`: SQLite WAL (`knowledge`, `member_profiles`, `short_memory`) + `rolling_summary` cục bộ (~450–600 ký tự).
- `ai_engine.py`: Gọi Gemini với fallback model & key pool, gửi Discord Webhook, tự học nền.
- `media_extractor.py`: Đọc ảnh đính kèm, sticker, GIF và trích xuất nội dung liên kết HTTP.
- `schedulers.py`: Vòng lặp chat tự động theo khung giờ, lịch sự kiện định kỳ và lễ Tết.
- `gdrive_sync.py`: Sao lưu nhật ký ngày, `data/*.json`, code và bản sao SQLite sạch (`sqlite3.Connection.backup()`).
- `bot.py`: Xử lý sự kiện Discord và hệ thống lệnh.
- `test_gemini_keys.py`: Kiểm tra nhanh toàn bộ Gemini API key trong `.env`.
- `data/`: Chứa `characters.json`, `events_data.json`, `guild_roles.json` (có thể chỉnh sửa nóng).

## 2. Yêu cầu hệ thống
- Python 3.10 trở lên (khuyên dùng Ubuntu 22.04/24.04 LTS, RAM tối thiểu 1GB + Swap 2GB).
- Đã bật **Message Content Intent** trong Discord Developer Portal.

## 3. Cài đặt nhanh trên Ubuntu
```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip unzip
chmod +x install.sh
./install.sh
```
Sau đó mở `.env` điền `DISCORD_BOT_TOKEN`, `WATCH_CHANNEL_ID`, `ADMIN_USER_IDS`, `GEMINI_API_KEY_1` và URL Webhook của các nhân vật:
```bash
nano .env
./venv/bin/python3 test_gemini_keys.py
./venv/bin/python3 main.py
```

## 4. Chạy nền 24/7 bằng `systemd`
```bash
cat << EOF | sudo tee /etc/systemd/system/linhlung_bot.service
[Unit]
Description=Guild AI Discord Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$(whoami)
WorkingDirectory=$(pwd)
ExecStart=$(pwd)/venv/bin/python3 main.py
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now linhlung_bot
```

## 5. Danh sách lệnh Discord
- **Thành viên:** `!vaitro`, `!hoso [tên/phái]`, `!kienthuc [từ khóa]`
- **Quản trị / Lãnh đạo:** `!ghim <nội dung>`, `!syncevents`, `!syncknowledge`, `!synclog`, `!synccode`
