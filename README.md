# Social Status Monitor

Bot Telegram riêng theo dõi khả năng truy cập link trang cá nhân Facebook, Instagram và Threads.

## Instabox

1. Tạo dự án mới từ repository này.
2. Cài thư viện: `pip install -r requirements.txt`.
3. Trong biến môi trường/secrets, đặt `BOT_TOKEN` bằng token bot mới từ BotFather. Không commit token vào GitHub.
4. Chạy `python bot.py`.
5. Nhắn `/start` để nhận ID Telegram của bạn nếu chưa cấu hình `OWNER_ID`.
6. Đặt `OWNER_ID` bằng ID đó và khởi động lại. Chỉ ID này được điều khiển bot.
7. Gửi link trang cá nhân, mỗi dòng một link. Dùng `/list` để xem kết quả.

Biến tùy chọn: `CHECK_INTERVAL=60`, `DB_PATH=monitor.db` (nên đặt ở vùng lưu trữ bền vững).

## Lệnh

`/start`, `/add`, `/list`, `/check`, `/remove`, `/interval`, `/history`, `/pause`, `/resume`, `/stats`.

Bot xác nhận trạng thái sau hai lần quan sát liên tiếp; trạng thái đầu tiên không tạo cảnh báo. UNKNOWN không ghi đè trạng thái đã xác nhận. DIE chỉ có nghĩa link không khả dụng từ nơi bot truy cập, không khẳng định tài khoản bị khóa/xóa. Không dùng cookie đăng nhập, không vượt CAPTCHA. Không hỗ trợ link share/bài viết. Giới hạn 30 link, chu kỳ mặc định 60 giây; có thể trễ khi mạng chậm. Khi nhận 403/429, tạm dừng truy cập nền tảng tối thiểu 5 phút. Chỉ theo dõi tài khoản của bạn hoặc tài khoản bạn được phép theo dõi.

Instabox cần hỗ trợ tiến trình chạy nền và lưu trữ bền vững. Nếu dự án bị ngủ bot không thể kiểm tra. Không chạy hai tiến trình cùng token/database. Chưa kiểm thử trực tiếp trên Instabox và các nền tảng.
