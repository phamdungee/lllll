#!/usr/bin/env node
/**
 * SCRIPT CHẨN ĐOÁN XÁC ĐỊNH: BỊ SHOPEE CHẶN HAY LỖI LOGIC MÔI TRƯỜNG
 * Hỗ trợ đọc Proxy từ file .env (SHOPEE_CHECK_BROWSER_PROXY, PROXY, FIXED_PROXY...)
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
console.log(`  BẮT ĐẦU CHẨN ĐOÁN CHO SĐT: ${testPhone}`);
if (configuredProxy) {
    console.log(`  🌐 PROXY ĐANG SỬ DỤNG từ .env: ${configuredProxy}`);
} else {
    console.log(`  ⚠️ KHÔNG CÓ PROXY trong .env (Dùng IP VPS trực tiếp)`);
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
    let playwrightOk = false;
    let playwrightError = null;

    // 1. KIỂM TRA MÔI TRƯỜNG RUNTIME & PLAYWRIGHT
    console.log('[1/3] Kiểm tra Môi trường Runtime & Playwright Browser...');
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
        await browser.close();
        playwrightOk = true;
        console.log('  ✔ Môi trường Playwright: HOẠT ĐỘNG BÌNH THƯỜNG' + (chromePath ? ` (Dùng ${chromePath})` : ''));
    } catch (err) {
        playwrightError = err.message;
        console.log(`  ❌ Môi trường Playwright LỖI: ${err.message}`);
    }

    // 2. KIỂM TRA PHẢN HỒI NGUYÊN BẢN TỪ SHOPEE API
    console.log('\n[2/3] Gửi Request kiểm tra trực tiếp tới Shopee API...');
    let shopeeHttpStatus = 0;
    let shopeeResponseBody = null;
    let shopeeError = null;

    try {
        const agent = getProxyAgent(configuredProxy);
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

    if (!playwrightOk && (playwrightError?.includes('EFTYPE') || playwrightError?.includes('Cannot find module'))) {
        console.log('\n🚨 KẾT LUẬN: LỖI LOGIC MÔI TRƯỜNG LOCAL / VPS!');
        console.log(`   Chi tiết lỗi: ${playwrightError}`);
        console.log('   -> Hướng giải quyết: Cài Google Chrome hệ thống hoặc cấu hình SHOPEE_CHROME_PATH.');
        return;
    }

    if (shopeeHttpStatus === 403 || shopeeHttpStatus === 429) {
        console.log('\n🛑 KẾT LUẬN: PROXY / IP VẪN BỊ SHOPEE CHẶN (HTTP 403 / 429)!');
        console.log(`   Proxy (${configuredProxy || 'IP VPS'}) đang bị Shopee từ chối.`);
        console.log('   -> Hướng giải quyết: Kiểm tra lại Proxy trong .env, đảm bảo Proxy còn sống và là IP Việt Nam.');
        return;
    }

    if (shopeeResponseBody && (shopeeResponseBody.error === 90309999 || shopeeResponseBody.error === '90309999' || shopeeResponseBody.error_msg?.includes('DataDome'))) {
        console.log('\n🛑 KẾT LUẬN: BỊ SHOPEE CHẶN CHỐNG SPAM (Mã 90309999 / DataDome Captcha)!');
        console.log('   Shopee phát hiện quá nhiều request từ Proxy/Session này.');
        console.log('   -> Hướng giải quyết: Đổi Proxy mới hoặc nạp Session Cookie mới vào DB.');
        return;
    }

    if (shopeeHttpStatus === 200 && shopeeResponseBody && shopeeResponseBody.data) {
        console.log('\n✅ KẾT LUẬN: THÀNH CÔNG! PROXY & SHOPEE API HOẠT ĐỘNG 100% BÌNH THƯỜNG!');
        console.log(`   Shopee Phản hồi HTTP 200 OK.`);
        console.log(`   Dữ liệu nhận được:`, JSON.stringify(shopeeResponseBody.data).slice(0, 150) + '...');
        return;
    }

    console.log(`\n⚠️ KẾT LUẬN KHÁC: HTTP Status = ${shopeeHttpStatus}, Lỗi = ${shopeeError || JSON.stringify(shopeeResponseBody)}`);
}

runDiagnostic();
