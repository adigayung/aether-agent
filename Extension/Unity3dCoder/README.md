# Unity3dCoder Extension

**Unity3dCoder** (`unity3d.coder`) is the AETHER extension for **Unity project
intelligence and safe editing**. It reads a Unity project (version, folders,
assemblies, scenes, C# scripts, `.meta` files) and edits it under a strict
guard: only `Assets/` may change, cache/generated locations are refused.

> **Status: `v0.2.0` — 4 READ-ONLY tools implemented, 3 tools still skeleton.**
> `project_scan`, `scene_parse`, `script_scan` and `meta_check` really scan the
> Unity project (nothing is written, the Unity Editor is never launched).
> `safe_edit`, `compile_check` and `editor_dump` still answer
> `{"status": "not_implemented"}`.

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
│   └── unity_tools.py     # _UnityTool base + 7 skeleton tools + build_unity_tools()
├── services/
│   ├── __init__.py
│   └── unity_service.py   # Unity3dCoderService skeleton (__init__ / shutdown / placeholders)
├── skills/
│   └── unity/
│       └── skill.md       # ground rules (NOT registered via ctx.skills.register)
└── tests/
    └── test_skeleton.py
```

## Config keys (declared in `register`)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `editor_path` | `path` | `""` | Path to the Unity Editor executable |
| `compile_check_enabled` | `boolean` | `True` | Whether compile checks are allowed |
| `compile_timeout` | `integer` | `300` | Compile-check timeout (seconds) |

`editor_path` is declared with `type="path"` and `default=""`. AETHER's `path`
type rejects an empty default, so `register` falls back to `type="string"` with
the same `default=""` — the key is always available.

`register` declares **only** these config keys — no tool, no skill, no UI and no
service capability. The service instance is built lazily in `enable` and
attached to the service capability metadata
(`metadata["service_instance"]`, same shape as the Playwright extension); the
tools are registered from `enable` through `context.tools.register`.

## The 7 tools (all `unity3d.coder.*`)

| Tool id | Input | Output | Access |
|---|---|---|---|
| `unity3d.coder.project_scan` | `project_root` | `unity_version`, `has_assets/has_packages/has_project_settings`, `packages`, `asmdefs` (IMPLEMENTED) | read-only |
| `unity3d.coder.scene_parse` | `scene_path` (`.unity`) | `game_objects`, `monobehaviours`, `missing_scripts`, `broken_prefab_refs` (IMPLEMENTED) | read-only |
| `unity3d.coder.script_scan` | `path` (`.cs` file or folder) | per file: `classes` (name/base/methods/serialize_fields/public_fields), `usings` (IMPLEMENTED) | read-only |
| `unity3d.coder.meta_check` | `project_root` | `total_files`, `total_meta`, `missing_meta`, `invalid_meta`, `duplicate_guid` (IMPLEMENTED) | read-only |
| `unity3d.coder.safe_edit` | `file_path`, `edit_instruction` | refusal or `not_implemented` | requires approval |
| `unity3d.coder.compile_check` | `project_root`, `editor_path` (optional) | `not_implemented` (no Unity launch) | requires approval |
| `unity3d.coder.editor_dump` | `project_root`, `dump_type` | `not_implemented` (no editor script, no Unity launch) | requires approval |

Every read tool answers `{"status": "error", "reason": "..."}` (never raises) for
a wrong suffix, a missing file or unparseable content; only the workspace
boundary (path traversal / symlink escape) is rejected with
`ToolValidationError`. `Library/`, `Temp/`, `Build/` and `Obj/` are never
entered. PyYAML is used when importable (it already ships in this environment)
— no new dependency is declared.


### Safety rules already enforced by the skeleton

- **Workspace boundary** — every path argument is resolved with the existing
  AETHER helper (`agent_ai.tools.filesystem._resolve_within_root`), so path
  traversal and symlink/junction escapes are rejected with a
  `ToolValidationError`.
- **`safe_edit` refusals** — `Library/`, `Temp/`, `Build/`, `*.csproj`, `*.sln`
  and `ProjectSettings/ProjectVersion.txt` are always denied
  (`{"status": "denied", ...}`). An allowed target returns
  `{"status": "not_implemented"}` and **no file is written**.
- **Declarative impact** — read tools declare `ActionClass.READ_ONLY`; the
  write tool declares `WORKSPACE_WRITE`, the Unity-launching tools declare
  `COMMAND_EXECUTION`, all three with `approval_mode = PolicyMode.REQUIRE_APPROVAL`.
- **Type guards** — `scene_parse` only accepts `.unity`, `script_scan` only a
  `.cs` file or a folder.

## Skill

`skills/unity/skill.md` holds the working rules (Assets vs Library, one
class per file, no constructor in `MonoBehaviour`, cache `GetComponent` in
`Awake`, scan → parse → edit → meta check → compile check, read `Editor.log`
instead of guessing, never touch `ProjectSettings` unless asked). Like the
Playwright extension it is a plain file — it is **not** registered through
`context.skills.register`.

## Lifecycle

- `register(context)` — declares the 3 config keys.
- `enable(context)` — lazily builds `Unity3dCoderService`, attaches it to the
  service capability metadata, registers the 7 tools.
- `disable(context)` — calls `service.shutdown()` and resets the
  tool-registration flag.

Importing `extension.py` (or the service/tools modules) has **no side effects**.

## Implemented (v0.2.0) — 4 read tools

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

## Not implemented yet (still skeleton)

- `safe_edit` — guards only; the edit engine is not implemented
- `compile_check` — does not launch the Unity Editor
- `editor_dump` — no editor script generation, no Unity run, no `Editor.log` reading

## Tests

```bash
python -m pytest Extension/Unity3dCoder/tests -q
```

* `tests/test_skeleton.py` — manifest validity (`api_version == "1"`), the
  extension module is importable with no side effects, `build_unity_tools`
  returns the 7 tools with the `unity3d.coder.` prefix, declarative permission
  flags, workspace boundary, no process spawning.
* `tests/test_read_tools.py` — builds a fake Unity project in `tmp_path` and
  exercises `project_scan`, `scene_parse` (PyYAML + fallback), `script_scan`,
  `meta_check`, plus traversal rejection, wrong-suffix rejection and a
  "nothing is written" assertion.
