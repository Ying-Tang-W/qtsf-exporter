# -*- coding: utf-8 -*-
"""make_hero.py —— 一条命令出「模型 + 骨架 + 能解的原生动画 + 兜底重定向动画」

用法：
  python make_hero.py --pack <rebuild目录> --out <输出.glb>
                      [--anims <anims目录>] [--filter Hero] [--skip-scene]
                      [--donor <带动画的glb>] [--all-parts]

做的事情：
  1. 用 g_glb_v5 导出模型 + 骨架（真实权重、单 skin、按骨架归属筛人物）
  2. --anims 里能按「未压缩」解析的片段直接写进 GLB（原生动画）
  3. --donor 给了的话，把 donor 的动画按骨名重定向补进去（名字带 RT_ 前缀）
  4. 旁边写一份 <输出名>_manifest.json，明确列出「原生 / 重定向 / 解析失败」三类

这样任何英雄都能一次拿到「可用的动画」，同时透明地告诉你哪些是他本人的、
哪些是借来的、哪些解不出来。
"""
import os, sys, json, argparse, time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from g_glb import MergedScene
from g_glb_v4 import collect_parts
from g_glb_v5 import export_glb_v5
from g_anim_v4 import parse_clip
import t_sf


def load_scene(rb):
    """递归收 SF_*.bin —— unpack_one 会把输出再套一层 <pkg>/rebuild/<pkg>/，
    只扫顶层会得到 0 个 SF（批量里 4 个包就这么整包丢失过）。"""
    import glob as _glob
    sfs = []
    cand = sorted(_glob.glob(os.path.join(rb, '**', 'SF_*.bin'), recursive=True))
    if not cand:                       # 兼容 rb 直接就是 SF 目录
        cand = sorted(_glob.glob(os.path.join(rb, 'SF_*.bin')))
    for f in cand:
        try:
            sfs.append(t_sf.load(f))
        except Exception:
            pass
    if not sfs:
        raise SystemExit('没有可用 SF: %s' % rb)
    ssf = max(sfs, key=lambda s: sum(1 for o in s.objects.values() if o.class_id == 4))
    scene = MergedScene(ssf, sfs)
    # 撞车报告：PPtr 的 fileID 在王者包里不可靠（m_External.pathName 空串），本实现靠
    # 「合并成一张 pathID 大表」绕开找文件这一步，代价是同 pathID 会串号。宁可吵一点。
    scene.report_collisions()
    return scene, sfs


def scan_clips(anim_dir, name_filter=None, skip_scene=False):
    """返回 (可解析, 不可解析) 两组片段名"""
    ok, bad = [], []
    if not anim_dir:
        return ok, bad
    import glob
    for f in sorted(glob.glob(os.path.join(anim_dir, '*.anim.bin'))):
        raw = open(f, 'rb').read()
        try:
            L = int.from_bytes(raw[:4], 'little')
            nm = raw[4:4 + L].decode('utf-8', 'replace')
        except Exception:
            continue
        if skip_scene and ('_Scene_' in nm or nm.startswith('Scene')):
            continue
        if name_filter and name_filter.lower() not in nm.lower():
            continue
        try:
            c = parse_clip(raw)
            if not c['tracks']:
                bad.append((nm, '无轨道'))
                continue
            c['file'] = os.path.basename(f)
            ok.append(c)
        except Exception as e:
            bad.append((nm, str(e)[:40]))
    return ok, bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pack', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--anims', default=None)
    ap.add_argument('--filter', default=None)
    ap.add_argument('--skip-scene', action='store_true')
    ap.add_argument('--donor', default=None, help='提供兜底动画的 glb')
    ap.add_argument('--all-parts', action='store_true')
    ap.add_argument('--rig', default=None, help='指定骨架根名（如 19907_Li_Show1），跳过自动选择')
    ap.add_argument('--rest-rig', default=None, help='用该骨架的静止姿势覆盖（修复预览骨架 rest 错误）')
    ap.add_argument('--parts', default=None,
                    help='只看名字含该子串的部件（西施用 --parts 52308_XiShi_，'
                         '否则背景 BJ_* 会混进人物）')
    ap.add_argument('--static-prefix', default=None,
                    help='人物本体是静态网格时（西施 Face/Hair/Sleeve/Skirt），'
                         '用该子串把静态件也带进 GLB')
    ap.add_argument('--rig-filter', dest='rig_filter', action='store_true', default=True,
                    help='人物筛选按骨架归属（默认，纯数据判据）')
    ap.add_argument('--no-rig-filter', dest='rig_filter', action='store_false',
                    help='改用关键词版筛选（Bip001 前缀 + 部件名关键词），用于 A/B 对比')
    a = ap.parse_args()

    t0 = time.time()
    scene, sfs = load_scene(a.pack)
    # 纯资源包：包里一个 Transform 都没有（3200054003 金蝉 / 3200055000 空空这类）。
    # 没有 Transform 就没有摆位，各件顶点在各自局部空间，强行导出是一堆相隔几百单位的碎片。
    # 与其产出废件，不如明确拒绝。
    if not scene.tr_pos:
        print('本包无场景 Transform（纯资源包），没有摆位信息，无法装配 → 跳过')
        print('SKIP_NO_TRANSFORM')
        return
    skinned, static = collect_parts(sfs, scene=scene)
    # 包里有 SkinnedMeshRenderer 但一个都读不出来 → 这些包的 SMR 布局和 TPK 模板对不上
    # （3200015501 艾琳：class137 有 160 个，read 全部 byte_size 越界）。
    # 此时只剩静态件，骨架归属会误判成某根骨头，导出一个 0.03MB 的残件，
    # 比直接失败更难查——所以在这里拦住。
    n_smr = 0
    for _sf in sfs:
        for _p, _o in _sf.objects.items():
            if _o.class_id == 137:
                n_smr += 1
    if n_smr > 0 and not skinned:
        print('包内 %d 个 SkinnedMeshRenderer 全部读取失败（SMR 布局不匹配），无法装配 → 跳过' % n_smr)
        print('SKIP_SMR_UNREADABLE')
        return
    if a.parts:
        import re as _re
        pat = a.parts.lower()
        n0 = len(skinned)
        skinned = [p for p in skinned if pat in (p['name'] or '').lower()]
        print('部件名过滤 "%s": 蒙皮 %d -> %d' % (a.parts, n0, len(skinned)))
    printable = '场景 transforms=%d，部件 %d（蒙皮 %d）' % (len(scene.tr_pos), len(skinned) + len(static), len(skinned))
    print(printable)

    clips, bad = scan_clips(a.anims, a.filter, a.skip_scene)
    print('原生片段：可用 %d，不可用 %d' % (len(clips), len(bad)))

    gltf = export_glb_v5(scene, skinned, static, a.out, anim_clips=clips,
                         only_human=not a.all_parts, rig_root=a.rig,
                         rest_rig=a.rest_rig, static_prefix=a.static_prefix,
                         rig_filter=a.rig_filter)
    # 以实际写进 GLB 的动画为准（解析成功但一条通道都落不上的片段要如实标成失败）
    written = {x['name'] for x in (gltf.get('animations') or [])}

    retargeted = []
    if a.donor and os.path.exists(a.donor):
        from retarget_anim import read_glb, write_glb, Bin, acc_array
        sjs, sbin = read_glb(a.donor)
        djs, dbin = read_glb(a.out)
        name2node = {}
        for i, n in enumerate(djs['nodes']):
            nm = n.get('name')
            if nm and nm not in name2node:
                name2node[nm] = i
        sname = [n.get('name') for n in sjs['nodes']]
        B = Bin(djs, dbin)
        for an in sjs.get('animations', []):
            chans, sams = [], []
            for ch in an['channels']:
                if ch['target']['path'] != 'rotation':
                    continue
                nm = sname[ch['target']['node']]
                ni = name2node.get(nm)
                if ni is None:
                    continue
                sm = an['samplers'][ch['sampler']]
                t = acc_array(sjs, sbin, sm['input'])[:, 0]
                v = acc_array(sjs, sbin, sm['output'])
                ti = B.push(__import__('numpy').ascontiguousarray(t, dtype='float32'),
                            5126, 'SCALAR', len(t), True)
                vi = B.push(__import__('numpy').ascontiguousarray(v, dtype='float32'),
                            5126, 'VEC4', len(v))
                sams.append({'input': ti, 'output': vi})
                chans.append({'sampler': len(sams) - 1,
                              'target': {'node': ni, 'path': 'rotation'}})
            if chans:
                djs.setdefault('animations', []).append(
                    {'name': 'RT_' + (an.get('name') or 'clip'),
                     'samplers': sams, 'channels': chans})
                retargeted.append((an.get('name'), len(chans)))
        djs['buffers'][0]['byteLength'] = len(dbin)
        write_glb(a.out, djs, dbin)
        print('重定向补入 %d 段' % len(retargeted))

    man = {
        'pack': os.path.abspath(a.pack),
        'glb': os.path.abspath(a.out),
        'scene': printable,
        'native_animations': [{'name': c['name'], 'tracks': len(c['tracks'])}
                              for c in clips if c['name'] in written],
        'parsed_but_no_channel': [c['name'] for c in clips if c['name'] not in written],
        'retargeted_animations': [{'name': n, 'channels': k} for n, k in retargeted],
        'failed_clips': [{'name': n, 'reason': r} for n, r in bad],
        'elapsed_s': round(time.time() - t0, 1),
    }
    mp = os.path.splitext(a.out)[0] + '_manifest.json'
    json.dump(man, open(mp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('manifest → %s' % mp)
    print('完成 %.1fs' % (time.time() - t0))


if __name__ == '__main__':
    main()
