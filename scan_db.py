# -*- coding: utf-8 -*-
"""scan_db.py —— 皮肤包体检：一次列出某英雄（或全部）每个皮肤包里有多少网格/动画/贴图

用法：
  python scan_db.py --hero 191            # 大乔全系列
  python scan_db.py --skin 19105 19106    # 指定皮肤
  python scan_db.py --all                 # 全部（慢）

判据：
  可用 = Mesh > 0 且 SMR > 0        （能导出模型）
  完整 = 可用 且 AnimClip > 0        （还带原生/压缩动画）

包 ID 规则：32000 + 皮肤 ID（由 heroskinlist.json 的 pfidlb_3934 得出）
"""
import os, sys, json, argparse, subprocess, collections

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import t_sf

NAME = {43: 'Mesh', 137: 'SMR', 33: 'MeshFilter', 83: 'AnimClip',
        28: 'Tex', 21: 'Mat', 1: 'GO', 4: 'Transform'}
DB = os.path.join(ROOT, 'db库')
OUT = os.path.join(ROOT, '提取输出')


def find_rebuild(skin):
    """已解包就复用，否则解包（输出到 提取输出/_scan/<pkg>）"""
    pkg = '32000%s' % skin
    # 优先用之前解好的目录（_s / _auto / 提取输出/<pkg>），最后才用本次新解的 _scan
    cands = [os.path.join(OUT, '_s', pkg, 'rebuild'),
             os.path.join(OUT, '_scan', pkg, 'rebuild'),
             os.path.join(OUT, '_auto', pkg, 'packs', pkg, 'rebuild'),
             os.path.join(OUT, pkg, 'packs', pkg, 'rebuild'),
             os.path.join(OUT, '_' + pkg, 'packs', pkg, 'rebuild')]
    for base in cands:
        if os.path.isdir(base) and any(f.startswith('SF_') for f in os.listdir(base)):
            return base
    src = os.path.join(DB, pkg)
    if not os.path.isdir(src):
        return None
    dst = os.path.join(OUT, '_scan', pkg)
    runme = os.path.join(ROOT, '解包工具', 'runme.py')
    r = subprocess.run([sys.executable, runme, src, dst], cwd=os.path.dirname(runme),
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    if r.returncode != 0:
        return None
    for root, dirs, files in os.walk(dst):
        if any(f.startswith('SF_') for f in files):
            return root
    return None


def scan(skin):
    rb = find_rebuild(skin)
    if rb is None:
        return {'skin': skin, 'state': '缺包'}
    fs = [f for f in os.listdir(rb) if f.startswith('SF_')]
    c = collections.Counter()
    for f in fs:
        try:
            s = t_sf.load(os.path.join(rb, f))
        except Exception:
            continue
        for o in s.objects.values():
            c[o.class_id] += 1
    mesh = c.get(43, 0)
    smr = c.get(137, 0)
    ani = c.get(83, 0)
    tex = c.get(28, 0)
    state = '缺模型' if mesh == 0 or smr == 0 else ('完整' if ani else '有模型/无动画')
    return {'skin': skin, 'sf': len(fs), 'mesh': mesh, 'smr': smr,
            'anim': ani, 'tex': tex, 'state': state}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--hero', default=None, help='皮肤 ID 前缀，如 191')
    ap.add_argument('--skin', nargs='*', default=None)
    ap.add_argument('--all', action='store_true')
    a = ap.parse_args()

    if a.skin:
        skins = a.skin
    elif a.hero:
        skins = sorted(d[len('32000'):] for d in os.listdir(DB)
                       if d.startswith('32000' + a.hero) and d[len('32000'):].isdigit())
    elif a.all:
        skins = sorted(d[len('32000'):] for d in os.listdir(DB)
                       if d.startswith('32000') and d[len('32000'):].isdigit())
    else:
        raise SystemExit('给 --hero / --skin / --all 之一')

    print('%-8s %-6s %-6s %-5s %-7s %-5s %s' %
          ('皮肤', 'SF', 'Mesh', 'SMR', 'AnimClip', '贴图', '状态'))
    rows = []
    for s in skins:
        r = scan(s)
        rows.append(r)
        if 'state' not in r:
            print('%-8s %s' % (s, r.get('state')))
            continue
        print('%-8s %-6d %-6d %-5d %-7d %-5d %s' %
              (s, r['sf'], r['mesh'], r['smr'], r['anim'], r['tex'], r['state']))

    ok = [r for r in rows if r.get('state') in ('完整', '有模型/无动画')]
    print('\n可导出: %d 个 → %s' % (len(ok), [r['skin'] for r in ok]))


if __name__ == '__main__':
    main()
