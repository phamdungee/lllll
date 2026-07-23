#!/usr/bin/env node
/**
 * SCRIPT CHẨN ĐOÁN & KIỂM TRA ĐỊA CHỈ IP / PROXY THỰC TẾ
 * Giúp xem chi tiết IP công khai, Quốc gia, Nhà mạng (ISP) & Ping của Proxy đang dùng
 * Cách dùng: node diagnose_shopee.js [SĐT_CẦN_TEST]
 */

require('dotenv').config();
const axios = require('axios');
const path = require('path');
const fs = require('fs');
const { HttpsProxyAgent } = require('https-proxy-agent');
const { SocksProxyAgent } = require('socks-proxy-agent');

const testPhone = process.argv[2] || '0912345678';
const configuredProxy = process.env.SHOPEE_CHECK_BROWSER_PROXY
    || process.env.SHOPEE_CHECK_PROXY
    || process.env.FIXED_PROXY
    || process.env.PROXY
    || '';

console.log(`\n====================================================`);
console.log(`  CHẨN ĐOÁN & KIỂM TRA PROXY HỆ THỐNG`);
console.log(`  SĐT Test: ${testPhone}`);
if (configuredProxy) {
    console.log(`  🌐 PROXY TRONG .env: ${configuredProxy}`);
} else {
    console.log(`  ⚠️ KHÔNG CÓ PROXY TRONG .env (Đang dùng IP mặc định của VPS)`);
}
console.log(`====================================================\n`);

function getProxyAgent(proxyUrl) {
    if (!proxyUrl) return null;
    if (proxyUrl.startsWith('socks')) {
        return new SocksProxyAgent(proxyUrl);
    }
    return new HttpsProxyAgent(proxyUrl.startsWith('http') ? proxyUrl : `http://${proxyUrl}`);
}

async function runDiagnostic() {
    const agent = getProxyAgent(configuredProxy);

    // 0. KIỂM TRA IP THỰC TẾ QUA PROXY
    console.log('[0/3] Kiểm tra Địa chỉ IP Công khai & Ping qua Proxy...');
    let proxyPublicIp = 'N/A';
    let proxyCountry = 'N/A';
    let proxyIsp = 'N/A';
    let proxyPingMs = 0;
    let ipCheckOk = false;

    const ipStart = Date.now();
    try {
        const ipConfig = {
            timeout: 8000,
            validateStatus: () => true
        };
        if (agent) {
            ipConfig.httpAgent = agent;
            ipConfig.httpsAgent = agent;
            ipConfig.proxy = false;
        }

        const ipRes = await axios.get('http://ip-api.com/json/', ipConfig);
        proxyPingMs = Date.now() - ipStart;

        if (ipRes.data && ipRes.data.status === 'success') {
            proxyPublicIp = ipRes.data.query;
            proxyCountry = `${ipRes.data.country} (${ipRes.data.countryCode})`;
            proxyIsp = ipRes.data.isp || ipRes.data.org || 'N/A';
            ipCheckOk = true;

            console.log(`  ✔ PROXY HOẠT ĐỘNG!`);
            console.log(`    • IP Công Khai : ${proxyPublicIp}`);
            console.log(`    • Quốc gia     : ${proxyCountry}`);
            console.log(`    • Nhà mạng ISP : ${proxyIsp}`);
            console.log(`    • Độ trễ (Ping): ${proxyPingMs} ms`);
        } else {
            console.log(`  ❌ LỖI PROXY: Proxy không phản hồi dữ liệu IP.`);
        }
    } catch (err) {
        console.log(`  ❌ LỖI KẾT NỐI PROXY: ${err.message}`);
        console.log(`     (Hãy kiểm tra lại định dạng IP:Port hoặc User:Pass của Proxy)`);
    }

    // 1. KIỂM TRA MÔI TRƯỜNG RUNTIME & PLAYWRIGHT
    console.log('\n[1/3] Kiểm tra Playwright Browser với Proxy...');
    let playwrightOk = false;
    let playwrightError = null;

    try {
        let playwright = require('playwright-core');
        let chromePath = process.env.SHOPEE_CHROME_PATH || '';
        let options = { headless: true };
        
        const commonPaths = [
            'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
            'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
            'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
            '/usr/bin/google-chrome'
        ];
        for (const p of commonPaths) {
            if (fs.existsSync(p)) {
                chromePath = p;
                break;
            }
        }
        if (chromePath) options.executablePath = chromePath;
        if (configuredProxy) options.proxy = { server: configuredProxy };

        const browser = await playwright.chromium.launch(options);
        const context = await browser.newContext();
        const page = await context.newPage();

        // Kiểm tra IP mà Chrome thực sự đi ra ngoài
        let browserPublicIp = '';
        try {
            await page.goto('https://api.ipify.org?format=json', { timeout: 10000 });
            const content = await page.textContent('body');
            const json = JSON.parse(content);
            browserPublicIp = json.ip;
        } catch (_) {}

        await browser.close();
        playwrightOk = true;
        console.log('  ✔ Môi trường Playwright Chrome: HOẠT ĐỘNG THÀNH CÔNG');
        if (browserPublicIp) {
            console.log(`    • Chrome IP Công Khai: ${browserPublicIp} ${browserPublicIp === proxyPublicIp ? '(KHỚP PROXY ✔)' : '(LỆCH IP ⚠️)'}`);
        }
    } catch (err) {
        playwrightError = err.message;
        console.log(`  ❌ Môi trường Playwright LỖI: ${err.message}`);
    }

    // 2. KIỂM TRA PHẢN HỒI NGUYÊN BẢN TỪ SHOPEE API
    console.log('\n[2/3] Gửi Request thử nghiệm qua Proxy tới Shopee API...');
    let shopeeHttpStatus = 0;
    let shopeeResponseBody = null;
    let shopeeError = null;

    try {
        const axiosConfig = {
            headers: {
                'Content-Type': 'application/json',
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'x-shopee-language': 'vi'
            },
            timeout: 12000,
            validateStatus: () => true
        };
        if (agent) {
            axiosConfig.httpAgent = agent;
            axiosConfig.httpsAgent = agent;
            axiosConfig.proxy = false;
        }

        const res = await axios.post(
            'https://shopee.vn/api/v4/account/get_user_login_methods',
            {
                phone: testPhone,
                scenario: 3,
                client_type: 1,
                support_login_methods: [1, 2, 4, 5, 7, 9, 11, 12, 13, 14]
            },
            axiosConfig
        );
        shopeeHttpStatus = res.status;
        shopeeResponseBody = res.data;
    } catch (err) {
        shopeeError = err.message;
    }

    // 3. KẾT LUẬN CHẨN ĐOÁN
    console.log('\n====================================================');
    console.log('                 KẾT QUẢ CHẨN ĐOÁN                  ');
    console.log('====================================================');

    if (!ipCheckOk) {
        console.log('\n❌ KẾT LUẬN: PROXY KHÔNG HOẠT ĐỘNG HOẶC SAI THÔNG TIN XÁC THỰC!');
        console.log('   -> Hướng giải quyết: Kiểm tra lại địa chỉ IP/Port và User/Password của Proxy trong .env.');
        return;
    }

    if (shopeeHttpStatus === 403 || shopeeHttpStatus === 429) {
        console.log('\n🛑 KẾT LUẬN: PROXY HIỆN TẠI VẪN BỊ SHOPEE CHẶN (HTTP 403 / 429)!');
        console.log(`   Proxy IP [${proxyPublicIp}] thuộc quốc gia [${proxyCountry}] bị Shopee chặn.`);
        console.log('   -> Hướng giải quyết: Đổi Proxy mới (Nên dùng Proxy Residential Việt Nam).');
        return;
    }

    if (shopeeResponseBody && (shopeeResponseBody.error === 90309999 || shopeeResponseBody.error === '90309999' || shopeeResponseBody.error_msg?.includes('DataDome'))) {
        console.log('\n🛑 KẾT LUẬN: BỊ SHOPEE CHẶN SPAM / DATADOME CAPTCHA (Mã 90309999)!');
        console.log('   -> Hướng giải quyết: Đổi Proxy mới hoặc nạp Session Cookie mới vào DB.');
        return;
    }

    if (shopeeHttpStatus === 200 && shopeeResponseBody && shopeeResponseBody.data) {
        console.log('\n✅ KẾT LUẬN: THÀNH CÔNG RỰC RỠ!');
        console.log(`   Proxy IP [${proxyPublicIp}] (${proxyCountry}) HOẠT ĐỘNG 100% HOÀN HẢO VOI SHOPEE!`);
        console.log(`   Dữ liệu Shopee trả về:`, JSON.stringify(shopeeResponseBody.data).slice(0, 150) + '...');
        return;
    }

    console.log(`\n⚠️ KẾT LUẬN KHÁC: HTTP Status = ${shopeeHttpStatus}, Lỗi = ${shopeeError || JSON.stringify(shopeeResponseBody)}`);
}

runDiagnostic();
