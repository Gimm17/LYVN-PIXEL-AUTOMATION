# LYVN Pixel Automation

Bot Telegram untuk otomatisasi klaim trial Gemini Pro 12 bulan (Google One AI Premium)
via browser Chrome — berjalan lokal di Windows, tanpa VPS.

## Fitur

- `/create` — daftarkan akun Google baru otomatis (fallback input nomor HP/OTP manual via Telegram) lalu langsung claim
- `/resume` — lanjutkan pendaftaran yang tertahan di tengah jalan
- `/login email|password|totp_secret` — tambahkan akun existing
- `/claim email` — claim trial untuk akun (retry otomatis + rotasi proxy)
- `/links` — semua URL checkout yang berhasil didapat
- `/accounts`, `/status` — daftar akun & kesehatan proxy

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

1. Salin `.env.example` → `.env`, lalu isi:
   - `TELEGRAM_BOT_TOKEN` — token dari @BotFather
   - `ADMIN_USER_IDS` — user ID Telegram Anda (dari @userinfobot)
   - `ENCRYPTION_KEY` — generate sekali dengan:
     ```bash
     python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
     ```
     ⚠️ Kalau dikosongkan, bot memakai key sementara per-sesi dan data akun tidak terbaca setelah restart.
2. Buat `proxies.txt` — satu proxy per baris, format apa pun dari:
   ```
   host:port
   host:port:user:pass
   user:pass@host:port
   socks5://user:pass@host:port
   ```
   Disarankan proxy **residensial** dengan sticky session per akun (Bright Data / IPRoyal / SOAX).
3. Jalankan smoke test stealth (membuka Chrome, cek anti-deteksi, tanpa menyentuh Google):
   ```bash
   python scripts\smoke_stealth.py
   ```
4. Jalankan bot:
   ```bash
   python main.py
   ```

## Urutan pemakaian pertama

1. `/start` di Telegram → cek menu.
2. Uji engine claim dengan **akun existing** Anda dulu (risiko nol):
   `/login akun_lama@gmail.com|password` → `/claim akun_lama@gmail.com`
3. Baru pilot pembuatan akun baru: `/create`
   (saat Google minta nomor/OTP, bot mengirim prompt — balas nomor SIM Anda atau kodenya).

## Troubleshooting

| Gejala | Solusi |
|---|---|
| `SessionNotCreatedException ... only supports Chrome version X` | Versi Chrome berubah — hapus folder `chrome_profiles/`, jalankan ulang (bot auto-deteksi versi). Pastikan Chrome terpasang di lokasi standar. |
| Pesan challenge tidak muncul | Challenge aktif hanya satu per sesi; jawab prompt yang muncul sebelum job berikutnya. |
| Semua attempt gagal | Cek screenshot + HTML di `logs/`; biasanya proxy mati atau keyword offer berubah — patch selector di `config.py`. |
| Data akun tak terbaca setelah restart | `ENCRYPTION_KEY` kosong saat data ditulis — isi key permanen di `.env` lalu daftarkan ulang akun. |

## Struktur singkat

- `core/` — proxy pool, penyimpanan akun terenkripsi Fernet
- `services/` — device profile Pixel 10 Pro, browser factory (undetected-chromedriver), login Google, pembuatan akun, klaim offer
- `handlers/` — perintah Telegram & jembatan challenge manual
