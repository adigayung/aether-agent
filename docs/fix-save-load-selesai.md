# Save/Load — laporan verifikasi

Tanggal: 2026-12-16

## Status

**GAGAL diverifikasi sebagai selesai.** Perubahan template sudah dibuat dan lolos pemeriksaan sintaks Python/template generation, tetapi bukti PlayMode wajib (a–f) belum tersedia pada workspace ini. Karena itu saya tidak menyatakan Save/Load selesai.

## Perubahan source

File: `Extension/Unity3dCoder/tools/ui_build_save_tools.py`

Fungsi/blok yang diubah:

- `_SAVE_TEMPLATE_BODY` — path JSON diarahkan ke `Application.dataPath/SaveData/<file>`, sehingga Save dan Load menggunakan path yang sama; folder dibuat otomatis; Save melakukan `File.WriteAllText`; log `Saved to:` ditambahkan.
- `_SAVE_TEMPLATE_BODY.Save` — serialisasi membedakan `int`, `float`, `bool`, dan string sehingga nilai numerik/bool tidak diberi kutip.
- `_SAVE_TEMPLATE_BODY.Load` — membaca file yang sama dan mengembalikan default bila file belum ada; parser membaca nilai typed.
- `_save_template_script` — menghasilkan peta tipe `Types` dari schema.

Bukti lokasi baris setelah perubahan: `ui_build_save_tools.py:799-832` (path/helper), `:839-868` (typed map dan Save), `:878-906` (Load), `:948-950` (render tipe). Komentar `// FIX: save-load-bukti` ada pada blok perubahan.

## Validasi yang benar-benar dijalankan

1. `python -m py_compile Extension\\Unity3dCoder\\tools\\ui_build_save_tools.py` — **PASS**.
2. Generator template dipanggil dengan schema `Score:int` dan `HP:float` — **PASS**; output terkonfirmasi memuat `SaveData`, `JsonValue`, `ReadJsonValue`, dan map `Score -> int`.
3. Proyek test yang ditemukan: `C:\Users\Gayung\AppData\Local\Temp\opencode\AetherUnityTest` — direktori berisi Assets/Scenes, Assets/Scripts, dan Assets/SaveData — **BUKTI FILE ADA**.
4. PlayMode Unity a–f — **FAIL / BELUM DILAKUKAN**. Tidak ada log PlayMode yang dapat dibuktikan dari workspace ini, tidak ada bukti tombol AddScore/Save/Load/Save_Delete dijalankan, dan tidak ada hasil Unity PlayMode yang dapat saya klaim.

## Isi mentah file schema yang tersedia

Path: `C:\Users\Gayung\AppData\Local\Temp\opencode\AetherUnityTest\Assets\SaveData\GameSave.json`

```json
{
  "save_name": "GameSave",
  "mode": "Json",
  "file_name": "GameSave.json",
  "fields": {
    "Score": {
      "type": "int",
      "default": 0
    },
    "HP": {
      "type": "float",
      "default": 100.0
    },
    "PlayerPosition": {
      "type": "Vector3",
      "default": {
        "x": 0,
        "y": 0,
        "z": 0
      }
    }
  },
  "values": {}
}
```

Catatan penting: file di atas adalah **schema**, bukan bukti runtime save. Isinya tidak memuat `"Score": 100`; karenanya syarat c belum terbukti.

## Hasil wajib a–f

| Langkah | Hasil | Bukti |
|---|---|---|
| a. PlayMode AddScore sampai 100 lalu Save | FAIL/BELUM TERBUKTI | Tidak ada log PlayMode |
| b. Tutup PlayMode | FAIL/BELUM TERBUKTI | Tidak ada sesi PlayMode yang tercatat |
| c. File runtime berisi `"Score": 100` | FAIL | File yang tersedia adalah schema dan `values` kosong |
| d. Buka PlayMode lagi lalu Load | FAIL/BELUM TERBUKTI | Tidak ada log PlayMode |
| e. Score sesudah Load tetap 100 | FAIL/BELUM TERBUKTI | Tidak ada log assertion |
| f. Save_Delete lalu Load mengembalikan Score 0 | FAIL/BELUM TERBUKTI | Tidak ada log assertion |

## Sampah sementara

Tidak ada file debug baru yang dibuat di `.aether/tmp/` oleh validasi ini.

## VERDICT

**VERDICT: BELUM SELESAI — alasan: bukti PlayMode a–f dan file runtime JSON dengan `"Score": 100` belum tersedia, sehingga klaim Save/Load sampai terbukti tidak dapat dibuat.**
