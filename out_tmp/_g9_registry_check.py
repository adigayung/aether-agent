"""Registry check: pastikan texture_assign & object_rename terdaftar."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

TOOLS_PATH = ROOT / "Extension" / "BlenderCoder" / "tools" / "blender_tools.py"
spec = importlib.util.spec_from_file_location("_g9_reg_tools", str(TOOLS_PATH))
mod = importlib.util.module_from_spec(spec)
sys.modules["_g9_reg_tools"] = mod
spec.loader.exec_module(mod)

tools = mod.build_blender_tools(object())
names = [t.name for t in tools]
targets = ["blender.coder.texture_assign", "blender.coder.object_rename"]
for name in targets:
    tool = next((t for t in tools if t.name == name), None)
    if tool is None:
        print("MISSING:", name)
    else:
        print("REGISTERED:", name,
              "| op:", tool.operation,
              "| approval:", tool.requires_approval,
              "| required:", tool.input_schema["required"])

old = ["blender.coder.material_rename", "blender.coder.texture_pack",
       "blender.coder.inspect", "blender.coder.import"]
print("Old tools still present:", all(n in names for n in old))
print("Total blender tools:", len(names))
