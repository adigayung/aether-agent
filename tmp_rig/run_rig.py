"""Run a blender script and capture its JSON payload; print a compact summary.

Usage: python tmp_rig\run_rig.py <blender-script> <out-json> -- <args...>
"""
import json
import subprocess
import sys
from pathlib import Path

BLENDER = r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe"
BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
END = "<<<BLENDERCODER_JSON_END>>>"


def run(script, args, timeout=1800):
    cmd = [BLENDER, "--background", "--factory-startup", "--python", script, "--"] + list(args)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = proc.stdout or ""
    if BEGIN not in out:
        sys.stderr.write(out[-4000:] + "\n" + (proc.stderr or "")[-2000:])
        raise SystemExit("no JSON payload from %s" % script)
    body = out.split(BEGIN, 1)[1].split(END, 1)[0].strip()
    return json.loads(body), out


def main():
    script = sys.argv[1]
    dest = sys.argv[2]
    args = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    payload, raw = run(script, args)
    Path(dest).write_text(json.dumps(payload, indent=1), encoding="utf-8")
    ok = payload.get("ok")
    rep = payload.get("report") if ok else payload
    if not ok:
        print("FAILED", payload.get("error_type"), payload.get("error"), payload.get("where"))
        return 1
    print("ok report ->", dest)
    for key in (
        "detected_pose", "arm_angle_deg", "pose_mode", "manual_fix_required",
        "warnings", "head_to_arm_max_weight", "manual_fix_reasons",
    ):
        if key in rep:
            print("  %s = %r" % (key, rep[key]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
