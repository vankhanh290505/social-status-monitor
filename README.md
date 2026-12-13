# Social Post Monitor

Bot Telegram theo dõi khả năng truy cập bài viết Facebook, Instagram và Threads.

## Instabox

1. Cài thư viện: `pip install -r requirements.txt`.
2. Trong `.env` hoặc biến môi trường, đặt `BOT_TOKEN` và `OWNER_ID` (ID Telegram riêng). Không commit token.
3. Chạy `python bot.py`. Nếu chưa có ID, nhắn `/start` và cấu hình lại OWNER_ID.
4. Gửi link bài viết, mỗi dòng một link. Dùng `/list` để xem trạng thái.

## Link hỗ trợ

- Facebook: `/posts/`, `/reel/`, `/videos/`, `/watch/?v=`, `/story.php?story_fbid=`, `/permalink.php?story_fbid=`, `/photo/?fbid=`, `/share/p/`, `/share/r/`, `/share/v/`, `fb.watch`.
- Instagram: `/p/`, `/reel/`, `/tv/`.
- Threads: `/@username/post/`, `/t/` trên threads.com hoặc threads.net.

Không theo dõi trang cá nhân. Link share cần chuyển hướng hợp lệ đến bài viết hoặc trả lỗi rõ ràng; không vượt yêu cầu đăng nhập/CAPTCHA. Link không đủ tín hiệu trả UNKNOWN.

## Lệnh

`/start`, `/add`, `/list`, `/check`, `/remove`, `/interval 15`, `/history`, `/pause`, `/resume`, `/stats`.

Bot xác nhận sau hai quan sát liên tiếp. UNKNOWN không ghi đè trạng thái đã xác nhận. DIE chỉ có nghĩa link không khả dụng từ môi trường kiểm tra, không khẳng định bài đã bị xóa. LIVE dựa trên metadata bài viết công khai, không bảo đảm mọi người đều xem được. Chu kỳ mặc định 15 giây, tối đa 30 link; có thể trễ. Khi nhận 403/429, tạm dừng truy cập nền tảng tối thiểu 5 phút. Chỉ theo dõi bài của bạn hoặc bài bạn được phép theo dõi.

Dữ liệu bài viết được lưu trong bảng SQLite mới, giữ nguyên danh sách và lịch sử trang cá nhân cũ trong database. Không cần xóa `.env` hoặc `monitor.db` khi cập nhật. Instabox cần chạy nền và có lưu trữ bền vững. Không chạy hai tiến trình cùng token. Chưa kiểm thử trực tiếp trên Instabox và các nền tảng.

## Tùy chọn kiểm tra Facebook bằng trình duyệt

Cài `pip install playwright`, đặt `BROWSER_CHECK=1` trong `.env`. Bot dùng Chromium có sẵn nếu tìm được trên PATH, hoặc chỉ định `CHROMIUM_PATH`. Nếu chưa có trình duyệt tương thích, cài `python -m playwright install chromium`. Bot sử dụng phiên công khai không đăng nhập, dừng khi bị giới hạn và không vượt CAPTCHA. Chế độ này chỉ dành cho Facebook, có thể mất lâu hơn chu kỳ 15 giây khi nhiều link. Xem bot.log để xác nhận khởi động Chromium. Chưa kiểm thử trực tiếp với Instabox.

## Nhiều người dùng, dữ liệu riêng

Giữ nguyên `OWNER_ID` của chủ bot ban đầu để giữ dữ liệu cũ. Thêm `OWNER_IDS=123456789,987654321` (các ID Telegram được phép dùng thêm, phân cách bằng dấu phẩy). Người mới nhắn `/start` để lấy ID, sau khi thêm ID và khởi động lại bot thì nhắn `/start` lần nữa. Mỗi người có database, danh sách, ghi chú, lịch sử, thông báo, trạng thái nhập liệu, chu kỳ và tạm dừng riêng; tối đa 30 link/người. Cùng một link có thể được thêm bởi hai người. Database chính giữ nguyên DB_PATH; người bổ sung dùng DB_PATH.user-ID.db. Không đổi OWNER_ID của dữ liệu cũ; xóa ID khỏi OWNER_IDS rồi khởi động lại để thu hồi quyền (không xóa dữ liệu). Các tiến trình kiểm tra dùng chung giới hạn truy cập và trình duyệt; nhiều link có thể làm chu kỳ thực tế dài hơn 15 giây. Chưa kiểm thử trực tiếp trên Instabox.
