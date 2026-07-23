# Shopee Phone Check DataDome Fix — Bugfix Design

## Overview

API `POST /api/shopee/phone/check` luôn trả lỗi infrastructure thay vì kết quả kiểm tra thực tế.
Có ba nguyên nhân gốc liên kết nhau:

1. **`browser_unavailable`**: `hasUsableChromiumExecutable()` thất bại trên Windows vì không có biến
   môi trường tường minh chỉ đường dẫn Chromium và `playwright.chromium.executablePath()` chưa
   được thử đúng cách khi cache bị stale.

2. **`missing_cookie`**: Khi DB không có session có `SPC_ST=` và `options.cookieless` chưa được
   bật, hàm `fetchShopeeAccountWithPlaywright` guard-return ngay lập tức mà không thử cookieless mode.

3. **`90309999` (DataDome block)**: Dù browser đã có cookies, DataDome vẫn block vì context mới
   thiếu security cookies đầy đủ (đặc biệt `af-ac-enc-dat`, `SPC_F`) hoặc page chưa đủ settle
   time khi tái sử dụng từ page pool.

Chiến lược fix: (a) thêm `SHOPEE_CHROME_PATH` vào `.env` trỏ đúng Chromium; (b) bật
`SHOPEE_ACCOUNT_COOKIELESS_BROWSER=true` khi không có SPC_ST session; (c) re-inject cookies
sau khi navigate và tăng settle timeout để DataDome nhận diện context hợp lệ.

---

## Glossary

- **Bug_Condition (C)**: Tập điều kiện khiến API trả lỗi infrastructure thay vì kết quả Shopee thực tế
- **Property (P)**: API trả `{"success":true,...}` hoặc lỗi business Shopee (không phải infra error)
- **Preservation**: Các flow đang hoạt động (cache hit, health check, non-phone endpoints) phải giữ nguyên
- **DataDome**: Anti-bot service Shopee sử dụng; trả `error: 90309999` khi phát hiện bot
- **`fetchShopeeAccountWithPlaywright`**: Hàm trong `index.js` (~line 4284) dùng Playwright để gọi Shopee API từ trong browser context
- **`handleShopeeAccountCheckApi`**: Request handler (~line 8074) cho `/api/shopee/phone/check`
- **`resolveChromiumExecutablePath`**: Hàm tìm đường dẫn Chromium executable (~line 369)
- **`SHOPEE_ACCOUNT_BROWSER_FALLBACK`**: Env var bật/tắt Playwright browser path (default `true`)
- **`SHOPEE_ACCOUNT_COOKIELESS_BROWSER`**: Env var cho phép check không cần SPC_ST (default `false`)
- **cookieless mode**: Check Shopee API không cần session đăng nhập — chỉ dùng browser fingerprint

---

## Bug Details

### Bug Condition

Bug xảy ra khi cả ba điều kiện sau đều đúng:
- Server chạy trên Windows với Playwright đã cài nhưng không có biến môi trường chỉ đường dẫn Chromium
- Không có session Shopee nào trong DB có `SPC_ST=` trong cookie string
- Hoặc có session nhưng DataDome block sau nhiều retry vì cookies không được re-inject sau navigate

**Formal Specification:**
```
FUNCTION isBugCondition(request)
  INPUT: request là POST /api/shopee/phone/check với phone hợp lệ
  OUTPUT: boolean

  chromiumNotFound ← NOT hasUsableChromiumExecutable()
                     (vì không có SHOPEE_CHROME_PATH và playwright.chromium.executablePath() cache miss)
  
  noSpcStSession ← NOT EXISTS session IN DB WHERE session.cookieStr CONTAINS 'SPC_ST='
  
  cookielessDisabled ← SHOPEE_ACCOUNT_COOKIELESS_BROWSER = false
  
  datadomeBlock ← page.evaluate() trả step1.error = 90309999
                  SAU KHI retry loop (3 lần reload) đã cạn

  RETURN chromiumNotFound
      OR (noSpcStSession AND cookielessDisabled)
      OR datadomeBlock
END FUNCTION
```

### Examples

- **Ví dụ 1**: Server khởi động trên Windows, không có `SHOPEE_CHROME_PATH` → `chromiumExecutablePathCache.error` được set → `hasUsableChromiumExecutable()` trả `false` → `browserExecutableReady = false` → response `browser_unavailable:...`
- **Ví dụ 2**: DB có session nhưng tất cả thiếu `SPC_ST=` (chỉ có `SPC_EC`, `SPC_F`) → `fetchShopeeAccountWithPlaywright` guard check `!session.cookieStr.includes('SPC_ST=') && !options.cookieless` → trả ngay `missing_cookie`
- **Ví dụ 3**: Browser khởi động, page tải `shopee.vn`, cookies inject vào context → `page.evaluate()` fetch → DataDome nhận request thiếu `af-ac-enc-dat` thực sự hoặc context quá "sạch" → trả `90309999` → 3 lần reload vẫn 90309999 vì cùng một context
- **Edge case**: Page từ pool được reuse mà lần trước đã bị DataDome block → reuse mà không clear cookies → tiếp tục bị block

---

## Expected Behavior

### Preservation Requirements

**Unchanged Behaviors:**
- Cache hit logic: nếu check kết quả đã có trong in-memory cache hoặc Supabase, trả về ngay không gọi API
- `GET/POST /api/shopee/account/check` và các endpoint Shopee khác không bị thay đổi hành vi
- Response format `{"success":true,"result":{...},"session":{...},"attempts":[...]}` giữ nguyên
- Nếu Shopee trả lỗi business (tài khoản không tồn tại, không đăng ký Shopee, v.v.) vẫn propagate đúng
- Health check endpoint `/api/health` tiếp tục hoạt động bình thường

**Scope:**
Mọi request không đi qua `fetchShopeeAccountWithPlaywright` (direct HTTP axios path, cache path, non-phone endpoints) phải giữ nguyên hành vi. Fix chỉ nhắm vào:
- Cấu hình `.env` (thêm biến mới, không xóa biến cũ)
- Logic cookie re-injection trong `fetchShopeeAccountWithPlaywright`
- Logic cookieless fallback trong `handleShopeeAccountCheckApi`

---

## Hypothesized Root Cause

1. **Chromium Path Not Configured (Windows)**:
   `resolveChromiumExecutablePath` thử các path Linux hardcoded (`/usr/bin/google-chrome-stable`, v.v.) rồi mới thử `playwright.chromium.executablePath()`. Trên Windows, các Linux path đều fail. Playwright bundled Chromium có thể ở đường dẫn khác (`.venv\...` hoặc `AppData`). Không có `SHOPEE_CHROME_PATH` trong `.env` → tất cả path thử đều fail → `chromiumExecutablePathCache.path = ''` → `hasUsableChromiumExecutable()` trả `false`.

2. **Cookieless Mode Disabled by Default**:
   `SHOPEE_ACCOUNT_COOKIELESS_BROWSER` mặc định `false`. Khi DB không có session với `SPC_ST=`, `fetchShopeeAccountWithPlaywright` bị guard ngay dòng đầu: `if (!session?.cookieStr || (!session.cookieStr.includes('SPC_ST=') && !options.cookieless))`. Kết quả: `missing_cookie` ngay lập tức.

3. **Cookies Không Được Re-inject Sau Navigate**:
   Khi page đã trong pool và được reuse (`isReusedPage = true`), khối `if (!isReusedPage)` bỏ qua việc inject cookies. Nếu context đã bị DataDome mark, cookies cũ không còn hiệu lực nhưng không được refresh.

4. **Retry Reload Không Đủ để Reset DataDome**:
   Retry loop gọi `page.reload()` trong cùng một context/page. DataDome track browser fingerprint và session cookie đặc biệt của nó qua `Set-Cookie` sau block response. Reload đơn thuần trong cùng context không reset DataDome state. Cần: navigate sang URL khác (reset path) + re-inject cookies + settle time dài hơn.

5. **`SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT` Quá Ngắn**:
   `.env` set `SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT=3000` (3 giây). Với connection chậm, DataDome JavaScript chưa kịp initialize và inject fingerprint cookies vào document trước khi `page.evaluate()` được gọi.

---

## Correctness Properties

Property 1: Bug Condition — Browser Check Trả Kết Quả Thực Tế

_For any_ request `POST /api/shopee/phone/check` với phone hợp lệ mà hiện tại rơi vào bug condition
(browser_unavailable, missing_cookie, hoặc 90309999 sau retry), server sau khi fix SHALL trả về
response không phải infrastructure error — tức là `success: true` với `result.exists` = true/false,
hoặc lỗi business Shopee (ví dụ: tài khoản không tồn tại theo Shopee).

**Validates: Requirements 2.1, 2.2, 2.3, 2.4**

Property 2: Preservation — Các Flow Hiện Đang Hoạt Động Không Bị Thay Đổi

_For any_ request mà KHÔNG rơi vào bug condition (cache hit, health check, direct HTTP path thành
công, endpoint khác), server sau khi fix SHALL produce kết quả giống hệt với server chưa fix —
cùng response format, cùng HTTP status, cùng logic xử lý lỗi business.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5**

---

## Fix Implementation

### Changes Required

**File**: `.env`

**Specific Changes**:
1. **Thêm `SHOPEE_CHROME_PATH`**: Trỏ đến Chromium executable của Playwright trên Windows.
   Playwright-core lưu Chromium tại đường dẫn từ `playwright.chromium.executablePath()`.
   Cần chạy `node -e "const {chromium} = require('playwright-core'); console.log(chromium.executablePath())"` để lấy path thực tế.

2. **Thêm `SHOPEE_ACCOUNT_BROWSER_FALLBACK=true`**: Đảm bảo browser fallback luôn bật (hiện đã là default true, nhưng tường minh hóa).

3. **Thêm `SHOPEE_ACCOUNT_COOKIELESS_BROWSER=true`**: Cho phép check không cần SPC_ST.

4. **Thêm `SHOPEE_ACCOUNT_BROWSER_SESSIONS=3`**: Tường minh hóa số browser sessions.

5. **Thêm `SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT=5000`**: Tăng từ 3000 lên 5000ms để DataDome JS có thời gian khởi tạo đầy đủ.

6. **Thêm `SHOPEE_ACCOUNT_FULL_API_TIMEOUT=90000`** và **`SHOPEE_ACCOUNT_CANDIDATE_TIMEOUT=85000`**: Tăng timeout để không cắt ngang khi settle time lớn hơn.

---

**File**: `index.js`

**Function**: `fetchShopeeAccountWithPlaywright` (~line 4307)

**Specific Changes**:

7. **Re-inject cookies vào context sau khi navigate**: Sau khối `if (!isShopeeBrowserOrigin(page.url()))`,
   thêm re-injection toàn bộ cookies vào `context` và đợi thêm settle time. Điều này đảm bảo
   `SPC_ST`, `SPC_F`, `csrftoken` luôn có trong browser context trước khi `page.evaluate()` được gọi,
   bất kể page có được reuse từ pool hay không.

   ```javascript
   // Re-inject cookies sau navigate để đảm bảo DataDome nhận đủ security tokens
   try {
       const cookieEntries = Object.entries(parseCookieString(session.cookieStr));
       const playCookies = cookieEntries
           .filter(([, v]) => v)
           .map(([name, value]) => ({
               name,
               value: String(value),
               domain: '.shopee.vn',
               path: '/',
               sameSite: 'Lax'
           }));
       if (playCookies.length) await context.addCookies(playCookies).catch(() => {});
   } catch (_) {}
   if (!page.isClosed()) await page.waitForTimeout(500).catch(() => {});
   ```

8. **Cải thiện retry logic**: Trong retry loop, thay vì chỉ `page.reload()`, navigate sang URL khác
   rồi quay lại để force DataDome reset context, re-inject cookies, và tăng settle timeout lên 3000ms
   cho mỗi retry.

---

## Testing Strategy

### Validation Approach

Two-phase: trước tiên chạy test trên code CHƯA FIX để confirm bug tồn tại (exploration),
sau đó apply fix và verify cả hai properties.

### Exploratory Bug Condition Checking

**Goal**: Confirm rằng `POST /api/shopee/phone/check` với phone hợp lệ trả lỗi infra (không phải kết quả Shopee) trên code chưa fix.

**Test Plan**: Start server → POST phone/check → assert response là infra error.

**Test Cases**:
1. **Browser Unavailable Test**: Gọi endpoint khi `SHOPEE_CHROME_PATH` chưa set → expect `browser_unavailable` hoặc `missing_cookie` (sẽ FAIL sau fix)
2. **DataDome Block Test**: Khi browser chạy được nhưng không có cookie re-inject → expect `90309999` trong `attempts` (sẽ FAIL sau fix)
3. **Missing Cookie Test**: Khi DB session thiếu `SPC_ST=` và `cookieless=false` → expect `missing_cookie` (sẽ FAIL sau fix)

**Expected Counterexamples**:
- Response `{"success":false,"error":"browser_unavailable:..."}` hoặc `{"success":false,"error":"missing_cookie"}` hoặc `"90309999"`

### Fix Checking

**Goal**: Verify rằng với bug condition inputs, server sau fix trả kết quả thực tế.

**Pseudocode:**
```
FOR ALL request WHERE isBugCondition(request) DO
  response ← POST /api/shopee/phone/check (fixed server)
  ASSERT response.success = true
      OR response.error MATCHES /account_not_exist|not_registered|shopee_business_error/
      // NOT: browser_unavailable, missing_cookie, 90309999
END FOR
```

### Preservation Checking

**Goal**: Verify rằng với non-bug-condition inputs, server fixed trả kết quả giống server gốc.

**Pseudocode:**
```
FOR ALL request WHERE NOT isBugCondition(request) DO
  ASSERT fixed_server(request) = original_server(request)
END FOR
```

**Test Cases**:
1. **Cache Preservation**: Check cùng phone 2 lần → lần 2 phải trả cache result nhanh (< 100ms)
2. **Health Check Preservation**: `GET /api/health` phải tiếp tục trả 200 OK sau fix
3. **Response Format Preservation**: Khi `success:true`, shape `{result, session, attempts}` phải giữ nguyên
4. **Business Error Preservation**: Shopee business errors (account not found, etc.) phải propagate đúng, không bị wrap sai

### Unit Tests

- Test `resolveChromiumExecutablePath` với `SHOPEE_CHROME_PATH` được set → phải trả path đúng
- Test `fetchShopeeAccountWithPlaywright` với mock context: verify `addCookies` được gọi sau navigate
- Test `isBugCondition` logic: `missing_cookie` khi không có SPC_ST và cookieless=false

### Property-Based Tests

- Generate nhiều phone numbers (valid format 10 số VN) → tất cả đều phải nhận response không phải infra error sau fix
- Generate nhiều cookie strings (có/không có SPC_ST) → với cookieless=true, không còn `missing_cookie`

### Integration Tests

- Start server với config fix → POST phone/check → assert không phải infra error
- Start server → kiểm tra health → thay đổi config → kiểm tra health lại → health vẫn OK
- POST phone/check 2 lần cùng phone → assert lần 2 là cache hit
