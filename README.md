# webcheck

## Chạy bot local trên Windows

Yêu cầu:

- Windows 10/11.
- Python 3.11.x, khuyến nghị 3.11.8.
- Khi cài Python, tick `Add python.exe to PATH`.

### Cách đơn giản nhất

Sau khi cài Python 3.11, chỉ cần nhấp đôi trái vào `bot.py`.

`bot.py` sẽ tự động:

- Mở cửa sổ CMD và giữ cửa sổ mở nếu có lỗi.
- Tạo `.venv` nếu chưa có.
- Cài thư viện trong `requirements.txt` nếu chưa cài hoặc file này vừa thay đổi.
- Kiểm tra/cài Chromium cho Playwright khi cần.
- Chạy bot bằng Python trong `.venv`.

Lần đầu cần mạng để tải thư viện. Các lần sau sẽ không tải lại nếu `requirements.txt` không thay đổi.

### Chạy thủ công bằng CMD

Không cần activate `.venv`. Mở CMD và chạy:

```cmd
cd /d "%USERPROFILE%\Downloads\Shopee-main cc"
python bot.py
```

Lệnh này cũng tự tạo/cập nhật môi trường khi cần. Muốn ép bỏ qua auto setup, chạy:

```cmd
set SHOPEE_SKIP_AUTO_SETUP=1
python bot.py
```

Bot local đọc cấu hình từ `.env` và chạy Telegram bằng polling, không cần `RENDER_EXTERNAL_URL`. File `.env` chứa token nên không đưa lên Git hoặc gửi cho người khác.

Nếu muốn chỉ định Chrome thủ công, thêm vào `.env`:

```env
SHOPEE_CHROME_PATH=C:\Program Files\Google\Chrome\Application\chrome.exe
```

## API cho bot Telegram

Các API mới dùng session Shopee đã lưu theo Telegram. Bot có 2 cách xác thực:

- Web/session cũ: gửi `Authorization: Bearer <telegram_session_token>`.
- Bot server: đặt env `BOT_API_TOKEN`, sau đó gửi `x-bot-api-token: <BOT_API_TOKEN>` và `telegramId` trong body/query.

### Check liên kết Shopee

`POST /api/shopee/account/check`

Body mẫu:

```json
{
  "telegramId": "123456789",
  "target": "0987654321",
  "allSessions": false
}
```

API sẽ tự chạy qua toàn bộ session trong data của Telegram đó cho tới khi có session check được, trả JSON gồm `result` và `attempts`.

### Đổi email Shopee

Start:

`POST /api/shopee/email/change/start`

```json
{
  "telegramId": "123456789",
  "accountId": "<account_id>",
  "newEmail": "mail@hotmail.com",
  "autoOtp": true,
  "mail": {
    "email": "mail@hotmail.com",
    "refreshToken": "M.C...",
    "clientId": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
  }
}
```

Hoặc login trực tiếp bằng dòng bot đã parse:

```json
{
  "telegramId": "123456789",
  "username": "shopee_user",
  "password": "plain_password",
  "spcF": "SPC_F=...",
  "newEmail": "mail@hotmail.com",
  "mail": {
    "email": "mail@hotmail.com",
    "refreshToken": "M.C...",
    "clientId": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
  }
}
```

Nếu auto OTP đọc được mail Microsoft Graph, API tự commit và trả `changed: true`. Nếu chưa đọc được OTP, API trả `change_id` để bot hỏi OTP.

Commit OTP:

`POST /api/shopee/email/change/commit`

```json
{
  "telegramId": "123456789",
  "change_id": "<change_id>",
  "otp": "123456"
}
```

## Bot commands

Env cần thêm cho `bot-16.py`:

- `WEBCHECK_API_BASE=https://<domain>/api`
- `WEBCHECK_BOT_API_TOKEN=<trùng BOT_API_TOKEN bên web>`
- `WEBCHECK_SESSION_TELEGRAM_ID=<telegram id đang có session web>` nếu muốn mọi user check SĐT bằng chung kho session.
- `KIOT_PROXY_KEYS=key1,key2` nếu muốn nạp sẵn key Kiot proxy qua env. Admin chính có thể thêm/xóa/kiểm tra key trực tiếp bằng nút `🔑 Proxy Kiot`; bot lưu ngay vào data.
- Tracking SPX/GHN mặc định lấy proxy active ngẫu nhiên từ `shopee_web.system_proxies.formattedProxy`, dùng lại trong `300` lượt quét rồi random lại. Có thể chỉnh bằng `TRACKING_PROXY_DB_NAME`, `TRACKING_PROXY_COLLECTION`, `TRACKING_PROXY_ROTATE_EVERY` và `TRACKING_USE_MONGO_PROXY`.

Luồng trong bot:

- Gửi trực tiếp một SĐT Việt Nam vào chat để bot tự gọi `/api/shopee/account/check`, giống cách bot tự quét mã vận đơn.
- Dùng nút kiểm tra SĐT/Shopee trong menu để nhập SĐT hoặc username Shopee. Bot không tự quét username từ tin nhắn thường.
- Admin dùng `/changemail` hoặc nút `📧 Change Mail`, rồi gửi nhiều dòng `TK|MK|SDT|SPC_F=...|mail|passmail|refresh|client_id`.
- Admin xem hàng chờ bằng `/changemail_status`.
- Admin chính quản lý Kiot proxy bằng nút `🔑 Proxy Kiot`: thêm key mới, kiểm tra key hết hạn/dùng được, lấy proxy mới, out proxy, xóa key.
- Check SĐT Shopee ưu tiên session cookie đầy đủ nhất trong `shopee_web.accounts`, dùng proxy active ngẫu nhiên từ `shopee_web.system_proxies`, và random lại sau `200` lượt. Có thể chỉnh bằng `SHOPEE_CHECK_PROXY_ROTATE_EVERY`; proxy cũ có thể được chọn lại.
