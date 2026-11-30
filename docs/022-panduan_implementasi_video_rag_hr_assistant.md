# Panduan Implementasi Video RAG pada HR Assistant

## 1. Tujuan

Menambahkan kemampuan **Video Retrieval-Augmented Generation (Video
RAG)** ke HR Assistant yang sudah berjalan, sehingga pengguna dapat
bertanya berdasarkan isi video edukasi/pelatihan dan memperoleh jawaban
yang merujuk pada sumber video beserta timestamp.

Implementasi ini mempertahankan arsitektur yang sudah ada. Tidak perlu
membangun ulang aplikasi, menambah database baru, atau memasang Ollama.

## 2. Arsitektur yang digunakan

Komponen yang sudah ada tetap digunakan:

-   **Streamlit**: antarmuka untuk mengunggah video dan mengajukan
    pertanyaan.
-   **FastAPI**: API, orkestrasi proses, retrieval, dan penyusunan
    jawaban.
-   **PostgreSQL + pgvector**: penyimpanan metadata, potongan
    transkrip/deskripsi visual, dan embedding.
-   **Redis**: antrean pekerjaan pemrosesan video.
-   **Gemini melalui 9Router**: model online untuk analisis visual,
    embedding, dan generasi jawaban sesuai endpoint/model yang tersedia.

Tambahkan satu komponen baru:

-   **Video Worker**: container Python terpisah untuk memproses video
    secara asinkron.

Alur tingkat tinggi:

``` text
Streamlit
   |
   v
FastAPI ---- menyimpan file video
   |                    |
   | membuat job        v
   +--------------> Shared Storage
   |
   v
Redis Queue
   |
   v
Video Worker
   |
   +---- Audio branch -------------------------+
   |                                           |
   |   FFmpeg -> Faster-Whisper -> Transcript  |
   |                              -> Chunks    |
   |                                           |
   +---- Visual branch ------------------------+
       FFmpeg -> Selected Frames -> Gemini Vision
                                  -> Descriptions
                                               |
                                               v
                                  Embedding Model
                                               |
                                               v
                                  PostgreSQL + pgvector
```

Ketika pengguna bertanya, FastAPI mencari potongan audio dan visual yang
relevan, menggabungkan konteksnya, lalu meminta LLM menyusun jawaban.

## 3. Prinsip desain penting

1.  **Jangan memproses video di dalam request HTTP utama.** Proses video
    dapat memakan waktu lama. FastAPI cukup menyimpan file dan
    memasukkan job ke Redis.
2.  **Audio dan visual diproses dalam dua cabang terpisah.** Keduanya
    dapat berjalan paralel.
3.  **Simpan hasil audio dan visual sebagai record terpisah.** Hubungkan
    keduanya menggunakan `video_id` dan timestamp.
4.  **Simpan file video dan gambar frame di filesystem/shared storage**,
    bukan sebagai blob besar di PostgreSQL.
5.  **Gunakan model embedding yang konsisten.** Vektor yang dibandingkan
    dalam satu ruang pencarian harus berasal dari model dan konfigurasi
    dimensi yang kompatibel.
6.  **Status video menjadi `ready` hanya setelah semua cabang wajib
    selesai dan hasilnya berhasil diindeks.**
7.  **Pertahankan sistem HR Assistant yang sudah ada.** Video RAG
    menjadi sumber pengetahuan tambahan, bukan aplikasi baru yang
    berdiri sendiri.

## 4. Tahap implementasi

### Tahap 1 --- Persiapan dan pemeriksaan lingkungan

Sebelum mengubah aplikasi:

1.  Periksa Docker Compose yang sedang digunakan.
2.  Pastikan container API dapat terhubung ke Redis dan PostgreSQL.
3.  Pastikan PostgreSQL menggunakan image pgvector dan extension
    `vector` tersedia.
4.  Pastikan API dan worker nantinya dapat mengakses direktori
    penyimpanan video yang sama.
5.  Periksa endpoint dan model yang benar-benar tersedia pada
    konfigurasi 9Router.
6.  Pastikan `OPENAI_BASE_URL`, API key, dan nama model dibaca dari
    environment variable, bukan ditulis langsung di source code.

Contoh pemeriksaan extension PostgreSQL:

``` sql
CREATE EXTENSION IF NOT EXISTS vector;
```

Jangan mengubah tabel embedding kebijakan yang sudah berjalan sebelum
memeriksa model dan dimensi yang digunakan saat ini.

### Tahap 2 --- Tambahkan penyimpanan file video

Buat direktori penyimpanan khusus, misalnya:

``` text
storage/
  videos/
    originals/
    frames/
  temp/
```

Fungsinya:

-   `originals/`: video asli yang diunggah.
-   `frames/`: frame terpilih yang diekstrak dari video.
-   `temp/`: file sementara seperti audio hasil ekstraksi.

Gunakan Docker volume agar direktori yang sama dapat diakses oleh API
dan Video Worker.

Contoh konsep konfigurasi Compose:

``` yaml
services:
  api:
    volumes:
      - video_storage:/app/storage/videos

  video-worker:
    volumes:
      - video_storage:/app/storage/videos

volumes:
  video_storage:
```

Sesuaikan path container dengan struktur proyek sebenarnya. Untuk
deployment multi-host, gunakan shared storage yang dapat diakses kedua
service.

### Tahap 3 --- Tambahkan tabel metadata video

Buat tabel untuk menyimpan informasi video dan status pemrosesannya.

Contoh skema awal:

``` sql
CREATE TABLE videos (
    id UUID PRIMARY KEY,
    filename TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    duration_seconds DOUBLE PRECISION,
    status VARCHAR(30) NOT NULL DEFAULT 'uploaded',
    audio_status VARCHAR(30) NOT NULL DEFAULT 'pending',
    visual_status VARCHAR(30) NOT NULL DEFAULT 'pending',
    error_message TEXT,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);
```

Status yang disarankan:

-   `uploaded`: file sudah diterima.
-   `queued`: job sudah masuk antrean.
-   `processing`: worker sedang memproses.
-   `ready`: semua proses wajib selesai dan terindeks.
-   `failed`: proses gagal dan memerlukan retry atau pemeriksaan.

Status audio dan visual dipisahkan agar kegagalan salah satu cabang
dapat diketahui dengan jelas.

### Tahap 4 --- Tambahkan tabel potongan pengetahuan video

Audio dan visual disimpan sebagai baris terpisah. Keduanya dihubungkan
melalui `video_id`.

Contoh skema:

``` sql
CREATE TABLE video_chunks (
    id BIGSERIAL PRIMARY KEY,
    video_id UUID NOT NULL REFERENCES videos(id),
    chunk_type VARCHAR(20) NOT NULL,
    start_time DOUBLE PRECISION,
    end_time DOUBLE PRECISION,
    content TEXT NOT NULL,
    frame_path TEXT,
    embedding VECTOR(1536),
    created_at TIMESTAMP DEFAULT NOW()
);
```

Catatan:

-   `chunk_type` berisi `audio` atau `visual`.
-   `start_time` dan `end_time` menyimpan rentang waktu sumber.
-   `content` berisi transkrip atau deskripsi visual.
-   `frame_path` diisi untuk chunk visual jika gambar frame disimpan.
-   `VECTOR(1536)` hanya contoh. Gunakan dimensi yang benar-benar
    dihasilkan model embedding yang dipilih.

Jika model embedding video memakai dimensi berbeda dari embedding
kebijakan yang sudah ada, gunakan kolom atau tabel terpisah. Jangan
memasukkan vektor dengan dimensi/model yang tidak kompatibel ke indeks
yang sama.

Indeks vector dapat ditambahkan setelah volume data dan konfigurasi
pencarian diketahui. Untuk tahap awal, validasi alur end-to-end terlebih
dahulu.

### Tahap 5 --- Buat API upload video

Tambahkan endpoint, misalnya:

``` text
POST /videos
GET  /videos/{video_id}
GET  /videos/{video_id}/status
```

Alur `POST /videos`:

1.  Terima file video.
2.  Validasi tipe file dan ukuran maksimum.
3.  Buat `video_id`.
4.  Simpan file asli ke shared storage.
5.  Buat record pada tabel `videos`.
6.  Masukkan job ke Redis.
7.  Kembalikan `video_id` dan status `queued` kepada Streamlit.

Jangan menunggu transkripsi, ekstraksi frame, atau embedding selesai
sebelum mengembalikan respons upload.

### Tahap 6 --- Tambahkan Redis queue dan Video Worker

Video Worker adalah service Python terpisah yang:

1.  Menunggu job dari Redis.
2.  Mengambil `video_id` dan lokasi file.
3.  Mengubah status video menjadi `processing`.
4.  Menjalankan cabang audio dan visual.
5.  Menyimpan hasil setiap cabang ke PostgreSQL.
6.  Memperbarui status cabang.
7.  Menandai video `ready` setelah semua cabang wajib selesai.

Pastikan worker memiliki:

-   mekanisme retry dengan batas percobaan;
-   logging yang menyertakan `video_id`;
-   penanganan job gagal;
-   pembersihan file sementara;
-   batas jumlah job paralel agar RAM tidak habis.

Untuk implementasi awal, proses satu video pada satu waktu lebih aman
pada komputer dengan sumber daya terbatas.

### Tahap 7 --- Implementasikan cabang audio

#### 7.1 Ekstrak audio menggunakan FFmpeg

FFmpeg merupakan perangkat lunak pemrosesan media, bukan model AI.

Contoh perintah:

``` bash
ffmpeg -i input.mp4 -vn -ac 1 -ar 16000 output.wav
```

Perintah tersebut menghilangkan video (`-vn`), mengubah audio menjadi
mono (`-ac 1`), dan menggunakan sample rate 16 kHz (`-ar 16000`).
Sesuaikan format jika model transkripsi yang dipilih mensyaratkan
konfigurasi lain.

#### 7.2 Transkripsikan dengan Faster-Whisper

Jalankan Faster-Whisper secara lokal di dalam Video Worker. Tidak perlu
membeli subscription Whisper atau menjalankannya melalui 9Router.

Pilihan awal untuk CPU:

-   `base`: lebih ringan dan cocok untuk uji coba awal.
-   `small`: berpotensi lebih akurat, tetapi membutuhkan komputasi lebih
    besar.

Uji bahasa, kualitas audio, durasi, penggunaan RAM, dan kecepatan pada
perangkat yang akan digunakan. Model lokal dapat berjalan tanpa biaya
API, tetapi tetap menggunakan sumber daya komputer.

Hasil transkripsi sebaiknya menyimpan:

-   teks;
-   waktu mulai;
-   waktu selesai;
-   informasi segmen, bila tersedia.

#### 7.3 Buat transcript chunks

Gabungkan segmen transkrip menjadi potongan yang masuk akal secara
semantik. Hindari memotong kalimat di tengah jika memungkinkan.

Setiap chunk harus mempertahankan:

-   `video_id`;
-   `start_time`;
-   `end_time`;
-   `content`;
-   `chunk_type = 'audio'`.

#### 7.4 Buat embedding

Kirim teks setiap chunk ke model embedding yang dipilih. Model dan
dimensinya harus konsisten dengan konfigurasi kolom vector tujuan.

Simpan hasilnya ke `video_chunks`.

### Tahap 8 --- Implementasikan cabang visual

#### 8.1 Ekstrak frame terpilih dengan FFmpeg

Jangan mengekstrak setiap frame video karena jumlahnya sangat besar dan
sebagian besar frame berurutan memiliki informasi yang sama.

Mulai dengan salah satu strategi sederhana:

-   ekstraksi setiap beberapa detik;
-   ekstraksi berdasarkan perubahan scene;
-   kombinasi interval dan perubahan scene.

Simpan timestamp dan path setiap frame. Uji interval pada beberapa video
agar tidak melewatkan informasi penting seperti teks di layar,
demonstrasi, atau pergantian slide.

#### 8.2 Analisis frame menggunakan Gemini Vision

Kirim frame terpilih ke model vision melalui 9Router, jika endpoint dan
model tersebut tersedia pada konfigurasi akun.

Minta model menghasilkan deskripsi yang faktual dan ringkas, misalnya:

-   objek atau aktivitas yang terlihat;
-   langkah demonstrasi;
-   teks penting pada slide atau layar;
-   hubungan antara objek dan aktivitas;
-   informasi yang tidak dapat dipastikan dari gambar.

Jangan meminta model menebak hal yang tidak terlihat. Jika OCR atau teks
layar penting, instruksikan model untuk menyalin teks yang terbaca dan
menyatakan bila teks tidak jelas.

#### 8.3 Buat embedding deskripsi visual

Kirim deskripsi visual ke model embedding yang sama atau model lain yang
ruang vektornya memang ditangani secara terpisah.

Simpan sebagai chunk dengan:

-   `chunk_type = 'visual'`;
-   `start_time` dan `end_time`;
-   `content` berupa deskripsi;
-   `frame_path`;
-   `embedding`.

### Tahap 9 --- Sinkronisasi hasil audio dan visual

Kedua cabang tidak perlu digabung menjadi satu record atau satu
embedding.

Keduanya cukup memiliki:

-   `video_id` yang sama;
-   timestamp sumber;
-   tipe chunk yang berbeda.

Contoh:

  -------------------------------------------------------------------------
  video_id     chunk_type         start_time         end_time content
  ------------ ------------ ---------------- ---------------- -------------
  video-A      audio                    10.0             18.0 Instruktur
                                                              menjelaskan
                                                              prosedur
                                                              pemeriksaan

  video-A      visual                   12.0             12.0 Terlihat
                                                              teknisi
                                                              memeriksa
                                                              panel

  video-A      audio                    18.0             26.0 Instruktur
                                                              menjelaskan
                                                              indikator
                                                              kerusakan
  -------------------------------------------------------------------------

Dengan struktur ini, sistem dapat menghubungkan penjelasan lisan pada
detik tertentu dengan gambar yang muncul pada waktu berdekatan.

Aturan status:

-   audio selesai, visual masih berjalan: video belum `ready`;
-   visual selesai, audio gagal: tandai status cabang dan terapkan
    kebijakan retry;
-   semua cabang wajib selesai dan data terindeks: video menjadi
    `ready`.

Untuk versi awal, tetapkan apakah kedua cabang wajib berhasil. Jika
salah satu cabang boleh gagal, tampilkan dengan jelas bahwa indeks video
hanya tersedia sebagian.

### Tahap 10 --- Implementasikan Video Retrieval

Saat pengguna bertanya:

1.  FastAPI menerima pertanyaan.
2.  Buat embedding pertanyaan menggunakan model yang kompatibel dengan
    indeks target.
3.  Cari chunk audio dan visual yang relevan di pgvector.
4.  Gabungkan hasil pencarian berdasarkan relevansi.
5.  Jika diperlukan, ambil chunk lain dari `video_id` yang sama dan
    timestamp yang berdekatan.
6.  Susun konteks untuk LLM.
7.  Minta LLM menjawab berdasarkan konteks yang ditemukan.
8.  Sertakan judul video dan timestamp sumber pada jawaban.

Gunakan dua jenis pencarian yang saling melengkapi:

-   **Semantic retrieval**: menemukan potongan yang maknanya paling
    dekat dengan pertanyaan.
-   **Temporal retrieval**: mengambil potongan di sekitar timestamp yang
    relevan, termasuk dari cabang audio atau visual.

Temporal retrieval bukan pengganti semantic retrieval. Dua potongan yang
berdekatan waktunya belum tentu membahas hal yang sama.

Contoh konsep query temporal:

``` sql
SELECT *
FROM video_chunks
WHERE video_id = :video_id
  AND start_time BETWEEN :start_time - :window
                     AND :end_time + :window;
```

Sesuaikan query tersebut dengan kebutuhan, termasuk kemungkinan
`start_time` atau `end_time` bernilai NULL.

### Tahap 11 --- Integrasikan ke HR Assistant

Pertahankan endpoint dan alur chat yang sudah ada. Tambahkan metadata
sumber pengetahuan agar retrieval dapat membedakan:

-   dokumen kebijakan;
-   transkrip video;
-   deskripsi visual video.

Jika pengguna bertanya tentang kebijakan, sistem dapat mengambil konteks
dari indeks kebijakan. Jika pertanyaan berkaitan dengan materi
pelatihan, sistem dapat mengambil konteks dari indeks video. Untuk
pertanyaan yang membutuhkan keduanya, retrieval dapat menggabungkan
sumber yang relevan.

Prompt sistem perlu menginstruksikan LLM untuk:

-   menjawab berdasarkan konteks yang ditemukan;
-   tidak mengarang isi video;
-   menyebutkan jika bukti tidak cukup;
-   menyertakan sumber video dan timestamp;
-   membedakan informasi yang berasal dari transkrip dan yang berasal
    dari deskripsi visual.

Contoh format sumber:

``` text
Sumber: Prosedur Inspeksi Unit.mp4
Timestamp: 00:02:14–00:02:28
Jenis sumber: Audio transcript
```

Untuk sumber visual, tampilkan timestamp frame dan, bila UI
mendukungnya, tautan atau preview gambar.

### Tahap 12 --- Tambahkan UI di Streamlit

Tambahkan halaman atau tab untuk:

1.  Mengunggah video.
2.  Melihat daftar video.
3.  Melihat status pemrosesan.
4.  Melihat pesan kegagalan jika proses tidak berhasil.
5.  Mengajukan pertanyaan berdasarkan video yang sudah `ready`.
6.  Melihat sumber jawaban dan timestamp.

Jangan izinkan video yang masih `processing` diperlakukan sebagai indeks
lengkap. Jika mendukung pencarian parsial, tampilkan status tersebut
dengan jelas.

## 5. Konfigurasi Docker yang perlu ditambahkan

Contoh konseptual service worker:

``` yaml
services:
  video-worker:
    build:
      context: ./video-worker
    environment:
      DATABASE_URL: ${DATABASE_URL}
      REDIS_URL: ${REDIS_URL}
      OPENAI_API_KEY: ${OPENAI_API_KEY}
      OPENAI_BASE_URL: ${OPENAI_BASE_URL}
      EMBEDDING_MODEL: ${EMBEDDING_MODEL}
      EMBEDDING_DIMENSIONS: ${EMBEDDING_DIMENSIONS}
    volumes:
      - video_storage:/app/storage/videos
    depends_on:
      - postgres
      - redis
```

Ini adalah kerangka, bukan konfigurasi siap tempel. Periksa kembali nama
service, URL database, struktur image, path volume, dan format
environment variable pada Compose yang sudah ada.

FFmpeg dan Faster-Whisper dapat dipasang di image Video Worker. Tidak
perlu menambah container Ollama hanya untuk menjalankan Faster-Whisper.

Jika 9Router berjalan di host komputer sementara worker berjalan di
Docker, worker mungkin perlu mengakses host melalui
`host.docker.internal` dan port yang benar. Jika 9Router berjalan
sebagai container dalam network Compose yang sama, gunakan nama service
dan port internalnya. Pastikan URL aktual sebelum mengatur konfigurasi.

## 6. Strategi embedding

Ada dua pilihan utama:

### Pilihan A --- Gunakan embedding yang sama dengan sistem kebijakan

Kelebihan: - konfigurasi lebih sederhana; - kemungkinan lebih mudah
menggabungkan hasil retrieval kebijakan dan video; - tidak perlu
mengelola dua ruang embedding.

Syarat: - model tersebut sesuai untuk teks transkrip dan deskripsi
visual; - dimensi dan versi model konsisten.

### Pilihan B --- Gunakan embedding khusus untuk video

Kelebihan: - bebas memilih model yang lebih sesuai untuk kebutuhan
video; - dapat memisahkan eksperimen tanpa mengubah indeks kebijakan.

Konsekuensi: - gunakan tabel/kolom vector terpisah bila dimensinya
berbeda; - lakukan retrieval secara terpisah; - gabungkan dan rangking
hasil di tingkat aplikasi.

Gemini Embedding 2 merupakan salah satu opsi multimodal untuk memetakan
beberapa jenis input ke ruang embedding bersama, jika endpoint/model
tersebut tersedia dan didukung oleh jalur API yang digunakan. Namun,
deskripsi teks dan transkrip tetap berguna karena lebih mudah diperiksa,
ditampilkan, dan dikutip oleh aplikasi.

**Rekomendasi implementasi:** mulai dari embedding teks untuk transcript
chunks dan visual descriptions. Pertahankan timestamp dan konten teks.
Setelah pipeline stabil, baru evaluasi embedding multimodal langsung.

## 7. Pengujian bertahap

Jangan langsung menguji seluruh sistem dengan banyak video. Gunakan satu
video pendek terlebih dahulu.

### Pengujian 1 --- Upload dan penyimpanan

-   [ ] Video berhasil diunggah.
-   [ ] File tersimpan di shared storage.
-   [ ] Record `videos` berhasil dibuat.
-   [ ] Job berhasil masuk Redis.

### Pengujian 2 --- Cabang audio

-   [ ] FFmpeg berhasil mengekstrak audio.
-   [ ] Faster-Whisper menghasilkan transkrip.
-   [ ] Timestamp transkrip masuk akal.
-   [ ] Chunk tersimpan di PostgreSQL.
-   [ ] Embedding memiliki dimensi yang benar.

### Pengujian 3 --- Cabang visual

-   [ ] FFmpeg berhasil mengekstrak frame terpilih.
-   [ ] Frame dapat dibaca oleh Gemini Vision.
-   [ ] Deskripsi visual relevan dengan isi frame.
-   [ ] Timestamp dan frame path tersimpan.
-   [ ] Embedding berhasil dibuat dan disimpan.

### Pengujian 4 --- Sinkronisasi

-   [ ] Chunk audio dan visual menggunakan `video_id` yang sama.
-   [ ] Timestamp berada pada rentang durasi video.
-   [ ] Status video tidak menjadi `ready` terlalu awal.
-   [ ] Kegagalan salah satu cabang tercatat dengan benar.

### Pengujian 5 --- Retrieval dan jawaban

-   [ ] Pertanyaan tentang ucapan instruktur menemukan transcript chunk.
-   [ ] Pertanyaan tentang objek/aktivitas visual menemukan visual
    chunk.
-   [ ] Temporal retrieval mengambil konteks sekitar timestamp yang
    relevan.
-   [ ] Jawaban menyertakan timestamp sumber.
-   [ ] Sistem menyatakan tidak cukup bukti ketika konteks tidak
    mendukung jawaban.

## 8. Urutan pengerjaan yang direkomendasikan

Agar kompleksitas tetap terkendali, kerjakan secara bertahap:

1.  Buat tabel `videos` dan `video_chunks`.
2.  Buat shared volume untuk video.
3.  Buat endpoint upload dan job Redis.
4.  Buat Video Worker yang hanya mengubah status job terlebih dahulu.
5.  Implementasikan FFmpeg dan Faster-Whisper.
6.  Simpan transcript chunks dan embedding.
7.  Implementasikan ekstraksi frame dan Gemini Vision.
8.  Simpan visual descriptions dan embedding.
9.  Implementasikan semantic retrieval.
10. Tambahkan temporal retrieval.
11. Integrasikan hasil retrieval ke alur chat HR Assistant.
12. Tambahkan tampilan status, sumber, dan timestamp di Streamlit.
13. Uji kegagalan, retry, file besar, dan beberapa video.

**Saran:** selesaikan satu jalur audio end-to-end lebih dahulu sebelum
mengerjakan jalur visual. Setelah upload → queue → worker → transkrip →
embedding → retrieval berhasil, jalur visual dapat ditambahkan dengan
pola yang serupa.

## 9. Komponen dan biaya

  -----------------------------------------------------------------------
  Komponen                Peran                   Kebutuhan biaya
  ----------------------- ----------------------- -----------------------
  FFmpeg                  Ekstraksi audio dan     Open-source, berjalan
                          frame                   lokal

  Faster-Whisper          Transkripsi audio       Open-source, berjalan
                                                  lokal

  Gemini Vision melalui   Deskripsi frame         Menggunakan kuota/API
  9Router                                         provider yang tersedia

  Gemini Embedding atau   Membuat vector          Bergantung model dan
  model embedding lain                            kuota/API

  PostgreSQL + pgvector   Metadata dan vector     Memakai database yang
                          search                  sudah ada

  Redis                   Queue job               Memakai Redis yang
                                                  sudah ada

  Video Worker            Menjalankan pipeline    Container tambahan,
                                                  bukan layanan berbayar
                                                  dengan sendirinya
  -----------------------------------------------------------------------

Tidak perlu membeli subscription Whisper untuk menjalankan
Faster-Whisper lokal. Penggunaan Gemini Vision dan embedding melalui API
tetap tunduk pada ketersediaan model, kuota, rate limit, serta ketentuan
provider. Jangan menganggap semua model atau kuota gratis pasti tersedia
pada setiap akun 9Router/provider.

## 10. Risiko dan mitigasi

  -----------------------------------------------------------------------
  Risiko                              Mitigasi
  ----------------------------------- -----------------------------------
  RAM atau CPU tidak cukup            Mulai dengan model Whisper `base`,
                                      satu job pada satu waktu, dan
                                      batasi jumlah frame

  Video berdurasi panjang             Gunakan job asinkron, progress
                                      status, dan batas ukuran/durasi

  API vision atau embedding gagal     Retry terbatas, simpan status
                                      cabang, dan log error

  Timestamp tidak akurat              Pertahankan timestamp dari
                                      transkripsi dan ekstraksi frame;
                                      uji dengan video referensi

  Hasil visual terlalu banyak         Ekstrak frame berdasarkan
                                      interval/scene, bukan setiap frame

  Embedding tidak kompatibel          Simpan model, versi, dan dimensi
                                      embedding pada metadata indeks

  Worker mati saat proses             Buat job idempotent dan mekanisme
                                      retry

  Jawaban tidak didukung sumber       Wajibkan LLM merujuk konteks dan
                                      timestamp; izinkan jawaban "bukti
                                      tidak cukup"
  -----------------------------------------------------------------------

## 11. Keputusan teknis awal

Untuk versi pertama, gunakan konfigurasi berikut:

-   Satu Video Worker container.
-   FFmpeg untuk ekstraksi media.
-   Faster-Whisper lokal untuk transkripsi.
-   Gemini Vision melalui 9Router untuk menganalisis frame.
-   Model embedding teks yang konsisten untuk transcript chunks dan
    visual descriptions.
-   PostgreSQL + pgvector yang sudah digunakan HR Assistant.
-   Redis yang sudah digunakan HR Assistant.
-   Streamlit sebagai UI dan FastAPI sebagai API/orchestrator.

Hindari menambahkan Ollama, vector database baru, atau layanan cloud
tambahan sebelum ada kebutuhan yang terbukti. Fokus pertama adalah
membuat satu video berhasil diproses, dicari, dan dijawab dengan
timestamp yang benar.
