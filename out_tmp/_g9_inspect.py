
import bpy, sys, json
args = sys.argv[sys.argv.index("--") + 1:]
path = args[0]
if path.lower().endswith(".fbx"):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=path)
else:
    bpy.ops.wm.open_mainfile(filepath=path)
objs = sorted(o.name for o in bpy.data.objects)
mats = sorted(m.name for m in bpy.data.materials)
tex_info = []
for m in bpy.data.materials:
    if not m.use_nodes:
        continue
    for n in m.node_tree.nodes:
        if n.type == "TEX_IMAGE" and n.image is not None:
            links = [l.to_socket.name for l in m.node_tree.links if l.from_node == n]
            tex_info.append({"material": m.name, "node": n.name,
                             "image": n.image.name, "to": links})
print("<<<BLENDERCODER_JSON_BEGIN>>>")
print(json.dumps({"objects": objs, "materials": mats, "textures": tex_info}))
print("<<<BLENDERCODER_JSON_END>>>")
