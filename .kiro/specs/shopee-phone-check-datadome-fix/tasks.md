# Implementation Plan

- [x] 1. Write bug condition exploration test
  - **Property 1: Bug Condition** - Phone Check Returns Infrastructure Error
  - **CRITICAL**: This test MUST FAIL on unfixed code — failure confirms the bug exists
  - **DO NOT attempt to fix the test or the code when it fails**
  - **NOTE**: This test encodes the expected behavior — it will validate the fix when it passes after implementation
  - **GOAL**: Surface counterexamples that demonstrate the bug exists
  - **Scoped PBT Approach**: Scope to the concrete failing case — `POST /api/shopee/phone/check` với `{"phone":"0564265439","timeoutMs":60000}`
  - Start server: `node index.js` (background)
  - POST `http://localhost:8443/api/shopee/phone/check` body `{"phone":"0564265439","timeoutMs":60000}`
  - Assert rằng response KHÔNG là lỗi infrastructure: `browser_unavailable`, `missing_cookie`, `90309999`, `browser_missing_executable`
  - Ghi lại counterexample thực tế (ví dụ: `{"success":false,"error":"browser_unavailable:..."}`)
  - Run test on UNFIXED code (server chưa có `.env` fixes, chưa có code changes)
  - **EXPECTED OUTCOME**: Test FAILS — response là infra error, không phải kết quả Shopee (proves the bug exists)
  - Document counterexamples found: ghi lại error string thực tế để phân tích root cause
  - Mark task complete when test is written, run, and failure is documented
  - _Requirements: 1.1, 1.2, 1.3, 1.4_

- [-] 2. Write preservation property tests (BEFORE implementing fix)
  - **Property 2: Preservation** - Existing Working Behaviors Unchanged
  - **IMPORTANT**: Follow observation-first methodology
  - **Scoped to non-bug-condition inputs**: cache hits, health check, non-phone endpoints
  - Observe: `GET /api/health` trên unfixed server → record actual response
  - Observe: POST phone/check cùng phone 2 lần → record nếu lần 2 nhanh hơn (cache hit) trên unfixed server
  - Observe: Shopee business errors được propagate đúng format
  - Write property-based tests:
    - Test 1: `GET /api/health` SHALL trả HTTP 200 bất kể config thay đổi
    - Test 2: POST phone/check lần 2 (sau lần 1 thành công) SHALL trả `from_cache: true` hoặc response nhanh hơn đáng kể
    - Test 3: Response shape khi `success:true` SHALL có `result`, `session`, `attempts` fields
  - Run tests on UNFIXED code
  - **EXPECTED OUTCOME**: Tests PASS (confirms baseline behavior to preserve)
  - Mark task complete when tests are written, run, and passing on unfixed code
  - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5_

- [ ] 3. Fix for Shopee phone check DataDome block / browser_unavailable / missing_cookie

  - [~] 3.1 Detect Chromium executable path and add SHOPEE_CHROME_PATH to .env
    - Chromium path đã xác định: `C:\Users\Dũng\AppData\Local\ms-playwright\chromium-1228\chrome-win64\chrome.exe`
    - Thêm vào `.env`:
      ```
      SHOPEE_CHROME_PATH=C:\Users\Dũng\AppData\Local\ms-playwright\chromium-1228\chrome-win64\chrome.exe
      ```
    - Verify `resolveChromiumExecutablePath` sẽ hit `explicitPath` branch và trả path đúng
    - _Bug_Condition: isBugCondition(request) where chromiumNotFound = true_
    - _Expected_Behavior: hasUsableChromiumExecutable() trả true → browserExecutableReady = true_
    - _Requirements: 2.1_

  - [~] 3.2 Enable cookieless browser mode and set explicit browser config in .env
    - Thêm/cập nhật các biến sau trong `.env`:
      ```
      SHOPEE_ACCOUNT_BROWSER_FALLBACK=true
      SHOPEE_ACCOUNT_COOKIELESS_BROWSER=true
      SHOPEE_ACCOUNT_BROWSER_SESSIONS=3
      SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT=5000
      SHOPEE_ACCOUNT_FULL_API_TIMEOUT=90000
      SHOPEE_ACCOUNT_CANDIDATE_TIMEOUT=85000
      ```
    - `SHOPEE_ACCOUNT_COOKIELESS_BROWSER=true` fixes lỗi `missing_cookie` khi không có SPC_ST session
    - `SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT=5000` tăng settle time để DataDome JS init xong trước khi fetch
    - Timeout tăng để không cắt ngang khi settle time lớn hơn
    - _Bug_Condition: isBugCondition(request) where noSpcStSession=true AND cookielessDisabled=true_
    - _Expected_Behavior: cookieless check được thử thay vì trả ngay missing_cookie_
    - _Preservation: SHOPEE_BROWSER_FETCH_ENABLED và SHOPEE_LEGACY_API_FALLBACK giữ nguyên false_
    - _Requirements: 2.3_

  - [~] 3.3 Add cookie re-injection after page navigation in fetchShopeeAccountWithPlaywright
    - Mở `index.js`, tìm hàm `fetchShopeeAccountWithPlaywright` (~line 4284)
    - Tìm đoạn code:
      ```javascript
              if (!isShopeeBrowserOrigin(page.url())) {
                  await openShopeeAccountOrigin(page, options.originUrls || SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS);
              }
      ```
    - Thêm NGAY SAU đoạn trên (trước `const runAccountEvaluate = ...`):
      ```javascript
              // Re-inject toàn bộ cookies vào context sau navigate để đảm bảo SPC_ST, SPC_F, csrftoken
              // có trong browser trước khi page.evaluate() gọi fetch() — tránh DataDome block 90309999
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
    - Điều này re-inject cookies bất kể page có được reuse từ pool hay không
    - _Bug_Condition: isBugCondition(request) where datadomeBlock=true (cookies không đủ trong context)_
    - _Expected_Behavior: cookies đầy đủ trước fetch → DataDome nhận diện context hợp lệ_
    - _Preservation: Block try/catch đảm bảo không crash khi cookieStr rỗng (cookieless mode)_
    - _Requirements: 2.2, 2.4_

  - [~] 3.4 Improve retry logic in fetchShopeeAccountWithPlaywright to navigate away then back
    - Trong cùng hàm `fetchShopeeAccountWithPlaywright`, tìm retry loop (~line 4410):
      ```javascript
              for (let i = 0; i < retryDelays.length && isShopeeAccountBrowserApiRetryable(api); i++) {
                  await page.waitForTimeout(retryDelays[i]).catch(() => {});
                  if (page.isClosed()) break;
                  // Refresh nhẹ để bypass DataDome/Shopee security check
                  try {
                      await page.reload({ waitUntil: 'domcontentloaded', timeout: 10000 });
                      await settleShopeeAccountPage(page, 2000);
                  } catch (e) {
                      await openShopeeAccountOrigin(page, options.originUrls || SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS).catch(() => {});
                  }
                  if (page.isClosed()) break;
                  api = await runAccountEvaluate().catch(e => ({ step1: { error: 'retry_failed', error_msg: e.message } }));
              }
      ```
    - Thay bằng:
      ```javascript
              for (let i = 0; i < retryDelays.length && isShopeeAccountBrowserApiRetryable(api); i++) {
                  await page.waitForTimeout(retryDelays[i]).catch(() => {});
                  if (page.isClosed()) break;
                  // Navigate away → re-inject cookies → navigate back: reset DataDome fingerprint state
                  try {
                      await page.goto('about:blank', { waitUntil: 'load', timeout: 5000 }).catch(() => {});
                      // Re-inject cookies sau khi về blank để DataDome không track state cũ
                      try {
                          const retryEntries = Object.entries(parseCookieString(session.cookieStr));
                          const retryCookies = retryEntries
                              .filter(([, v]) => v)
                              .map(([name, value]) => ({
                                  name,
                                  value: String(value),
                                  domain: '.shopee.vn',
                                  path: '/',
                                  sameSite: 'Lax'
                              }));
                          if (retryCookies.length) await context.addCookies(retryCookies).catch(() => {});
                      } catch (_) {}
                      await openShopeeAccountOrigin(page, options.originUrls || SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS);
                      await settleShopeeAccountPage(page, 3000);
                  } catch (e) {
                      await openShopeeAccountOrigin(page, options.originUrls || SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS).catch(() => {});
                  }
                  if (page.isClosed()) break;
                  api = await runAccountEvaluate().catch(e => ({ step1: { error: 'retry_failed', error_msg: e.message } }));
              }
      ```
    - Navigate về `about:blank` trước khi navigate lại giúp DataDome không nhận diện đây là reload của cùng session
    - _Bug_Condition: isBugCondition(request) where datadomeBlock=true và retry không hiệu quả_
    - _Expected_Behavior: Ít nhất 1 trong 3 retry vượt qua DataDome sau khi reset state_
    - _Preservation: Logic vẫn break ngay khi api.step1.error = 0 (success case không bị chậm lại)_
    - _Requirements: 2.4_

  - [~] 3.5 Restart server and run smoke test
    - Kill server trên port 8443: `Stop-Process -Id (Get-NetTCPConnection -LocalPort 8443 -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess) -Force -ErrorAction SilentlyContinue`
    - Khởi động lại server: `node index.js` (background)
    - Đợi 4 giây
    - Test: `POST http://localhost:8443/api/shopee/phone/check` với `{"phone":"0564265439","timeoutMs":90000}`
    - Nếu vẫn lỗi infra: đọc kỹ `attempts` array để xác định bước nào thất bại

  - [~] 3.6 Verify bug condition exploration test now passes
    - **Property 1: Expected Behavior** - Phone Check Returns Real Shopee Result
    - **IMPORTANT**: Re-run the SAME test from task 1 — do NOT write a new test
    - POST phone/check với phone hợp lệ
    - **EXPECTED OUTCOME**: Test PASSES — response là `success:true` hoặc Shopee business error (không phải infra error)
    - Nếu fail: đọc `attempts` array trong response, kiểm tra bước nào còn lỗi, áp dụng thêm fix tương ứng từ danh sách Fix A–D trong bug description
    - _Requirements: 2.1, 2.2, 2.3, 2.4_

  - [~] 3.7 Verify preservation tests still pass
    - **Property 2: Preservation** - Existing Behaviors Unchanged
    - **IMPORTANT**: Re-run the SAME tests from task 2 — do NOT write new tests
    - Test: `GET /api/health` vẫn trả 200 OK
    - Test: Response format khi success vẫn có `result`, `session`, `attempts` fields
    - Test: Cache hit vẫn hoạt động (POST cùng phone 2 lần)
    - **EXPECTED OUTCOME**: Tests PASS — không có regression
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5_

- [~] 4. Checkpoint — Ensure all tests pass
  - Đảm bảo tất cả tests pass, ask the user if questions arise
  - Verify server chạy ổn định (không crash sau vài phút)
  - Verify `POST /api/shopee/phone/check` với nhiều phone numbers khác nhau đều trả kết quả thực tế
  - Document kết quả cuối cùng: error đã được fix, phase nào đã thực hiện
