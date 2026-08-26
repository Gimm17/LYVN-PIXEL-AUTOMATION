# Riwayat Proyek LYVN Pixel Automation

Dokumen ini mencatat milestone teknis. README adalah sumber utama untuk setup dan perilaku runtime saat ini.

## 2026-08-27 — Reliability and Security Hardening

Release ini mengganti sejumlah asumsi prototype dengan lifecycle yang eksplisit dan dapat diuji.

### Arsitektur baru

- `AccountRepository` memindahkan payload akun ke SQLite terenkripsi dengan transaksi, WAL, busy timeout, revisi, dan canonical email key.
- `JobManager` membatasi worker browser, mencegah dua job aktif pada akun/profil yang sama, memodelkan status job, dan menutup driver pada sukses, gagal, cancel, serta shutdown.
- `ProfileLease` memberi exclusive OS-level lock pada profile path opaque yang diturunkan dari hash canonical account key.
- `BridgeRegistry` mengisolasi challenge berdasarkan job, chat, dan user; memvalidasi OTP/phone/CAPTCHA; serta menangani resolve, timeout, cancel, dan cleanup secara atomik.
- `ProxyManager` memisahkan error transport dari error aplikasi dan menerapkan cooldown/quarantine yang dapat pulih.
- `proxy_transport` menolak capability yang tidak didukung sebelum Chrome launch dan membuat extension autentikasi HTTP/HTTPS sementara per job tanpa menaruh credential pada command line.
- Browser wait, login classification, exact checkout detection, bounded retry, sanitized diagnostics, dan Telegram authorization diperketat.

### Migrasi dan recovery

Startup memeriksa `data/accounts.json` legacy satu kali. File dipindahkan terlebih dahulu ke `data/accounts.json.migrated.bak`, payload dibaca dengan Fernet key yang sama, lalu seluruh import dan migration marker ditulis dalam satu transaksi. Import gagal akan mengembalikan file ke nama semula. Canonical email collision menghentikan migrasi agar tidak ada record yang diam-diam tertimpa.

Backup legacy sengaja tidak dihapus otomatis. Operator harus memverifikasi database baru sebelum menentukan kebijakan retensi backup. Kehilangan Fernet key tetap tidak dapat dipulihkan oleh aplikasi.

### Verifikasi regresi

Suite berkembang dari baseline 53 test menjadi pengujian menyeluruh untuk:

- validasi konfigurasi dan public error sanitization;
- CRUD, enkripsi, migrasi, collision, dan concurrent SQLite updates;
- canonical profile path dan cross-process lease;
- proxy parsing, capability, credential isolation, cleanup, cooldown, dan quarantine;
- job ownership, duplicate rejection, cancellation races, driver cleanup, dan shutdown;
- bridge ownership, notification ordering, invalid input, cancel, timeout, dan concurrency;
- browser wait, login markers, checkout URL exactness, retry boundary, dan debug retention;
- authorization serta workflow integration seluruh command Telegram.

`scripts/smoke_runtime.py` ditambahkan untuk menguji repository terenkripsi, no-browser job, challenge ownership, dan shutdown memakai temporary directory. Script ini tidak menghubungi Google atau Telegram. `scripts/smoke_stealth.py` tetap hanya membuka diagnostic non-Google, menggunakan major Chrome lokal untuk UA, profile smoke canonical, optional proxy capability check, dan managed driver cleanup.

### Dependency eksternal dan batas hasil

- Chrome/ChromeDriver compatibility, jaringan, provider proxy, Telegram, dan halaman Google tetap merupakan dependency eksternal.
- Authenticated SOCKS5 tidak didukung dan ditolak sebelum browser launch. Authenticated HTTP/HTTPS telah diuji pada unit level, tetapi provider tertentu mungkin memerlukan adapter tambahan.
- CAPTCHA harus diselesaikan manual di Chrome visible; bot tidak menyediakan solver atau bypass.
- Live Google behavior tetap berubah-ubah. Automated verification tidak membuktikan selector, login, eligibility, atau availability penawaran pada saat tertentu.
- Controlled live verification memakai satu akun existing milik operator, credential yang dikonfigurasi lokal, dan berhenti sebelum checkout activation atau pembayaran.

## 2026-08-23 — Prototype Lokal

Versi awal membentuk bot Telegram, parser konfigurasi, proxy pool, encrypted JSON store, Chrome device profile, login/signup services, offer discovery, challenge bridge, diagnostics, dan perintah dasar. Baseline memiliki 53 unit test dan sebuah browser diagnostic non-Google.

Review awal menemukan risiko yang kemudian mendorong hardening 2026-08-27: key fallback tidak stabil, JSON store hanya aman dalam satu proses, challenge global dapat salah rute, lifecycle driver tidak terpusat, proxy auth belum memiliki capability boundary, URL success terlalu longgar, authorization tidak seragam, serta dokumentasi menggabungkan hasil unit/smoke dengan asumsi live.

Klaim pada dokumentasi prototype—termasuk efektivitas fingerprint, authenticated SOCKS5, screenshot routing, resume, network diagnostics, dan perilaku live Google—tidak lagi dianggap sebagai status final. Perilaku yang didukung sekarang dijelaskan di README dan dikunci oleh regression tests.

## Dokumen desain

- `docs/superpowers/specs/2026-08-26-reliability-hardening-design.md`
- `docs/superpowers/plans/2026-08-26-reliability-hardening.md`
- Dokumen prototype 2026-08-22 tetap disimpan sebagai konteks historis, bukan panduan operasional terbaru.
