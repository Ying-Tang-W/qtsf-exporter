# -*- coding: utf-8 -*-
"""export_hero.py —— 一条命令：给一个 db 包，出「模型 + 骨架 + 全部可解动画」

用法：
  # 从 db 原始包开始（自动解包）
  python export_hero.py --db "../../db库/3200019907" --out "../提取输出/hero/19907.glb"

  # 已经解过包
  python export_hero.py --pack "../提取输出/3200019907/packs/3200019907/rebuild" --out "...glb"

它做四件事：
  1. 解包（--db 时才做）
  2. 抽 AnimationClip（extract_anims）
  3. 导出模型 + 标准格式动画（bools[0]=0，crc32 路径 hash 直接命中骨骼）
  4. 压缩格式动画（bools[0]=1，路径字符串表 + 链式索引）用 bind_map 解后注入

两种格式的处理路径不同，但对使用者透明。
"""
import os, sys, json, argparse, subprocess, glob, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def _py():
    return sys.executable


def unpack(db_dir, out_dir):
    """调用 解包工具/runme.py"""
    runme = os.path.join(ROOT, '解包工具', 'runme.py')
    if not os.path.exists(runme):
        raise SystemExit('找不到解包脚本: %s' % runme)
    print('[1/4] 解包 %s' % os.path.basename(db_dir.rstrip('/\\')))
    r = subprocess.run([_py(), runme, db_dir, out_dir],
                       cwd=os.path.join(ROOT, '解包工具'),
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    if r.returncode != 0:
        print((r.stdout or '')[-800:])
        print((r.stderr or '')[-800:])
        raise SystemExit('解包失败')
    return os.path.join(out_dir, 'rebuild')


def extract_anims(rb, anim_dir):
    print('[2/4] 抽动画')
    r = subprocess.run([_py(), os.path.join(HERE, 'extract_anims.py'), rb, anim_dir],
                       cwd=HERE, capture_output=True, text=True, encoding='utf-8', errors='replace')
    out = (r.stdout or '').strip().splitlines()
    for ln in out[-2:]:
        print('      ' + ln.strip())
    return anim_dir


def anim_flags(path):
    """返回 (名字, 是否压缩变体)"""
    raw = open(path, 'rb').read()
    try:
        L = int.from_bytes(raw[:4], 'little')
        nm = raw[4:4 + L].decode('utf-8', 'replace')
        o0 = 4 + L
        return nm, raw[o0] == 1
    except Exception:
        return None, False


def export_model_native(rb, anim_dir, out):
    """模型 + 标准格式动画（走 make_hero 的 crc32 通道）"""
    print('[3/4] 导出模型 + 标准格式动画')
    cmd = [_py(), os.path.join(HERE, 'make_hero.py'),
           '--pack', rb, '--anims', anim_dir, '--out', out]
    if getattr(export_model_native, '_rig', None):
        cmd += ['--rig', export_model_native._rig]
    r = subprocess.run(cmd,
                       cwd=HERE, capture_output=True, text=True, encoding='utf-8', errors='replace')
    txt = (r.stdout or '') + (r.stderr or '')
    for ln in [x for x in txt.splitlines() if '动画' in x or 'GLB v5' in x or '节点' in x][-4:]:
        print('      ' + ln.strip())
    if r.returncode != 0:
        print(txt[-1200:])
        raise SystemExit('模型导出失败')
    return out


def inject_compressed(glb, anim_dir, skip_names):
    """压缩格式动画：bind_map 解 + 注入"""
    import numpy as np
    import bind_map as bm
    from export_bind import inject
    from retarget_anim import read_glb

    js, _ = read_glb(glb)
    rest, rest_pos = {}, {}
    for n in js['nodes']:
        nm = n.get('name')
        if nm and nm not in rest:
            rest[nm] = np.array(n.get('rotation', [0, 0, 0, 1]), float)
            rest_pos[nm] = np.array(n.get('translation', [0, 0, 0]), float)
    have = {a.get('name') for a in (js.get('animations') or [])}

    files = sorted(glob.glob(os.path.join(anim_dir, '*.anim.bin')))
    comp = []
    for f in files:
        nm, isc = anim_flags(f)
        if not nm or not isc:
            continue
        comp.append((nm, f))
    print('[4/4] 压缩格式动画 %d 段' % len(comp))
    done, failed = [], []
    for nm, f in comp:
        if nm in skip_names:
            continue
        name = nm if nm not in have else '%s@%s' % (nm, os.path.basename(f)[:8])
        if name in have:
            continue
        try:
            info, nch, _skip = inject(glb, f, glb, name=name, verbose=False)
            if nch >= 8:
                done.append((name, nch))
                have.add(name)
            else:
                failed.append((nm, 'channels=%d' % nch))
        except Exception as e:
            failed.append((nm, str(e)[:40]))
    for n, c in done:
        print('      + %-34s %d 通道' % (n[:34], c))
    if failed:
        print('      ! 跳过 %d 段（通道过少或解析失败）' % len(failed))
    return done, failed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', default=None, help='db 原始包目录（会自动解包）')
    ap.add_argument('--pack', default=None, help='已解包的 rebuild 目录')
    ap.add_argument('--out', required=True)
    ap.add_argument('--work', default=None, help='中间产物目录')
    ap.add_argument('--rig', default=None, help='指定骨架根名（包内有多套骨架时用）')
    a = ap.parse_args()
    if not a.db and not a.pack:
        raise SystemExit('必须给 --db 或 --pack')

    t0 = time.time()
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)

    if a.pack:
        rb = a.pack
        # work 必须按包区分，否则不同英雄的 anims 会互相污染
        tag = os.path.basename(os.path.dirname(os.path.abspath(rb.rstrip('/\\'))))
        work = a.work or os.path.join(ROOT, '提取输出', '_auto', tag)
        os.makedirs(work, exist_ok=True)
    else:
        tag = os.path.basename(os.path.abspath(a.db).rstrip('/\\'))
        work = a.work or os.path.join(ROOT, '提取输出', '_auto', tag)
        os.makedirs(work, exist_ok=True)
        rb = unpack(a.db, os.path.join(work, 'packs', tag))

    anim_dir = os.path.join(work, 'anims')
    if not os.path.isdir(rb):
        raise SystemExit('rebuild 目录不存在: %s' % rb)
    extract_anims(rb, anim_dir)
    export_model_native._rig = a.rig
    export_model_native(rb, anim_dir, a.out)

    # 场景/相机/特效类片段不当作人物动画
    skip = set()
    for f in glob.glob(os.path.join(anim_dir, '*.anim.bin')):
        nm, _ = anim_flags(f)
        if not nm:
            continue
        if any(k in nm for k in ('_Scene', 'Scene_', '_Cam', 'EF_', 'Radial_', 'Vignette', 'Exposure')):
            skip.add(nm)
    done, failed = inject_compressed(a.out, anim_dir, skip)

    # 结构自检 + 自动修（混绑网格、孤儿骨统计），规则全部数据驱动，不认英雄名
    print('[5/5] 结构自检')
    r = subprocess.run([_py(), os.path.join(HERE, 'check_glb.py'),
                        '--glb', a.out, '--fix'], cwd=HERE,
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    for ln in (r.stdout or '').splitlines():
        if any(k in ln for k in ('[混绑]', '[断根]', '[孤儿骨]', '已修', '无需修复')):
            print('      ' + ln.strip())

    from retarget_anim import read_glb, write_glb, acc_array
    js, bn = read_glb(a.out)

    # 默认第一个动画会被播放器直接播放。若把「动作/出场」排第一，一打开就是
    # 动作中间姿势（看起来像坏了）。统一把待机类提到最前。
    def _rank(nm):
        s = (nm or '').lower()
        if 'idleshow' in s or 'idle' in s:
            return 0
        if 'come' in s or 'born' in s:
            return 2
        return 1
    if js.get('animations'):
        js['animations'].sort(key=lambda x: (_rank(x.get('name')), x.get('name') or ''))
        js['buffers'][0]['byteLength'] = len(bn)
        write_glb(a.out, js, bn)
    clips = []
    for an in js.get('animations', []):
        k = {}
        dur = 0.0
        for ch in an['channels']:
            p = ch['target']['path']
            k[p] = k.get(p, 0) + 1
            t = acc_array(js, bn, an['samplers'][ch['sampler']]['input'])[:, 0]
            dur = max(dur, float(t[-1]))
        clips.append({'name': an['name'], 'seconds': round(dur, 2),
                      'channels': k, 'total': sum(k.values())})
    man = {'pack': os.path.abspath(rb), 'glb': os.path.abspath(a.out),
           'nodes': len(js['nodes']), 'meshes': len(js['meshes']),
           'animations': clips, 'compressed_failed': failed[:20],
           'elapsed_s': round(time.time() - t0, 1)}
    mp = os.path.splitext(a.out)[0] + '_manifest.json'
    json.dump(man, open(mp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    print('\n完成：%d 节点 / %d 网格 / %d 段动画  用时 %.1fs' %
          (len(js['nodes']), len(js['meshes']), len(clips), time.time() - t0))
    for c in sorted(clips, key=lambda x: -x['seconds']):
        print('  %-36s %5.2fs  %d 通道' % (c['name'][:36], c['seconds'], c['total']))
    print('manifest → %s' % mp)


if __name__ == '__main__':
    main()
