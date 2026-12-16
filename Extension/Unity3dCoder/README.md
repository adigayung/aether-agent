# Unity3dCoder Extension

**Unity3dCoder** (`unity3d.coder`) is the AETHER extension for **Unity project
intelligence and safe editing**. It reads a Unity project (version, folders,
assemblies, scenes, C# scripts, `.meta` files), edits it under a strict guard
(only `Assets/` may change, cache/generated locations are refused), and can run
the Unity Editor in batch mode for a compile check or an editor dump.

> **Status: `v0.2.0` — all 7 tools implemented, no skeleton left.**
> `project_scan`, `scene_parse`, `script_scan`, `meta_check`, `safe_edit`,
> `compile_check` and `editor_dump` all really work.
> `Unity3dCoderService.SKELETON_METHODS == ()` and
> `service.info()["status"] == "complete"` — nothing answers
> `{"status": "not_implemented"}` any more.

## Identity

| Field | Value |
|---|---|
| Folder | `Extension/Unity3dCoder/` |
| `manifest.id` | `unity3d.coder` (the identity — not the folder name) |
| Version | `0.1.0` (manifest) / code `v0.2.0` |
| `api_version` | `"1"` |

## Layout

```
Extension/Unity3dCoder/
├── manifest.json          # id / name / version / description / api_version
├── extension.py           # register (config only) / enable (service + tools) / disable
├── __init__.py            # from .extension import extension
├── pyproject.toml
├── README.md
├── tools/
│   ├── __init__.py
│   └── unity_tools.py     # _UnityTool base + 7 tools + build_unity_tools()
├── services/
│   ├── __init__.py
│   └── unity_service.py   # Unity3dCoderService (all 7 operations implemented)
├── skills/
│   └── unity/
│       └── skill.md       # ground rules (NOT registered via ctx.skills.register)
└── tests/
    ├── test_skeleton.py
    ├── test_read_tools.py
    └── test_safe_edit.py (+ the safe_edit / compile_check / editor_dump tests)
```

## Config keys (declared in `register`)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `editor_path` | `path` | `""` | Path to the Unity Editor executable |
| `compile_check_enabled` | `boolean` | `True` | Whether compile checks are allowed |
| `compile_timeout` | `integer` | `300` | Compile-check timeout (seconds) |
| `editor_dump_enabled` | `boolean` | `True` | Whether `editor_dump` may launch Unity |

`editor_path` is declared with `type="path"` and `default=""`. AETHER's `path`
type rejects an empty default, so `register` falls back to `type="string"` with
the same `default=""` — the key is always available.

`register` declares **only** these config keys — no tool, no skill, no UI and no
service capability. The service instance is built lazily in `enable` and
attached to the service capability metadata
(`metadata["service_instance"]`, same shape as the Playwright extension); the
tools are registered from `enable` through `context.tools.register`.

## The 7 tools (all `unity3d.coder.*`) — all implemented

| Tool id | Input | Output | Access |
|---|---|---|---|
| `unity3d.coder.project_scan` | `project_root` | `unity_version`, `has_assets/has_packages/has_project_settings`, `packages`, `asmdefs` | read-only |
| `unity3d.coder.scene_parse` | `scene_path` (`.unity`) | `game_objects`, `monobehaviours`, `missing_scripts`, `broken_prefab_refs` | read-only |
| `unity3d.coder.script_scan` | `path` (`.cs` file or folder) | per file: `classes` (name/base/methods/serialize_fields/public_fields), `usings` | read-only |
| `unity3d.coder.meta_check` | `project_root` | `total_files`, `total_meta`, `missing_meta`, `invalid_meta`, `duplicate_guid` | read-only |
| `unity3d.coder.safe_edit` | `file_path`, `old_text`, `new_text` (`edit_instruction` optional) | `status`, `path`, `replaced`, `preview` — or `denied` / `error` | requires approval |
| `unity3d.coder.compile_check` | `project_root`, `editor_path` (optional) | `compiled`, `errors`, `error_count`, `exit_code`, `log_path` | requires approval |
| `unity3d.coder.editor_dump` | `project_root`, `dump_type` (`scene`/`hierarchy`/`log`), `editor_path`, `scene_path` | `items`, `item_count`, `truncated`, `errors`, `log_path` (or `lines` for `log`) | requires approval |

Every tool answers a dict and never raises for bad input, a missing file,
unparseable content or a Unity failure; terminal statuses are `ok`, `error`,
`skipped`, `timeout` (+ `denied` from the `safe_edit` guard). Only the workspace
boundary (path traversal / symlink escape) is rejected with
`ToolValidationError`. `Library/`, `Temp/`, `Build/` and `Obj/` are never
entered. PyYAML is used when importable — no new dependency is declared.

### Safety rules enforced

- **Workspace boundary** — every path argument is resolved with the existing
  AETHER helper (`agent_ai.tools.filesystem._resolve_within_root`), so path
  traversal and symlink/junction escapes are rejected with a
  `ToolValidationError`.
- **`safe_edit` guard** — `Library/`, `Temp/`, `Build/`, `*.csproj`, `*.sln`,
  `ProjectSettings/ProjectVersion.txt`, non-`.cs` files and anything outside
  `Assets/` are always denied by the tool layer
  (`{"status": "denied", "tool": ..., "file_path": ..., "reason": ...}`);
  nothing is written. Inside `Assets/`, the service performs one exact
  `old_text` → `new_text` replacement (must occur exactly once, no dangerous
  patterns), verifies by re-reading the file and restores the old content when
  the write or the verification fails. `.meta` files are never touched.
- **Unity launches are guarded** — `compile_check` / `editor_dump` run
  `-batchmode -quit -nologo` with a log in a **private temp folder** (never
  inside the Unity project), respect `compile_timeout` (the process is killed
  on timeout → `status: "timeout"`), and require `editor_path` (argument or
  config). `editor_dump` with `scene`/`hierarchy` writes a temporary
  `Assets/Editor/AetherTools.cs` and removes it (plus the `Assets/Editor`
  folder when the call created it) after Unity exits. `dump_type="log"` never
  launches Unity.
- **Declarative impact** — read tools declare `ActionClass.READ_ONLY`;
  `safe_edit` declares `WORKSPACE_WRITE`, `compile_check` / `editor_dump`
  declare `COMMAND_EXECUTION`, all three with
  `approval_mode = PolicyMode.REQUIRE_APPROVAL`.
- **Type guards** — `scene_parse` only accepts `.unity`, `script_scan` only a
  `.cs` file or a folder, `editor_dump` only `scene` / `hierarchy` / `log`.

## Skill

`skills/unity/skill.md` holds the working rules (Assets vs Library, one
class per file, no constructor in `MonoBehaviour`, cache `GetComponent` in
`Awake`, scan → parse → edit → meta check → compile check, read `Editor.log`
instead of guessing, never touch `ProjectSettings` unless asked). Like the
Playwright extension it is a plain file — it is **not** registered through
`context.skills.register`.

## Lifecycle

- `register(context)` — declares the config keys.
- `enable(context)` — lazily builds `Unity3dCoderService`, attaches it to the
  service capability metadata, registers the 7 tools.
- `disable(context)` — calls `service.shutdown()` and resets the
  tool-registration flag.

`service.info()` reports the state as a plain dict:

```json
{
  "extension_id": "unity3d.coder",
  "editor_path": "",
  "compile_check_enabled": true,
  "compile_timeout": 300,
  "editor_dump_enabled": true,
  "status": "complete",
  "implemented_tools": ["project_scan", "scene_parse", "script_scan", "meta_check",
                        "safe_edit", "compile_check", "editor_dump"],
  "skeleton_tools": [],
  "shutdown": false
}
```

Importing `extension.py` (or the service/tools modules) has **no side effects**.

## Example outputs — `safe_edit`, `compile_check`, `editor_dump`

Short, real payloads (keys and shapes come straight from the service).

### `safe_edit`

Success — one exact replacement inside `Assets/`:

```json
{
  "status": "ok",
  "tool": "unity3d.coder.safe_edit",
  "path": "Assets/Scripts/Player.cs",
  "replaced": 1,
  "preview": "        moveSpeed = 6.5f;\n"
}
```

Refused by the tool guard (forbidden location / non-`.cs` / outside `Assets/`):

```json
{
  "status": "denied",
  "tool": "unity3d.coder.safe_edit",
  "file_path": "J:/MyUnityProject/Library/Packets/cache.cs",
  "reason": "'library/' adalah cache/temp/output Unity — tidak boleh diedit (hanya Assets/ yang boleh diubah)."
}
```

Refused by the service (uniqueness / verification), still nothing written:

```json
{
  "status": "error",
  "tool": "unity3d.coder.safe_edit",
  "reason": "old_text tidak unik: ditemukan 2x di file."
}
```

### `compile_check`

Success — Unity ran and reported no compile error:

```json
{
  "status": "ok",
  "tool": "unity3d.coder.compile_check",
  "compiled": true,
  "errors": [],
  "error_count": 0,
  "exit_code": 0,
  "log_path": "C:/Users/me/AppData/Local/Temp/unity3d_coder_compile_xxx/compile_check.log"
}
```

Compile failure read from Unity's log (reported as-is, nothing is fixed):

```json
{
  "status": "ok",
  "tool": "unity3d.coder.compile_check",
  "compiled": false,
  "errors": [
    {
      "file": "Assets/Scripts/Player.cs",
      "line": 42,
      "line_number": 42,
      "message": "Assets/Scripts/Player.cs(42,13): error CS1002: ; expected",
      "raw": "Assets/Scripts/Player.cs(42,13): error CS1002: ; expected"
    }
  ],
  "error_count": 1,
  "exit_code": 1,
  "log_path": "C:/Users/me/AppData/Local/Temp/unity3d_coder_compile_xxx/compile_check.log"
}
```

Rejected before Unity is launched (no editor path):

```json
{
  "status": "error",
  "tool": "unity3d.coder.compile_check",
  "project_root": "J:/MyUnityProject",
  "reason": "editor_path belum di-set: isi argumen editor_path atau config editor_path; Unity tidak dijalankan."
}
```

Disabled through config (`compile_check_enabled = False`):

```json
{
  "status": "skipped",
  "tool": "unity3d.coder.compile_check",
  "reason": "compile_check dinonaktifkan lewat config (compile_check_enabled = False); Unity tidak dijalankan.",
  "compiled": false,
  "errors": []
}
```

### `editor_dump`

Success — `dump_type: "scene"` (Unity launched, temporary script removed afterwards):

```json
{
  "status": "ok",
  "tool": "unity3d.coder.editor_dump",
  "dump_type": "scene",
  "scene": "Assets/Scenes/Main.unity",
  "items": [
    {"name": "Main Camera", "path": "Main Camera", "components": ["Transform", "Camera", "AudioListener"]},
    {"name": "Player", "path": "Player", "components": ["Transform", "PlayerController"]}
  ],
  "item_count": 2,
  "truncated": false,
  "errors": [],
  "error_count": 0,
  "exit_code": 0,
  "log_path": "C:/Users/me/AppData/Local/Temp/unity3d_coder_dump_xxx/editor_dump.log"
}
```

`dump_type: "log"` — only reads the last `Editor.log`, Unity is not launched:

```json
{
  "status": "ok",
  "tool": "unity3d.coder.editor_dump",
  "dump_type": "log",
  "lines": ["Refreshing native plugins compatible for Editor ..."],
  "line_count": 4213,
  "truncated": true,
  "errors": [],
  "error_count": 0,
  "log_path": "C:/Users/me/AppData/Local/Unity/Editor/Editor.log",
  "unity_launched": false
}
```

Rejected — unknown `dump_type` (nothing is launched):

```json
{
  "status": "error",
  "tool": "unity3d.coder.editor_dump",
  "project_root": "J:/MyUnityProject",
  "dump_type": "prefabs",
  "reason": "dump_type tidak dikenal: 'prefabs'. Pilihan yang didukung: scene, hierarchy, log."
}
```

Rejected — no editor path / Unity produced no dump:

```json
{
  "status": "error",
  "tool": "unity3d.coder.editor_dump",
  "dump_type": "hierarchy",
  "reason": "editor_path belum di-set: isi argumen editor_path atau config editor_path; Unity tidak dijalankan.",
  "items": []
}
```

```json
{
  "status": "error",
  "tool": "unity3d.coder.editor_dump",
  "dump_type": "scene",
  "reason": "Unity tidak menghasilkan dump JSON (exit code 1); tidak ada data Editor yang bisa dibaca.",
  "items": [],
  "errors": ["Assets/Scenes/Main.unity(12,4): error CS0103: ..."],
  "error_count": 1,
  "exit_code": 1,
  "log_path": "C:/Users/me/AppData/Local/Temp/unity3d_coder_dump_xxx/editor_dump.log"
}
```

## Implemented (v0.2.0) — all 7 tools

- `project_scan` — `ProjectSettings/ProjectVersion.txt` (`m_EditorVersion`),
  folder presence, `Packages/manifest.json` dependencies, recursive `*.asmdef`
  under `Assets/` (name from the JSON, file stem when the JSON is invalid)
- `scene_parse` — multi-document YAML of a `.unity` file: GameObjects
  (`m_Name`), components (`m_GameObject` fileID → Transform / RectTransform /
  MonoBehaviour / …), MonoBehaviour `m_Script` GUID + fileID, `missing_scripts`
  (empty / zero script GUID) and `broken_prefab_refs` (`m_PrefabInstance`,
  `m_PrefabAsset`, `m_SourcePrefab` with an empty GUID). GUIDs are only
  reported, never resolved. PyYAML is used when importable, otherwise a
  built-in line parser writes the same payload (`"parser": "fallback"`)
- `script_scan` — regex scan (no Roslyn): class + base class, `[SerializeField]`
  fields, public fields, method names + first signature line, `using`
  namespaces. Paths are reported the Unity way (`Assets/...`)
- `meta_check` — `missing_meta`, `invalid_meta` (no/empty `guid:`),
  `duplicate_guid` (same GUID on 2+ assets), `total_files` / `total_meta`
- `safe_edit` — guarded single exact replacement in a `.cs` file inside
  `Assets/` (write + re-read verification, rollback on failure, `.meta` and
  every cache/generated path untouched)
- `compile_check` — batch-mode Unity run with a log in a temp folder;
  `compiled`, parsed `errors` (up to 20), `exit_code`, `log_path`, timeout kill
- `editor_dump` — `log` reads the last `Editor.log`; `scene` / `hierarchy` drop
  a temporary `Assets/Editor/AetherTools.cs`, run Unity
  (`-executeMethod AetherTools.Dump`) and remove it again. Output is truncated
  (max 50 GameObjects, 100 log lines, 20 errors)

## Tests

```bash
python -m pytest Extension/Unity3dCoder/tests -q
```

* `tests/test_skeleton.py` — manifest validity (`api_version == "1"`), the
  extension module is importable with no side effects, `build_unity_tools`
  returns the 7 tools with the `unity3d.coder.` prefix, declarative permission
  flags, workspace boundary, `safe_edit` refusals.
* `tests/test_read_tools.py` — builds a fake Unity project in `tmp_path` and
  exercises `project_scan`, `scene_parse` (PyYAML + fallback), `script_scan`,
  `meta_check`, plus traversal rejection, wrong-suffix rejection and a
  "nothing is written" assertion.
* `tests/test_safe_edit.py` — the guarded edit path: allowed replacement,
  refused locations, refused non-`.cs` / outside `Assets/`, uniqueness and
  rollback, `.meta` untouched.
