# Bugfix Requirements Document

## Introduction

API endpoint `POST /api/shopee/phone/check` không trả về kết quả thực tế khi kiểm tra số điện thoại Shopee.
Dù browser Playwright đang chạy real Chromium (có khả năng bypass DataDome) và DB có session hợp lệ
(`SPC_ST=` + `is_login: true`), kết quả luôn là lỗi infrastructure: `90309999` (DataDome block),
`missing_cookie`, hoặc `browser_unavailable`.

Lỗi này chặn hoàn toàn chức năng kiểm tra tài khoản Shopee qua số điện thoại, ảnh hưởng đến
toàn bộ flow sử dụng endpoint này.

---

## Bug Analysis

### Current Behavior (Defect)

1.1 WHEN `POST /api/shopee/phone/check` được gọi với body `{"phone":"<số_hợp_lệ>","timeoutMs":60000}`
VÀ `SHOPEE_ACCOUNT_BROWSER_FALLBACK` mặc định là `true` nhưng không có biến `.env` tường minh
THEN server trả về `{"success":false,"error":"browser_unavailable:..."}` vì `hasUsableChromiumExecutable()` thất bại do đường dẫn Chromium không được cấu hình rõ ràng.

1.2 WHEN Playwright browser khởi động được VÀ `page.evaluate()` gọi `fetch()` đến `shopee.vn/api/v4/account/basic/check_account_exist`
THEN Shopee trả về `{"error":90309999}` (DataDome anti-bot block) dù context browser đã có cookies.

1.3 WHEN không có session nào trong DB có `SPC_ST=` trong cookie
THEN `fetchShopeeAccountWithPlaywright` trả về `{"success":false,"error":"missing_cookie"}` ngay lập tức vì check `session.cookieStr.includes('SPC_ST=')` thất bại và `options.cookieless` chưa được bật.

1.4 WHEN DataDome block xảy ra VÀ retry loop (3 lần, mỗi lần reload page) được thực thi
THEN vẫn trả về `90309999` vì reload page đơn thuần không đủ để reset DataDome fingerprint trong cùng một browser context.

### Expected Behavior (Correct)

2.1 WHEN `POST /api/shopee/phone/check` được gọi VÀ Chromium executable tồn tại trên máy
THEN server SHALL phát hiện Chromium executable thành công và tiến hành check qua browser.

2.2 WHEN browser context được tạo và page navigate đến `shopee.vn` VÀ cookies được inject đầy đủ (bao gồm `SPC_ST`, `SPC_F`, `csrftoken`)
THEN `fetch()` gọi từ `page.evaluate()` SHALL bypass DataDome và trả về response hợp lệ từ Shopee API (`error: 0` hoặc lỗi business như tài khoản không tồn tại).

2.3 WHEN không có session có `SPC_ST=` nhưng Playwright browser khả dụng
THEN server SHALL thử check ở chế độ cookieless (không cần `SPC_ST=`) thay vì trả ngay `missing_cookie`.

2.4 WHEN `90309999` xảy ra VÀ retry được thực hiện
THEN mỗi retry SHALL re-inject toàn bộ cookies vào context, navigate đến origin mới, và đợi settle đủ lâu để DataDome fingerprint được reset.

### Unchanged Behavior (Regression Prevention)

3.1 WHEN check thành công qua bất kỳ session nào
THEN server SHALL CONTINUE TO trả về response `{"success":true,"result":{...}}` với đầy đủ thông tin tài khoản như hiện tại.

3.2 WHEN `POST /api/shopee/phone/check` được gọi VÀ kết quả đã có trong cache hợp lệ
THEN server SHALL CONTINUE TO trả về cached result ngay lập tức mà không gọi lại Shopee API.

3.3 WHEN Playwright không khả dụng hoặc Chromium không tìm thấy
THEN server SHALL CONTINUE TO trả về lỗi rõ ràng `browser_unavailable` (không crash, không treo).

3.4 WHEN session cookie hết hạn hoặc không hợp lệ (Shopee trả lỗi business như `account_not_exist`)
THEN server SHALL CONTINUE TO trả về lỗi business Shopee một cách đúng đắn (không phải infra error).

3.5 WHEN các endpoint khác (`/api/health`, `/api/shopee/account/check`, v.v.) được gọi
THEN server SHALL CONTINUE TO hoạt động bình thường, không bị ảnh hưởng bởi fix này.
