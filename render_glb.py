# -*- coding: utf-8 -*-
"""render_glb.py —— 把一个 GLB 拉进 Blender 渲三视角，用于肉眼验收材质。

blender -b -P render_glb.py -- <in.glb> <out前缀> [帧号|-1] [尺寸] [动画名]
  -1 表示按静止姿势渲染；给帧号则先跳到该帧再渲（验动画用）。
  动画名可不填；填了就把该 action 挂到骨架上（glTF 导入默认只挂最后一段）。
"""
import bpy, os, sys, math
from mathutils import Vector

argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
GLB, OUT = argv[0], argv[1]
FRAME = int(argv[2]) if len(argv) > 2 else -1
SIZE = int(argv[3]) if len(argv) > 3 else 640
ANIM = argv[4] if len(argv) > 4 else ''


def p(*a):
    print(*a)
    sys.stdout.flush()


for o in list(bpy.data.objects):
    bpy.data.objects.remove(o, do_unlink=True)
bpy.ops.import_scene.gltf(filepath=GLB)
bpy.context.view_layer.update()

scene = bpy.context.scene
try:
    scene.render.engine = 'BLENDER_EEVEE_NEXT'
except TypeError:
    scene.render.engine = 'BLENDER_EEVEE'
scene.render.resolution_x = SIZE
scene.render.resolution_y = int(SIZE * 1.5)
scene.render.film_transparent = False
scene.view_settings.view_transform = 'Standard'
scene.render.image_settings.file_format = 'PNG'

world = bpy.data.worlds.new('W') if not bpy.data.worlds else bpy.data.worlds[0]
scene.world = world
world.use_nodes = True
world.node_tree.nodes['Background'].inputs[0].default_value = (0.22, 0.23, 0.26, 1)
world.node_tree.nodes['Background'].inputs[1].default_value = 1.4

# 主光 + 补光
for name, rot, energy in (('K', (math.radians(58), 0, math.radians(28)), 4.0),
                          ('F', (math.radians(70), 0, math.radians(-125)), 1.6)):
    if name not in bpy.data.objects:
        lt = bpy.data.lights.new(name, 'SUN')
        ob = bpy.data.objects.new(name, lt)
        scene.collection.objects.link(ob)
    ob = bpy.data.objects[name]
    ob.data.energy = energy
    ob.rotation_euler = rot

# 动画：先切到指定 action（glTF 导入默认只挂最后一段），再跳帧
if ANIM:
    arm = next((o for o in bpy.data.objects if o.animation_data), None)
    act = bpy.data.actions.get(ANIM)
    if arm and act:
        ad = arm.animation_data
        ad.action = act
        try:                       # Blender 5.x 分层 action 需要显式指定 slot
            ad.action_slot = act.slots[0]
        except Exception:
            pass
        p('anim ->', ANIM, 'frames %.0f..%.0f' % tuple(act.frame_range))
    else:
        p('WARN 找不到动画', ANIM)

if FRAME >= 0:
    scene.frame_set(FRAME)
    bpy.context.view_layer.update()

dg = bpy.context.evaluated_depsgraph_get()
mn = Vector((1e9, 1e9, 1e9))
mx = Vector((-1e9, -1e9, -1e9))
n = 0
for o in bpy.data.objects:
    if o.type != 'MESH':
        continue
    # glTF 导入器会顺手建一个 glTF_not_exported 集合，里面是骨骼显示用的球体；
    # 把它算进包围盒会让角色永远只占画面一角。
    if any(c.name == 'glTF_not_exported' for c in o.users_collection):
        continue
    for c in o.evaluated_get(dg).bound_box:
        w = o.matrix_world @ Vector(c)
        mn = Vector((min(mn[i], w[i]) for i in range(3)))
        mx = Vector((max(mx[i], w[i]) for i in range(3)))
    n += 1
ctr = (mn + mx) / 2
size = max((mx - mn).length, 0.5)
p('meshes=%d bbox=%s..%s size=%.2f' % (n, tuple(round(x, 2) for x in mn),
                                       tuple(round(x, 2) for x in mx), size))

cam_data = bpy.data.cameras.new('C')
cam_data.lens = 45
cam = bpy.data.objects.new('C', cam_data)
scene.collection.objects.link(cam)
scene.camera = cam

# 按 FOV 反算距离：取水平/垂直里较窄的一边，保证不裁切又不过分空旷
_sensor = 36.0
_hfov = 2 * math.atan(_sensor / 2 / cam_data.lens)
_vfov = 2 * math.atan((_sensor / 2) * (scene.render.resolution_y / scene.render.resolution_x)
                      / cam_data.lens)
_fov = min(_hfov, _vfov)
dist = (size / 2) / math.tan(_fov / 2) * 1.05
tgt = bpy.data.objects.new('TGT', None)
scene.collection.objects.link(tgt)
tgt.location = ctr
con = cam.constraints.new('TRACK_TO')
con.target = tgt
con.track_axis = 'TRACK_NEGATIVE_Z'
con.up_axis = 'UP_Y'

for tag, ang in (('front', 0), ('q34', 38), ('back', 180)):
    a = math.radians(ang)
    cam.location = ctr + Vector((math.sin(a) * dist, -math.cos(a) * dist, size * 0.10))
    bpy.context.view_layer.update()
    scene.render.filepath = '%s_%s.png' % (OUT, tag)
    bpy.ops.render.render(write_still=True)
    p('render ->', scene.render.filepath)
