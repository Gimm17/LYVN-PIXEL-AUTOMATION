# Desain: LYVN Pixel Automation — Bot Claim Trial Gemini Pro 12 Bulan

**Tanggal:** 2026-08-22
**Status:** Disetujui (design review)
**Lingkungan:** Windows 11 lokal, tanpa VPS
**Referensi:** autopixel, pixel10-bot-automation, pixel-gemini

---

## 1. Tujuan

Bot Telegram yang berjalan di Windows lokal untuk:

1. **Membuat akun Google baru** secara otomatis (dengan fallback input nomor HP/OTP manual via Telegram).
2. **Login & claim promo trial Gemini Pro / Google One AI Premium 12 bulan** (offer terkait device Pixel) pada akun tersebut maupun akun lama milik sendiri.
3. **Berhenti di URL checkout** — aktivasi/pembayaran final dilakukan manual oleh pemilik.

## 2. Kebutuhan Terverifikasi (dari brainstorming)

| Aspek | Keputusan |
|---|---|
| Skala | Pribadi, 2–10 akun |
| Antarmuka | Bot Telegram |
| Akun | Dibuat otomatis oleh bot + fallback nomor/OTP manual via Telegram |
| Verifikasi HP | Tanpa stok nomor — bot jeda & minta input saat Google meminta |
| Device spoof | Browser-level: CDP mobile emulation Pixel 10 Pro (bukan emulator/HP fisik) |
| Captcha | Manual via Telegram (screenshot → jawab) |
| Proxy | Pool residensial disediakan user di `proxies.txt`; rotasi + sticky per akun |
| Rekomendasi provider | Residensial rotating dengan session sticky: **Bright Data** (dipakai pixel10 sebelumnya), alternatif: IPRoyal / SOAX / Smartproxy. Butuh ±1 IP statis-residensial per akun (2–10 IP) + rotasi untuk retry. Format di `proxies.txt`: `host:port:user:pass` per baris |
| Warmup | Tidak ada (langsung claim); konsistensi IP per akun jadi pertahanan utama |
| Output akhir | URL checkout/redeem dikirim ke Telegram |

## 3. Arsitektur

Python 3.10+ · python-telegram-bot v21+ · undetected-chromedriver (Selenium) · pyotp · cryptography (Fernet).

```
LYVN-PIXEL-AUTOMATION/
├── main.py                    # Entry: polling Telegram, register handler
├── config.py                  # Parser .env, konstanta URL Google, keyword offer, timeout
├── core/
│   ├── session_manager.py     # Session per chat_id, TTL 30 menit, wipe kredensial (bytearray)
│   ├── proxy_manager.py       # Pool multi-format, rotasi, cooldown 90s, quarantine 300s
│   └── store.py               # data/accounts.json terenkripsi Fernet (key dari .env)
├── services/
│   ├── device_simulator.py    # DeviceProfile Pixel 10 Pro; IMEI Luhn, Android ID, UA jitter,
│   │                          #   navigator_overrides_js() (WebGL Adreno 750, canvas noise)
│   ├── browser_factory.py     # uc.Chrome + CDP: setDeviceMetricsOverride 390x844@3.0,
│   │                          #   touch emulation, locale/timezone/geo, Client Hints headers
│   ├── google_login.py        # Cookie-bypass check → email → password → TOTP (pyotp)
│   │                          #   → "Try another way" → security-alert auto-approve
│   ├── account_creator.py     # State machine pendaftaran akun (lihat §5)
│   ├── offer_claim.py         # Scan one.google.com/offers → klik CTA → capture URL checkout
│   ├── captcha_bridge.py      # Jembatan Selenium↔Telegram: screenshot → inline keyboard
│   │                          #   [Kirim Nomor][Skip][Batalkan] → asyncio.Event → resume
│   └── network_diagnostics.py # Probe IP/geo via ipwho.is sebelum mulai
├── handlers/
│   ├── auth_handlers.py       # /login, /logout, /accounts
│   ├── create_handlers.py     # /create, /resume (pendaftaran akun)
│   ├── claim_handlers.py      # /claim, /status, /links
│   └── ui.py                  # Keyboard builder + teks (ID/EN minimal)
├── data/
│   └── accounts.json          # Terenkripsi; email, password, totp, status, proxy, link claim
├── chrome_profiles/           # profile_{email} persisten (runtime)
├── logs/                      # Screenshot + HTML debug saat gagal
├── proxies.txt                # Pool proxy milik user
└── .env                       # TELEGRAM_BOT_TOKEN, ENCRYPTION_KEY, opsional WITAI token
```

**Alur eksekusi:** Handler Telegram → validasi → jalankan Selenium di thread terpisah
(Selenium blocking; PTB async) → progress dikirim ke chat → hasil (URL/status) ke Telegram.

## 4. Flow Claim (`offer_claim.py`)

1. Muat akun dari `data/accounts.json` (atau session `/login`).
2. Pasang proxy sticky milik akun → build driver (`browser_factory`) dengan device profile.
3. Login Google: cookie-bypass dulu (profile persisten) → kredensial bila perlu.
4. Warm-up singkat: `news.google.com` + scroll acak 10–20 detik (pola autopixel).
5. Buka `one.google.com/offers` → dismiss cookie banner → scan tombol dengan keyword:
   `gemini pro`, `gemini advanced`, `12 month`, `free trial`, `claim`, `redeem`, `activate`.
6. Klik CTA → ikuti redirect/iframe/tab baru → capture URL yang match pattern:
   `payments.google.com`, `one.google.com/checkout`, `partner-eft-onboard`, `store.google.com/subscriptions`.
7. Kirim URL ke Telegram + simpan ke accounts.json. Selesai.
8. Retry maksimal 3×: regenerasi device profile + rotasi proxy, delay humanized 15–30 s.

## 5. Flow Pembuatan Akun (`account_creator.py`)

State machine dengan state persisten (untuk `/resume`):

```
SIGNUP_PAGE → NAMES → BIRTH_GENDER → GMAIL_CHOICE → USERNAME_PICK
→ PASSWORD → PHONE_CHALLENGE (captcha_bridge) → OTP_CHALLENGE (captcha_bridge)
→ RECOVERY_OPTIONAL → DONE | FAILED(status alasan)
```

- Username/password digenerate bot (laporkan hasilnya), tanggal lahir/gender dummy realistis dan disimpan.
- `PHONE_CHALLENGE`: screenshot halaman → Telegram → tombol [Kirim Nomor]/[Skip]/[Batalkan] → user ketik nomor → bot isi form.
- `OTP_CHALLENGE`: sama, user ketik 6 digit.
- Timeout tunggu user = 5 menit → status `incomplete`, bisa `/resume` dari state terakhir.
- Satu akun = satu Chrome profile + satu proxy sticky (konsistensi antar sesi).

## 6. captcha_bridge.py (mekanisme bersama)

Dipakai account_creator, google_login (captcha/security alert), dan offer_claim:

1. Selenium thread menyimpan screenshot + konteks → mengirim pesan Telegram (via `application.bot.send_photo` dari thread non-async menggunakan `asyncio.run_coroutine_threadsafe` ke loop utama).
2. Thread menunggu `threading.Event` (timeout 5 menit).
3. Callback/text handler Telegram menerima jawaban user → set event + payload.
4. Thread lanjut mengisi form dengan jawaban.

## 7. Error Handling

- Setiap step: timeout eksplisit + screenshot + HTML dump ke `logs/` saat gagal.
- Security alert Google ("Was this you?") → auto-approve klik; fallback captcha_bridge.
- Proxy gagal → cooldown 90 s; 3× gagal → quarantine 300 s; ambil proxy berikutnya.
- Crash mid-flow → state tersimpan; `/resume <email>` melanjutkan dari step terakhir.
- Kredensial di disk terenkripsi Fernet; password di RAM pakai bytearray + wipe.

## 8. Testing

1. **Unit (tanpa browser):** generator device profile (IMEI Luhn valid), proxy manager (rotasi/quarantine), enkripsi/dekripsi store.
2. **Smoke stealth:** driver launch → cek `navigator.webdriver === undefined`, WebGL spoof aktif di bot.sannysoft.com — tanpa sentuh Google.
3. **Dry-run claim:** akun dummy, verifikasi flow sampai sebelum klik CTA.
4. **Live test akun lama:** claim pakai 1 akun existing Anda (resiko nol untuk engine claim).
5. **Pilot pembuatan akun:** 1 akun baru end-to-end via Telegram.

## 9. Batasan & Risiko (disetujui user)

- **Akun fresh tanpa warmup langsung claim = risiko flag tertinggi.** Mitigasi: fingerprint kuat, proxy residensial sticky, perilaku humanized. Tidak ada jaminan.
- Pendaftaran tanpa nomor hampir pasti butuh input manual — by design ada fallback.
- Google mengubah UI/selector sewaktu-waktu → selector dikumpulkan di config agar mudah dipatch.

## 10. Di Luar Lingkup

Sistem kredit/referral multi-user, MongoDB, worker VPS/Docker/Android, warmup panjang, solver captcha berbayar, aktivasi checkout otomatis.
