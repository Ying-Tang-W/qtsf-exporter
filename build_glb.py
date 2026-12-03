# -*- coding: utf-8 -*-
"""build_glb.py —— 一步导出：模型 + 真实权重 + 全局单 skin + 骨架 + 动画

用法：
  python build_glb.py --pack <rebuild目录> [--anims <anims目录>] --out xx.glb
                      [--filter 关键字] [--limit N] [--skip-scene]
                      [--all-parts] [--include-static] [--list-anims] [--engine v5|v4]

例：
  python build_glb.py \
    --pack   ../提取输出/15200/packs/3200015213/rebuild \
    --anims  ../提取输出/15200/anims \
    --out    ../提取输出/15200/glb/15200_animated_v5.glb \
    --filter Hero --skip-scene

--pack 是 SF(.bin) 目录（含 Transform / SkinnedMeshRenderer / Mesh），
--anims 是 *.anim.bin 目录。不给 --anims 就只导静态模型。
"""
import os, sys, glob, argparse, time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import t_sf
from g_glb import MergedScene
from g_glb_v4 import collect_parts, export_glb_v4
from g_glb_v5 import export_glb_v5
from g_anim_v4 import parse_clip


def load_scene(rb_dir):
    sfs = []
    for f in sorted(os.listdir(rb_dir)):
        if not f.endswith('.bin'):
            continue
        try:
            sfs.append(t_sf.load(os.path.join(rb_dir, f)))
        except Exception:
            pass
    if not sfs:
        raise SystemExit('没有可用的 SF: %s' % rb_dir)
    # 场景 SF = Transform 数量最多的那个
    scene_sf = max(sfs, key=lambda s: sum(1 for o in s.objects.values() if o.class_id == 4))
    return MergedScene(scene_sf, sfs), sfs


def load_clips(anim_dir, name_filter=None, limit=None, skip_scene=False):
    clips = []
    for f in sorted(glob.glob(os.path.join(anim_dir, '*.anim.bin'))):
        try:
            c = parse_clip(open(f, 'rb').read())
        except Exception:
            continue
        nm = c.get('name') or ''
        if not nm:
            continue
        if skip_scene and ('_Scene_' in nm or nm.startswith('Scene')):
            continue
        if name_filter and name_filter.lower() not in nm.lower():
            continue
        c['file'] = os.path.basename(f)
        clips.append(c)
    clips.sort(key=lambda c: c['name'])
    if limit:
        clips = clips[:limit]
    return clips


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pack', required=True, help='SF(.bin) 目录')
    ap.add_argument('--anims', default=None, help='*.anim.bin 目录，不给则纯静态')
    ap.add_argument('--out', default=None, help='输出 glb 路径')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--filter', default=None, help='片段名关键字过滤')
    ap.add_argument('--skip-scene', action='store_true', help='跳过 Scene_ 开头的过场片段')
    ap.add_argument('--all-parts', action='store_true', help='不筛人物，全部部件都导')
    ap.add_argument('--include-static', action='store_true', help='连同无 SMR 的静态网格一起导')
    ap.add_argument('--list-anims', action='store_true', help='只列片段名，不导出')
    ap.add_argument('--engine', default='v5', choices=('v4', 'v5'))
    args = ap.parse_args()

    t0 = time.time()
    scene, sfs = load_scene(args.pack)
    print('场景: transforms=%d, sf=%d (%.1fs)' % (len(scene.tr_pos), len(sfs), time.time() - t0))

    skinned, static = collect_parts(sfs, scene=scene)
    print('部件: 蒙皮 %d, 静态 %d' % (len(skinned), len(static)))

    clips = []
    if args.anims:
        clips = load_clips(args.anims, args.filter, args.limit, args.skip_scene)
        print('动画片段 %d: %s' % (len(clips), [c['name'] for c in clips][:8]))
        if args.list_anims:
            for c in clips:
                print('  %-44s tracks=%d rate=%s' % (c['name'], len(c.get('tracks') or []), c.get('rate')))
            return

    if not args.out:
        raise SystemExit('需要 --out')

    if args.engine == 'v5':
        export_glb_v5(scene, skinned,
                      static if args.include_static else [],
                      args.out, anim_clips=clips,
                      only_human=not args.all_parts)
    else:
        export_glb_v4(scene, skinned,
                      static if args.include_static else [],
                      args.out, character_only=not args.all_parts,
                      anim_clips=clips)
    print('完成 %.1fs → %s' % (time.time() - t0, args.out))


if __name__ == '__main__':
    main()
