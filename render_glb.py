# -*- coding: utf-8 -*-
"""render_glb.py —— 把一个 GLB 拉进 Blender 渲三视角，用于肉眼验收材质。

blender -b -P render_glb.py -- <in.glb> <out前缀> [帧号|-1] [尺寸]
  -1 表示按静止姿势渲染；给帧号则先跳到该帧再渲（验动画用）。
"""
import bpy, os, sys, math
from mathutils import Vector

argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
GLB, OUT = argv[0], argv[1]
FRAME = int(argv[2]) if len(argv) > 2 else -1
SIZE = int(argv[3]) if len(argv) > 3 else 640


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

# 动画：跳到目标帧（先让 action 生效）
if FRAME >= 0:
    scene.frame_set(FRAME)
    bpy.context.view_layer.update()

dg = bpy.context.evaluated_depsgraph_get()
mn = Vector((1e9, 1e9, 1e9))
mx = Vector((-1e9, -1e9, -1e9))
n = 0
skipped = 0
for o in bpy.data.objects:
    if o.type != 'MESH':
        continue
    # 骨骼显示球要排除在取景包围盒之外（C1）。
    # Blender 导入 glTF 的骨骼时会生成 42 顶点的「棱角球」等显示用网格，
    # 它们没有 glTF_not_exported 标记，会被算进 bbox —— 实测把 bbox 撑到 6.09，
    # 相机按 FOV 反算的距离跟着变远，人物在验收图里只有画面一小块。
    # 判据只看顶点数：真实部件最少的实测是 64 顶点（EyeGlow），骨骼球是 42，
    # 阈值取 60 就能干净分开，不依赖骨名（不认英雄、不认命名）。
    if len(o.data.vertices) < 60:
        skipped += 1
        continue
    for c in o.evaluated_get(dg).bound_box:
        w = o.matrix_world @ Vector(c)
        mn = Vector((min(mn[i], w[i]) for i in range(3)))
        mx = Vector((max(mx[i], w[i]) for i in range(3)))
    n += 1
if n == 0:            # 全被过滤掉了（极端情况：只剩骨骼显示球）→ 退回不过滤再算一遍
    for o in bpy.data.objects:
        if o.type != 'MESH':
            continue
        for c in o.evaluated_get(dg).bound_box:
            w = o.matrix_world @ Vector(c)
            mn = Vector((min(mn[i], w[i]) for i in range(3)))
            mx = Vector((max(mx[i], w[i]) for i in range(3)))
        n += 1
    p('WARN 取景时所有网格都被判定为骨骼显示球，已不过滤重算（meshes=%d）' % n)
ctr = (mn + mx) / 2
size = max((mx - mn).length, 0.5)
p('meshes=%d (跳过骨骼球 %d) bbox=%s..%s size=%.2f'
  % (n, skipped, tuple(round(x, 2) for x in mn),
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
