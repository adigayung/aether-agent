"""Run a raw blender python script on several inputs and dump stdout."""
import subprocess, sys

BLENDER = r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe"
script = sys.argv[1]
pairs = sys.argv[2:]
for i in range(0, len(pairs), 2):
    p, label = pairs[i], pairs[i + 1]
    cmd = [BLENDER, "--background", "--factory-startup", "--python", script, "--", p, label]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    out = "\n".join(l for l in (r.stdout or "").splitlines()
                    if not l.startswith(("Blender", "Read blend", "Info:", "Warning:"))
                    and "INFO" not in l and "handled" not in l)
    print("=====", label, "=====")
    print(out.strip())
