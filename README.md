# LYVN Pixel Automation

Bot Telegram lokal untuk menjalankan workflow browser milik operator melalui Chrome. Runtime mengelola akun terenkripsi, antrean job, profil Chrome per akun, challenge manual, proxy opsional, dan artefak debug yang disanitasi.

> Gunakan hanya untuk akun yang Anda miliki atau berwenang mengoperasikannya, dan patuhi ketentuan layanan tujuan. Hasil otomatisasi halaman eksternal tidak dijamin karena UI, kebijakan, serta kelayakan penawaran dapat berubah sewaktu-waktu.

## Persyaratan

- Windows dengan Google Chrome terpasang
- Python 3.10 atau versi kompatibel
- Bot Telegram dan ID akun admin
- Satu Fernet key permanen
- Proxy opsional; direct connection tetap didukung

## Instalasi lokal

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Isi `.env` secara lokal. Jangan kirim token, password, TOTP secret, atau Fernet key melalui chat.

```dotenv
TELEGRAM_BOT_TOKEN=token_bot_telegram
ADMIN_USER_IDS=123456789
ENCRYPTION_KEY=fernet_key_permanen
HEADLESS=1
MAX_RETRIES=3
MANUAL_TIMEOUT_SECONDS=300
MAX_BROWSER_WORKERS=1
DEBUG_ARTIFACT_RETENTION_DAYS=7
PROXY_COOLDOWN_SECONDS=90
PROXY_QUARANTINE_SECONDS=300
```

Generate `ENCRYPTION_KEY` satu kali lalu simpan dengan aman:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Startup berhenti jika token kosong, daftar admin kosong, Fernet key tidak valid, worker di luar rentang 1–4, atau retensi debug di luar rentang 1–30 hari. Mengganti atau kehilangan Fernet key membuat payload akun lama tidak dapat didekripsi.

## Penyimpanan dan migrasi

Data aktif berada di `data/accounts.db`. Email dinormalisasi untuk lookup; payload akun disimpan terenkripsi dengan Fernet. SQLite memakai transaksi, WAL, dan busy timeout agar update konkuren tetap konsisten.

Saat startup pertama setelah upgrade, `data/accounts.json` lama dipindahkan ke `data/accounts.json.migrated.bak`, diimpor secara atomik, lalu migration marker disimpan. Jika import gagal, file lama dikembalikan ke nama awal. Jangan menghapus backup sebelum akun di database baru sudah diverifikasi. Collision email setelah normalisasi menghentikan migrasi agar data tidak tertimpa.

File database, backup migrasi, `.env`, proxy, profil Chrome, extension proxy sementara, log, dan screenshot semuanya diabaikan Git.

## Proxy

Buat `proxies.txt` bila diperlukan, satu proxy per baris. Contoh format:

```text
host:port
host:port:user:password
user:password@host:port
http://user:password@host:port
https://user:password@host:port
socks5://host:port
```

| Jenis | Tanpa autentikasi | Dengan autentikasi | Transport Chrome |
|---|---:|---:|---|
| Direct | Ya | N/A | Tanpa proxy |
| HTTP | Ya | Ya | Argumen Chrome / extension per-job |
| HTTPS | Ya | Ya | Argumen Chrome / extension per-job |
| SOCKS5 | Ya | Tidak | Argumen Chrome; authenticated SOCKS5 gagal sebelum browser launch |
| Scheme lain | Tidak | Tidak | Ditolak eksplisit |

Credential HTTP/HTTPS tidak ditempatkan pada command line Chrome. Extension autentikasi dibuat di direktori sementara per job dan dibersihkan setelah penggunaan. Kemampuan ini divalidasi unit test; kompatibilitas akhir tetap bergantung pada provider. Kegagalan transport dapat memberi cooldown/quarantine, sedangkan error aplikasi non-transport tidak menghukum kesehatan proxy.

Gunakan `/netcheck` untuk menguji rute yang sedang dipilih tanpa membuka Google. Jika belum ada proxy, command melaporkan direct route. Jangan menganggap `/status` atau `/netcheck` sebagai jaminan bahwa situs tujuan akan menerima koneksi.

## Menjalankan dan memeriksa runtime

Smoke runtime sepenuhnya lokal—tidak membuka Google maupun Telegram:

```powershell
python scripts\smoke_runtime.py
```

Smoke Chrome membuka hanya `https://bot.sannysoft.com/`, memakai Chrome visible dan menyimpan `logs/smoke_stealth.png`:

```powershell
python scripts\smoke_stealth.py
```

Kemudian jalankan bot:

```powershell
python main.py
```

## Perintah Telegram

| Perintah | Fungsi |
|---|---|
| `/start`, `/help` | Bantuan |
| `/login email\|password\|totp` | Simpan akun existing; TOTP opsional |
| `/accounts` | Daftar akun tanpa menampilkan secret |
| `/account email` | Detail status satu akun tanpa secret |
| `/create` | Mulai workflow pembuatan akun yang dikelola sebagai job |
| `/resume email` | Lanjutkan identitas dan state akun incomplete yang tersimpan |
| `/claim email` | Jalankan discovery penawaran untuk akun tersimpan |
| `/links` | Tampilkan URL hasil yang tersimpan |
| `/status` | Ringkasan kesehatan pool proxy |
| `/netcheck` | Probe jaringan non-Google |
| `/jobs` | Daftar job di chat saat ini |
| `/cancel job_id` | Batalkan job milik user/chat tersebut dan tutup drivernya |
| `/answer job_id value` | Jawab challenge job milik user/chat tersebut |

Semua entry point administratif memverifikasi `ADMIN_USER_IDS`. Satu akun/profil hanya boleh memiliki satu job aktif. Challenge terikat pada kombinasi job, chat, dan user; jawaban lintas pemilik ditolak. Shutdown membatalkan challenge dan job aktif lalu menutup driver/worker.

`/resume` menggunakan identitas dan profil persisted, lalu merekonsiliasi state terhadap halaman aktual. Ia bukan restart dengan identitas baru dan tidak menjamin halaman eksternal masih menyediakan state yang sama.

## CAPTCHA dan challenge manual

CAPTCHA tidak diselesaikan atau dibypass oleh bot. Untuk challenge CAPTCHA, gunakan `HEADLESS=0`, selesaikan challenge langsung pada jendela Chrome lokal, lalu kirim `/answer job_id OK`. OTP dan nomor telepon harus dikirim hanya ke prompt job yang benar.

Bot mencoba mengirim screenshot challenge jika tersedia, kemudian fallback ke pesan teks jika upload foto gagal. Screenshot hanya membantu konteks; interaksi CAPTCHA tetap dilakukan pada browser visible. Timeout atau cancel membangunkan worker dan mempertahankan status job yang benar.

## Debug, keamanan, dan recovery

- HTML debug disanitasi sebelum ditulis; nilai password, token, dan authorization umum direduksi.
- Nama artefak tidak memuat email/job ID mentah. File `.html` dan `.png` yang dikenali dibersihkan setelah `DEBUG_ARTIFACT_RETENTION_DAYS`.
- Pesan error publik disanitasi dan error tak terduga tidak membocorkan detail internal.
- Password tetap dibutuhkan oleh Selenium selama proses; perlakukan mesin lokal dan profil Chrome sebagai data sensitif.
- Jika job macet, gunakan `/jobs`, lalu `/cancel job_id`. Jangan mematikan proses berulang kali saat Chrome masih menulis profile.
- Jika database tidak dapat didekripsi, pastikan Fernet key sama. Jangan membuat key pengganti untuk database lama.
- Jika migrasi gagal, periksa `accounts.json` dan `accounts.json.migrated.bak`; recovery manual harus mempertahankan keduanya sebelum mencoba ulang.

## Batas pengujian live

Automated verification tidak menghubungi Google atau Telegram. Live verification hanya dilakukan setelah operator mengisi `.env` dan credential pada mesin lokal serta memberi konfirmasi eksplisit. Gunakan satu akun existing milik operator, `HEADLESS=0`, jalankan `/netcheck` bila proxy tersedia, lalu verifikasi login dan discovery penawaran. Hentikan sebelum aktivasi, checkout, pembayaran, atau tindakan finansial apa pun.

Keberhasilan unit test dan smoke test tidak membuktikan login, selector, eligibility, atau penawaran Google yang sedang berlaku. Catat hasil live secara terpisah dari hasil automated verification.

## Struktur utama

- `core/account_repository.py` — SQLite terenkripsi dan migrasi legacy
- `core/job_manager.py` — antrean bounded, cancel, lifecycle driver
- `core/profile_paths.py` — key canonical, path opaque, profile lease
- `core/proxy_manager.py` — sticky selection dan health state
- `services/bridge_registry.py` — ownership challenge per job/chat/user
- `services/proxy_transport.py` — capability dan auth extension per-job
- `services/diagnostics.py` — sanitasi serta retensi artefak
- `handlers/` — command Telegram dan integrasi managed workflow
- `scripts/` — smoke runtime lokal dan browser diagnostic non-Google
