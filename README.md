# GameFi News: web tin tự cập nhật + AI viết sẵn bài

Trang web tự gom tin **GameFi / Web3 game / crypto game** mỗi giờ, dùng **Gemini (miễn phí)** viết sẵn bài tiếng Việt ngắn (vừa 1 bài X). Bạn chỉ cần mở trang, đọc lại, bấm **Sao chép bài**, bấm **Mở ảnh** để lưu ảnh, rồi tự đăng.

Chi phí: **0đ** (GitHub Pages + GitHub Actions miễn phí cho repo public, Gemini free tier).

## Trang có gì
- Tab chủ đề: "GameFi / Web3 game" (nguồn chuyên GameFi) và "Tin crypto có nhắc tới game" (báo crypto chung, chỉ giữ tin có từ khóa game).
- Mỗi tin: ảnh, tiêu đề (bấm để mở bài gốc), tóm tắt, **bài AI viết sẵn** trong ô sửa được, bộ đếm ký tự theo cách X tính (chữ có dấu tính 2), nút Sao chép bài, Về bản AI, Mở ảnh.
- Bài bạn sửa được lưu trên trình duyệt của bạn.
- Ô tìm kiếm (gõ không dấu cũng được), lọc "Chỉ tin đã có bài".
- Trang tự làm mới mỗi 10 phút. Nguồn tin bị lỗi hiện ở cuối trang.

## Cài đặt (làm 1 lần, khoảng 10 phút, toàn bộ trên web github.com)
1. **Tạo repo mới**: github.com > New repository > tên `gamefi-news` > chọn **Public** > Create.
   (GitHub Pages miễn phí chỉ cho repo public. Khóa API vẫn an toàn vì nằm trong Secrets, không ai xem được.)
2. **Upload file**: trong repo bấm **Add file > Upload files**, kéo thả `build.py`, `template.html`, `feeds.json`, `requirements.txt`, `README.md`, `.gitignore` > Commit changes.
3. **Tạo workflow**: bấm **Add file > Create new file**, ô tên gõ đúng `.github/workflows/news.yml` (gõ dấu `/` sẽ tự tạo thư mục), dán toàn bộ nội dung file `news.yml` > Commit changes.
4. **Bật Pages**: Settings > Pages > Build and deployment > Source: chọn **GitHub Actions**.
5. **Thêm khóa Gemini**: Settings > Secrets and variables > Actions > New repository secret, Name `GEMINI_API_KEY`, Secret là key lấy ở https://aistudio.google.com/apikey (dùng chung key với bot X được).
6. **Chạy lần đầu**: tab Actions > `cap-nhat-tin-gamefi` > Run workflow. Chờ 1–2 phút, trang ở:
   `https://<tên-github-của-bạn>.github.io/gamefi-news/`

Sau đó trang tự cập nhật mỗi giờ (GitHub có thể trễ 5–30 phút).

## Tùy chỉnh
- **Nguồn tin / từ khóa**: sửa `feeds.json` (thêm link RSS vào `feeds`, thêm từ vào `keywords`). Chủ đề có `"filter": true` chỉ giữ tin chứa từ khóa.
- **Settings > Secrets and variables > Actions > Variables** (không bắt buộc):
  - `WRITE_MAX` (mặc định 10): số bài AI viết tối đa mỗi giờ.
  - `MAX_AGE_DAYS` (mặc định 7): giữ tin trong bao nhiêu ngày.
- **Giọng văn / độ dài bài**: sửa `POST_STYLE` trong `build.py`.

## Lưu ý
- AI chỉ viết lại từ tiêu đề + tóm tắt RSS. **Luôn đọc lại và đối chiếu bài gốc trước khi đăng**, nhất là số liệu, giá token.
- Bài viết đã có được dùng lại ở lần chạy sau (đọc từ `news.json` của chính trang), nên không tốn thêm lượt gọi Gemini.
- Ảnh thuộc bản quyền của báo gốc; nên ghi nguồn khi đăng kèm ảnh.
- Trang công khai (ai có link đều xem được) nhưng đã chặn Google index.
- GitHub tự tắt lịch chạy nếu repo không có commit nào trong 60 ngày (sẽ gửi email báo). Khi đó vào tab Actions bấm Enable workflow, hoặc commit 1 thay đổi nhỏ.

## Chạy thử trên máy (Windows, Python ≥ 3.10)
```
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
set GEMINI_API_KEY=key_của_bạn
python build.py
```
Mở `site\index.html` bằng trình duyệt.
