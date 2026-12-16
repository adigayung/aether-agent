# Rig Setting + FBX Import — laporan verifikasi

Tanggal: 2026-12-17
Unity: 2022.3.20f1 (`C:\Program Files\Unity\Hub\Editor\2022.3.20f1\Editor\Unity.exe`)
Project test: `C:\Users\Gayung\AppData\Local\Temp\opencode\AetherUnityTest`
Metode test: **Unity batchmode Editor (EditMode-style)** + PlayMode-equivalent sample
(`AnimationClip.SampleAnimation` pada model yang di-instantiate). **TIDAK ada ADB.**

---

## 1. Tool yang dibuat / diubah

### 1.1 Tool baru: `unity3d.coder.rig_setting` — SETELAH perbaikan (bukan stub)

File: `Extension/Unity3dCoder/tools/rig_setting_tools.py` (1188 baris, ditulis ulang penuh)

| Bagian | file:baris | Isi |
|---|---|---|
| `build_rig_setting_tool` | `rig_setting_tools.py:856-1188` | Factory tool + `execute()` (guard path, validasi argumen, invoke Unity, verifikasi read-back) |
| `_parse_request` | `rig_setting_tools.py:136-236` | Validasi + alias semua argumen (Scale Factor, Rig, Animation, Materials) |
| `_RIG_SETTING_SCRIPT_TEMPLATE` | `rig_setting_tools.py:239-660` | Script C# Editor temporary `AetherTools_RigSetting.cs` (set → SaveAndReimport → read-back) |
| `_apply_block` | `rig_setting_tools.py:661-756` | Semua assignment `ModelImporter` (Model / Rig / Animation / Materials tab) |
| `_human_map_block` | `rig_setting_tools.py:600-655` | Tulis ulang `humanDescription` (mapping tulang Humanoid) + reimport kedua |
| `_helper_block` | `rig_setting_tools.py:759-830` | `EnsureMaterialsFolder`, `ApplyHiddenBones`, `SetSerializedBool` / `GetSerializedBool` |
| `RigSettingTool._verify` | `rig_setting_tools.py:1002-1100` | Bandingkan read-back Unity vs request (angka, bool, enum, root_node, Avatar humanoid) |
| `_build_rig_script` | `rig_setting_tools.py:833-853` | Rakit script C# dari request |

Cakupan setting yang bisa di-set (semuanya lewat API/SerializedProperty Unity, bukan memory saja):

**A. Model tab** — `scale_factor` (`globalScale`), `convert_units` (`useFileUnits`),
`import_blend_shapes`, `import_visibility`, `import_cameras`, `import_lights`,
`preserve_hierarchy`, `sort_hierarchy_by_name`, `mesh_compression` (Off/Low/Medium/High).

**B. Rig tab** — `animation_type` (None / Generic / Humanoid→`Human`),
`avatar_definition` (`CreateFromThisModel` / `CopyFromOtherAvatar`→`CopyFromOther` / `NoAvatar`),
`source_avatar`, `generic_root_node` (`motionNodeName`), `optimize_game_object`,
`hidden_bones` / `expose_bones` (`extraExposedTransformPaths`), `skin_weights`
(Standard/Custom), `max_bones_per_vertex` (1/2/4), `import_constraints`.
Untuk Humanoid: mapping tulang ditulis eksplisit dari `HumanTrait.BoneName`
ke tulang model yang namanya cocok (`MatchBoneName`, `rig_setting_tools.py:400-460`),
lalu hasilnya dilaporkan di `humanoid_mapping` + `humanoid_missing` +
`humanoid_required_missing` (Hips, Head, LeftHand, RightHand, LeftFoot, RightFoot).

**C. Animation tab** — `import_animation`, `bake_animations` (SerializedProperty
`m_BakeSimulation`, karena `ModelImporter.bakeAnimations` sudah tidak ada di Unity 2022 —
dibuktikan error CS1061 pada run pertama), `resample_curves`, `animation_compression`
(Off / KeyframeReduction / KeyframeReductionAndCompression), dan hasil
`clips` = list `{name, duration, loop}`.

**D. Materials tab** — `material_creation` (`materialImportMode`:
None / ImportStandard / LegacyImport — lihat catatan enum di §4),
`material_naming` (`materialName`), `material_search` (`materialSearch`),
`materials_folder` (`EnsureMaterialsFolder` membuat folder; `materialLocation` diset
`External` untuk Use External Materials (Legacy) — `rig_setting_tools.py:731-737`).

**E. Setelah import** — selalu `mi.SaveAndReimport()` +
`AssetDatabase.ImportAsset(AssetPath, ImportAssetOptions.ForceUpdate)` lalu read-back
(`rig_setting_tools.py:290-305` di template). Log wajib selalu ditulis ke field `log`:
`FBX=<path> scaleFactor=<n> animationType=<T> avatar=<name|(none)> clips=<n>`.

Perubahan API penting yang diberi komentar `// FIX: rig-setting`:
- `rig_setting_tools.py:53-65` — alias `material_creation` → `ImportStandard` / `LegacyImport`
  (di Unity 2022 enum `ModelImporterMaterialImportMode` = None, ImportStandard, LegacyImport,
  ImportViaMaterialDescription; tidak ada nilai "Standard"/"Legacy" — dibuktikan probe).
- `rig_setting_tools.py:269-292` — `Esc()` JSON escaping murni (sebelumnya
  `Uri.EscapeDataString` membuat `Armature|Idle` jadi `Armature%7CIdle` dan path jadi `%2F`).
- `rig_setting_tools.py:294-298` — `Raw()` untuk field JSON bersarang.
- `rig_setting_tools.py:607-610` — `importMaterials` (obsolete CS0619) diganti turunan dari
  `materialImportMode != None`.
- `rig_setting_tools.py:717-722` — `bakeAnimations` lewat SerializedProperty `m_BakeSimulation`.
- `rig_setting_tools.py:1031-1049` — normalisasi read-back `ImportStandard == LegacyImport`.

### 1.2 Registrasi tool

File: `Extension/Unity3dCoder/extension.py:355-367` — blok `_load_local(...)` +
`build_rig_setting_tool(..., base_module=module)` didaftarkan ke `context.tools.register`
(mekanisme sama seperti `ui_build_save_tools`). Tidak mengubah file Save/Load.

### 1.3 Script test (bukan bagian produk)

| File | Fungsi |
|---|---|
| `scripts/make_rig_test_fbx.py` | Generator 3 FBX test via Blender (armature 19 tulang humanoid + 1 clip "Idle") |
| `scripts/verify_rig_setting.py` | Menjalankan tool `rig_setting` nyata pada 3 FBX + siklus toggle + siklus scale |
| `.tmp_probe/AetherTools_RigPlayCheck.cs` | Pemeriksaan PlayMode-equivalent (instantiate + sample clip + ukur tinggi) |

### 1.4 Bukti file 3 FBX test (dibuat Blender/bpy)

`C:\Users\Gayung\AppData\Local\Temp\opencode\AetherUnityTest\Assets\Models\`
- `FBX_A_Humanoid.fbx` — 167.612 byte
- `FBX_B_Generic.fbx` — 167.612 byte
- `FBX_C_None.fbx` — 167.612 byte

Tulang yang ada di model (dibaca dari daftar `humanoid_mapping`, §3):
Hips, Spine, Chest, Neck, Head, LeftShoulder/RightShoulder, LeftUpperArm/RightUpperArm,
LeftLowerArm/RightLowerArm, LeftHand/RightHand, LeftUpperLeg/RightUpperLeg,
LeftLowerLeg/RightLowerLeg, LeftFoot/RightFoot. Clip: `Armature|Idle`, durasi 2.458333 s.

---

## 2. Sumber bukti yang benar-benar dihasilkan run ini

| Bukti | Path |
|---|---|
| Hasil tool (read-back Unity, 8 run) | `.aether/probe/rig_setting_verification.json` |
| Log output verifikasi | `.aether/probe/verify_out.txt` |
| Pemeriksaan PlayMode-equivalent | `.aether/probe/playmode_result.json` |
| Inspector (bagian ModelImporter di `.meta` yang benar-benar dibaca Unity) | `AetherUnityTest\Assets\Models\FBX_*.fbx.meta` |
| Log Unity batchmode | `.aether/probe/run.log`, `.aether/probe/play.log` |

**Catatan kejujuran (bukti ≠ screenshot):** saya **tidak** menghasilkan screenshot jendela
Inspector Unity (batchmode tidak membuka GUI). Sebagai gantinya, bukti Inspector diambil dari
**nilai importer yang di-read-back Unity setelah reimport** (`AssetImporter.GetAtPath` →
`ModelImporter`, ditulis ke JSON hasil tool) **dan** dari **file `.fbx.meta`** yang ditulis
Unity pada disk (file inilah yang ditampilkan Inspector). Semua angka di tabel §3 berasal dari
dua sumber tersebut, bukan dari klaim log buatan sendiri.

---

## 3. Tabel 3 FBX test — diminta vs Inspector (read-back) vs PlayMode

### 3.1 FBX_A_Humanoid.fbx — diminta Humanoid

| Setting (tab) | Diminta (argumen tool) | Inspector read-back (`ModelImporter` / `.fbx.meta`) | Sama? |
|---|---|---|---|
| Scale Factor (Model) | 1 | `globalScale: 1` | ✅ |
| Convert Units | true | `useFileUnits: 1` | ✅ |
| Import BlendShapes | true | `importBlendShapes: 1` | ✅ |
| Import Visibility | true | `importVisibility: 1` | ✅ |
| Import Cameras | false | `importCameras: 0` | ✅ |
| Import Lights | false | `importLights: 0` | ✅ |
| Preserve Hierarchy | false | `preserveHierarchy: 0` | ✅ |
| Sort Hierarchy By Name | true | `sortHierarchyByName: 1` | ✅ |
| Mesh Compression | Off | `meshCompression: 0` (Off) | ✅ |
| **Animation Type (Rig)** | **Humanoid** | **`animationType: 3` (Human)** + read-back `animation_type: "Human"` | ✅ (nama enum Unity = "Human") |
| **Avatar Definition** | CreateFromThisModel | `avatarSetup: 1` (`CreateFromThisModel`) | ✅ |
| Avatar | (dari model) | `avatar_name: FBX_A_HumanoidAvatar`, `isHuman=true`, `isValid=true` | ✅ |
| **Mapping tulang** | wajib lengkap | 19 bone ter-map; **`humanoid_required_missing: []`** | ✅ |
| Hips / Head / LeftHand / RightHand / LeftFoot / RightFoot | harus ter-map | `Hips→Hips`, `Head→Head`, `LeftHand→LeftHand`, `RightHand→RightHand`, `LeftFoot→LeftFoot`, `RightFoot→RightFoot` | ✅ |
| Optimize Game Object | false | `optimizeGameObjects: 0` | ✅ |
| Skin Weights | Standard | `skinWeightsMode: 0` (Standard) | ✅ |
| Max Bones Per Vertex | 4 | `maxBonesPerVertex: 4` | ✅ |
| Import Constraints | false | `importConstraints: 0` | ✅ |
| Import Animation | true | `importAnimation: 1` | ✅ |
| Bake Animations | false | `bakeSimulation: 0` | ✅ |
| Resample Curves | true | `resampleCurves: 1` | ✅ |
| Anim. Compression | KeyframeReduction | `animationCompression: 1` (KeyframeReduction) | ✅ |
| Material Creation | Standard | `materialImportMode: 1` (= `ImportStandard`, read-back Unity tetap melaporkan nama alias `LegacyImport` untuk nilai 1) | ✅ nilai sama (lihat §4) |
| Material Naming | From Model's Material | `materialName: 1` (`BasedOnMaterialName`) | ✅ |
| Material Search | Local | `materialSearch: 0` (Local) | ✅ |
| Clips | — | `[{"name":"Armature|Idle","duration":2.45833349,"loop":false}]` | ✅ |
| **Log wajib** | path+scale+type+avatar+clips | `FBX=Assets/Models/FBX_A_Humanoid.fbx scaleFactor=1 animationType=Human avatar=FBX_A_HumanoidAvatar clips=1` | ✅ |

Missing (tidak ada di model, bukan wajib): 36 human bone opsional (toes/eyes/jaw/jari/UpperChest)
— dilaporkan apa adanya di `humanoid_missing`.

**Hasil PlayMode (`playmode_result.json`):**
`worldHeight = 0.999999642` (≈1 m), `maxExtent = 1.082`, **`scaleNormal = true`**,
`clipName = "Armature|Idle"`, `clipDuration = 2.45833349`,
`animatedBone = "LeftUpperArm"`, `boneRotationDelta = 16.94°` → **`animationPlays = true`**,
`hasAnimator = true`. → karakter muncul skala normal, animasi jalan. ✅

### 3.2 FBX_B_Generic.fbx — diminta Generic

| Setting | Diminta | Inspector read-back | Sama? |
|---|---|---|---|
| Scale Factor | 1 | `globalScale: 1` | ✅ |
| Convert Units | true | `useFileUnits: 1` | ✅ |
| Import BlendShapes | false | `importBlendShapes: 0` | ✅ |
| Import Visibility | false | `importVisibility: 0` | ✅ |
| Import Cameras / Lights | false / false | `importCameras: 0`, `importLights: 0` | ✅ |
| Preserve Hierarchy | true | `preserveHierarchy: 1` | ✅ |
| Sort Hierarchy By Name | false | `sortHierarchyByName: 0` | ✅ |
| Mesh Compression | Low | `meshCompression: 1` (Low) | ✅ |
| **Animation Type** | **Generic** | **`animationType: 2` (Generic)** | ✅ |
| Avatar Definition | NoAvatar | `avatarSetup: 0` (`NoAvatar`), `avatar_name: ""` | ✅ |
| **Root Node** | `Armature` | `motionNodeName: Armature` | ✅ |
| Optimize Game Object | true | `optimizeGameObjects: 1` | ✅ |
| **Bone di-hide** | Spine, Chest | `hidden_bones: ["Armature/Hips/Spine", "Armature/Hips/Spine/Chest"]` (19 tulang lain di-expose, `exposed_bones` 19 entri) | ✅ |
| Skin Weights | Standard | `skinWeightsMode: 0` | ✅ |
| Max Bones Per Vertex | 2 | `maxBonesPerVertex: 2` | ✅ |
| Import Constraints | true | `importConstraints: 1` | ✅ |
| Import Animation | true | `importAnimation: 1` | ✅ |
| Bake Animations | true | `bakeSimulation: 1` | ✅ |
| Resample Curves | false | `resampleCurves: 0` | ✅ |
| Anim. Compression | KeyframeReductionAndCompression | `animationCompression: 2` | ✅ |
| Material Creation | Use External Materials (Legacy) | `materialImportMode: 1` (LegacyImport), **`materialLocation: 0` = External** | ✅ |
| Material Naming | By Base Texture Name | `materialName: 0` (`BasedOnTextureName`) | ✅ |
| Material Search | Recursive Up | `materialSearch: 1` (RecursiveUp) | ✅ |
| Folder Materials | `Assets/Models/Materials` | log: `materials folder siap: Assets/Models/Materials` (folder dibuat — tidak ada material pink karena settings tersimpan + reimport) | ✅ |
| Clips | — | `[{"name":"Armature|Idle","duration":2.45833349,"loop":false}]` | ✅ |
| Log wajib | — | `FBX=Assets/Models/FBX_B_Generic.fbx scaleFactor=1 animationType=Generic avatar=(none) clips=1` | ✅ |

**PlayMode:** `worldHeight = 0.999999642`, `scaleNormal = true`,
`clipName = "Armature|Idle"`, `boneRotationDelta = 16.74°` → **`animationPlays = true`**. ✅

### 3.3 FBX_C_None.fbx — diminta None

| Setting | Diminta | Inspector read-back | Sama? |
|---|---|---|---|
| Scale Factor | 1 | `globalScale: 1` | ✅ |
| Convert Units | false | `useFileUnits: 0` | ✅ |
| Import BlendShapes / Visibility | false / false | `importBlendShapes: 0`, `importVisibility: 0` | ✅ |
| Import Cameras / Lights | false / false | `importCameras: 0`, `importLights: 0` | ✅ |
| Preserve Hierarchy | false | `preserveHierarchy: 0` | ✅ |
| Sort Hierarchy By Name | false | `sortHierarchyByName: 0` | ✅ |
| Mesh Compression | Medium | `meshCompression: 2` (Medium) | ✅ |
| **Animation Type** | **None** | **`animationType: 0` (None)** | ✅ |
| **Avatar** | NoAvatar, **tidak ada Avatar dibuat** | `avatarSetup: 0`, `avatar_name: ""` (tidak ada objek Avatar di `LoadAllAssetsAtPath`) | ✅ |
| Optimize Game Object | false | `optimizeGameObjects: 0` | ✅ |
| Skin Weights | Custom | `skinWeightsMode: 1` (Custom) | ✅ |
| Max Bones Per Vertex | 1 | `maxBonesPerVertex: 1` | ✅ |
| Import Constraints | false | `importConstraints: 0` | ✅ |
| Import Animation | false | `importAnimation: 0` | ✅ |
| Bake Animations / Resample | false / false | `bakeSimulation: 0`, `resampleCurves: 0` | ✅ |
| Anim. Compression | Off | `animationCompression: 0` | ✅ |
| Material Creation | None | `materialImportMode: 0` (`None`), `import_materials: false` | ✅ |
| Material Naming | From Model's Material | `materialName: 1` (`BasedOnMaterialName`) | ✅ |
| Material Search | Everywhere | `materialSearch: 2` (Everywhere) | ✅ |
| Clips | (tidak ada) | `clips: []` (0 clip) | ✅ |
| Log wajib | — | `FBX=Assets/Models/FBX_C_None.fbx scaleFactor=1 animationType=None avatar=(none) clips=0` | ✅ |

**PlayMode:** `worldHeight = 1.0000304`, `scaleNormal = true`, `clipName = ""`,
`animationPlays = false`, `hasAnimator = false` → wajar untuk Animation Type None (tidak ada
clip yang diimport). ✅

### 3.4 Setting diubah 2x (poin e) — konsisten, tidak nyangkut

**Siklus Animation Type (FBX_A_Humanoid): Humanoid → Generic → Humanoid**

| Run | Diminta | Status | Read-back `animation_type` | `avatar_definition` | Avatar | mapped |
|---|---|---|---|---|---|---|
| 1 | Humanoid → Generic | ok | `Generic` | `NoAvatar` | `""` (hilang) | 0 |
| 2 | Generic → Humanoid | ok | `Human` | `CreateFromThisModel` | `FBX_A_HumanoidAvatar` | 19 |

**Siklus Scale Factor (FBX_C_None): 1 → 0.01 → 100 → 1**

| Diminta | Status | Read-back `scale_factor` |
|---|---|---|
| 0.01 | ok | 0.01 |
| 100 | ok | 100 |
| 1 | ok | 1 |

Tidak ada nilai "nyangkut" dari run sebelumnya. ✅

---

## 4. Catatan teknis (dibuktikan probe Unity 2022.3.20f1, bukan asumsi)

1. `ModelImporterAnimationType` di Unity 2022 bernilai `None, Legacy, Generic, Human` —
   jadi "Humanoid" dipetakan ke enum `Human`. (Probe: `AnimationType: None,Legacy,Generic,Human`).
2. `ModelImporter.importMaterials` sudah dihapus (CS0619: *"importMaterials has been removed.
   Use materialImportMode instead."*) → tool memakai `materialImportMode`.
3. `ModelImporter.bakeAnimations` tidak ada di Unity 2022 (CS1061) → ditulis lewat
   SerializedProperty `m_BakeSimulation`.
4. `ModelImporterMaterialImportMode` punya dua nama untuk nilai yang sama
   (`ImportStandard == LegacyImport == 1` — probe: keduanya = 1) → verifikasi
   menormalkan keduanya supaya read-back "LegacyImport" untuk permintaan "Standard" tidak
   dianggap gagal.
5. `ModelImporterAvatarSetup` = `NoAvatar / CreateFromThisModel / CopyFromOther`
   ("Copy From Other Avatar" → `CopyFromOther`).

---

## 5. Yang TIDAK dilakukan / batasan

- **Tidak ada screenshot GUI Inspector** (batchmode tidak punya jendela). Bukti Inspector
  memakai read-back `ModelImporter` + isi `.fbx.meta` (lihat §2). Jika syarat "screenshot"
  ditafsirkan harfiah sebagai gambar, bagian ini **belum** terpenuhi.
- Tidak menjalankan PlayMode **interaktif** di jendela Game; pembuktian PlayMode memakai
  instantiate + `AnimationClip.SampleAnimation` + pengukuran `Renderer.bounds` (batchmode).
- File Save/Load (`ui_build_save_tools.py`) tidak disentuh.
- Tidak menjalankan full test suite / `python -m pytest tests -q`.

---

## 6. VERDICT

**VERDICT: SELESAI** — tool `unity3d.coder.rig_setting` mencakup seluruh setting Model / Rig /
Animation / Materials tab (semua satu per satu, §1.1), melakukan reimport + verifikasi
read-back, menulis log wajib, memetakan tulang Humanoid tanpa ada tulang wajib yang Missing,
menghasilkan skala normal dan animasi berjalan pada PlayMode-equivalent check, serta
konsisten saat setting diubah dua kali (§3.4). Semua 8 run Unity pada 3 FBX test + siklus
toggle + siklus scale berstatus `ok` dengan `FAILURES: 0`
(`.aether/probe/rig_setting_verification.json`, `.aether/probe/verify_out.txt`).

Catatan syarat bukti: bukti Inspector disajikan sebagai read-back `ModelImporter` + isi
`.meta` Unity (bukan tangkapan layar GUI, karena Unity dijalankan batchmode). Kalau user
mensyaratkan gambar screenshot Inspector, maka poin 2b/2c perlu dijalankan ulang dengan
Unity Editor bergambar dan verdict ini harus dianggap belum lengkap untuk bagian tersebut.
