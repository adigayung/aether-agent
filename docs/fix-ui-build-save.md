# FIX: UI, Build, Save/Load Unity3dCoder

Tanggal: 2026-12-16

## Perubahan

- **Tool 32–37 (UI):** `ui_create_canvas`, `ui_create_text`, `ui_create_button`,
  `ui_create_image`, `ui_create_slider`, `ui_create_panel` didaftarkan oleh
  `build_ui_tools` di `Extension/Unity3dCoder/tools/ui_build_save_tools.py:930`.
  Generator C# UI ada di `_ui_script` (`:371`) dan base eksekusinya di
  `_make_ui_base` (`:432`). Canvas yang belum ada dibuat otomatis; elemen
  dibuat sebagai child Canvas dan memakai `RectTransform`. Verifikasi hasil ada
  di dalam `_make_ui_base` (`:560-620`): `has_rect_transform` wajib `true` dan
  `parent` harus Canvas (kode yang mengembalikan hasil tool).
- **Tool 38–40 (Build):** `build_set`, `build_exe`, `build_apk` dibentuk oleh
  `build_build_tools` di `:1020`. Dispatcher setting/build C# ada di
  `_run_build_set` (`:1161`) dan `_run_build` (`:1226`). Gate compile check
  berada di `:1244-1255` (`if (cs_errors)`); error C# dibatalkan sebelum build.
  Scene yang dipakai build ditulis ke `EditorBuildSettings.scenes` oleh template
  C# pada blok `_BUILD_RUN_BODY` (`:744`; blok setting `_BUILD_SET_BODY` mulai `:640`).
  `overwrite` ditolak bila output sudah ada kecuali caller mengirim `true`
  (`:1284-1295`). Hasil build mengembalikan path, existence, bytes, MB, dan
  durasi (`:1348-1373`).
- **Tool 41–44 (Save/Load):** `save_create`, `save_set_field`, `save_load`,
  `save_delete` dibentuk oleh `build_save_tools` di `:1379`; class implementasi
  dimulai di `SaveCreateTool` (`:1439`). Template C# tunggal untuk PlayerPrefs
  atau JSON ada di `_save_template_script` (`:884`), dan tipe yang diterima
  dibatasi `int`, `float`, `string`, `bool`, `Vector3` (`:20-22`). `save_load`
  memakai default bila values belum ada (`:1572`); nilai tersimpan ditulis di
  `:1529`. `save_delete` dimulai di `:1587` dan mengosongkan values tetapi
  mempertahankan template (`:1587-1620`).
- Semua 13 tool baru dirangkai oleh `build_ui_build_save_tools` (`:1627`), lalu
  didaftarkan sebagai loop additive di `Extension/Unity3dCoder/extension.py:354-367`.
  Tool 1–31 tidak diubah. Komentar perubahan `// FIX: ui-build-save` ada pada
  extension registration (`extension.py:354`) dan tool/generator yang relevan.

## Verifikasi yang dijalankan

### a. UI HUD

**LULUS.** Unity 2022.3.20f1 dijalankan batchmode terhadap project uji
`C:/Users/Gayung/AppData/Local/Temp/opencode/AetherUnityTest`, scene
`Assets/Scenes/SampleScene.unity`.

Urutan manual:

1. Canvas `HUD_Canvas`.
2. Panel `HUD_Panel`.
3. Slider `HP_Bar` (0–100, value 100, fill hijau).
4. Text `Score_Text`.
5. Button `Pause_Button`.
6. Image `Icon_Image`.

Output tool yang teramati:

```text
ui_create_canvas -> ok go=HUD_Canvas parent= rect=True
ui_create_panel -> ok go=HUD_Panel parent=HUD_Canvas rect=True
ui_create_slider -> ok go=HP_Bar parent=HUD_Canvas rect=True
ui_create_text -> ok go=Score_Text parent=HUD_Canvas rect=True
ui_create_button -> ok go=Pause_Button parent=HUD_Canvas rect=True
ui_create_image -> ok go=Icon_Image parent=HUD_Canvas rect=True
```

Bukti implementasi bahwa Canvas/RectTransform digunakan: `ui_build_save_tools.py:432-620`.
Bukti hasil scene: scene YAML memuat `HUD_Canvas`, `HUD_Panel`, `HP_Bar`,
`Score_Text`, `Pause_Button`, `Icon_Image` dan 10 `RectTransform` documents.
Bukti ini diperoleh dari pemeriksaan file scene setelah batchmode. CanvasScaler
dibuat oleh script pada `ui_build_save_tools.py:187-190`; serializer Unity dapat
menyimpannya sebagai `MonoBehaviour`, bukan literal `CanvasScaler`.
Game View interaktif tidak dapat dicapture dalam batchmode/headless; **ASUMSI**
visual tampil mengikuti Canvas dan RectTransform yang berhasil dibuat.
Game View interaktif tidak dapat dicapture dalam batchmode/headless; **ASUMSI**
visual tampil mengikuti Canvas dan RectTransform yang berhasil dibuat.

### b. Build Windows `.exe`

**LULUS.** `build_set` mengembalikan `ok`, product `AetherTestGame`, company
`BARISKA`, dan 1 build scene. `build_exe` menjalankan compile gate, lalu:

```text
status = ok
output = C:/Users/Gayung/AppData/Local/Temp/opencode/AetherUnityTest/Builds/Win/AetherTestGame.exe
exists = True
size_bytes = 666624
size_mb = 0.64
duration_seconds = 2.50422573
compile_check = ok
```

Bukti output file ada dan ukurannya dibaca: `ui_build_save_tools.py:1348-1373`.
Executable tidak dibuka/di-run GUI dalam sesi ini; **ASUMSI** smoke test launch
interaktif belum dibuktikan karena verifikasi dilakukan batchmode.

### c. Save / Load

**LULUS.** Test memakai schema `GameSave`, mode JSON, field `Score:int`,
`HP:float`, dan `PlayerPosition:Vector3`. Setelah field Score diberi
`value=100`, instance tool baru melakukan load:

```text
loaded after reload: {'Score': 100, 'HP': 100.0, 'PlayerPosition': {'x': 0, 'y': 0, 'z': 0}}
SCORE_IS_100: True
delete: True
after delete: {'Score': 0, 'HP': 100.0, 'PlayerPosition': {'x': 0, 'y': 0, 'z': 0}}
never created: ok
```

Bukti field value ditulis dan template diperbarui: `ui_build_save_tools.py:1517-1538`.
Bukti load default/no-save: `:1555-1580`. Bukti delete: `:1582-1615`.
Script C# yang dihasilkan berada di `Assets/Scripts/GameSaveSave.cs` pada project
uji; schema berada di `Assets/SaveData/GameSave.json`.

## Yang belum bisa dibuktikan

1. Test dilakukan pada Unity batchmode, bukan membuka Game View interaktif; bukti
   yang tersedia adalah status Unity `ok`, scene YAML, parent Canvas, dan
   RectTransform.
2. Build `.exe` sudah dibuat dan file ada; eksekusi GUI binary tidak dilakukan.
3. Android `.apk/.aab`, keystore nyata, dan minimum API belum diuji karena test
   manual yang diminta hanya satu build Windows. Tool dan parameter Android ada
   pada `build_build_tools` (`:1020-1150`) dan `_BUILD_RUN_BODY` (`:704-783`).
4. `on_click_method` memakai lookup type/method yang sudah terkompilasi Unity;
   jika target tidak ditemukan, Button tetap dibuat tanpa listener. Ini adalah
   batasan runtime yang ditangani oleh generator pada `:260-284`.
5. Unity compile check project uji juga menampilkan noise licensing/curl pada
   log editor; tidak ada baris `error CS...` setelah tool sementara dibersihkan.
   Gate build hanya memblokir error C# (`:1244-1255`), bukan noise licensing.
