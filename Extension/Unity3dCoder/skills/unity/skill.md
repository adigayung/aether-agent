# Unity Extension Skill

Ground rules for working on a Unity project with the **Unity3dCoder** extension
(`unity3d.coder`). This is a rules sheet, not a tutorial.

## Hard rules

1. **`Assets/` is what you edit. `Library/` is cache — never touch it.**
   The same applies to `Temp/`, `Build/`, `*.csproj`, `*.sln` and
   `ProjectSettings/ProjectVersion.txt`: generated/cache/output, read-only for
   the agent. `unity3d.coder.safe_edit` refuses them.
2. **One `.cs` file = one main class, and the file name equals the class name.**
   Unity requires this for `MonoBehaviour` / `ScriptableObject` scripts.
3. **No constructor in a `MonoBehaviour`** — initialise in `Awake()` (own
   references) or `Start()` (references to other objects). Constructors run on
   a thread Unity does not allow for most engine API calls.
4. **No `Find()` / `GetComponent()` inside `Update()`** when it can be cached:
   cache the reference once in `Awake()`, then reuse the field.
5. **Never modify `ProjectSettings/`** (including `ProjectSettings/ProjectVersion.txt`)
   unless the user explicitly asks for it.
6. **On a compile error, read the error from `Editor.log` first** — never guess
   the message, the file or the line. Fix what the log actually says.

## Working order

```
scan   ->  parse scene/script  ->  edit  ->  meta check  ->  compile check
```

| Step | Tool | Purpose |
|---|---|---|
| scan | `unity3d.coder.project_scan` | Unity version, folder layout, `*.asmdef` list |
| parse | `unity3d.coder.scene_parse` | GameObjects, components, prefab references of a `.unity` scene |
| parse | `unity3d.coder.script_scan` | classes, `MonoBehaviour`/`ScriptableObject` inheritance, `SerializeField`, methods |
| edit | `unity3d.coder.safe_edit` | guarded edit inside `Assets/` |
| meta | `unity3d.coder.meta_check` | assets without `.meta`, duplicated GUIDs |
| compile | `unity3d.coder.compile_check` | Unity compile check (requires approval, launches the Editor) |
| dump | `unity3d.coder.editor_dump` | structured data straight from the Editor (requires approval) |

Notes on the order:

- `project_scan` before anything else — it tells you which Unity version the
  project targets and where the assemblies (`*.asmdef`) live.
- `meta_check` after an edit: a new/deleted asset without its `.meta` (or a
  duplicated GUID) breaks references in scenes and prefabs even when the C#
  compiles.
- `compile_check` last: it is the only step that proves the project still
  compiles. Do not claim success without it.

## Status of this extension

`v0.1.0` is a **skeleton**: tools exist and are registered, paths are checked
against the AETHER workspace boundary, `safe_edit` refuses the forbidden
locations — but every operation still answers `not_implemented`. Nothing here
starts the Unity Editor or writes to a Unity project.
