# -*- coding: utf-8 -*-
"""batch_scan.py —— 批量识别已解包的资源包「是什么东西」，结果写 CSV，不在终端刷屏

用途：你已把 db库 全解了，这个脚本扫所有 rebuild 目录，只统计每类对象的数量和
几个 Mesh 名字，据此判断这个包是「角色 / 特效 / 图标 / 塔 / 场景 / 配置」。

**不导出模型、不解析动画、不建骨架** —— 只读类计数，所以很快，
且输出只写文件，不占用对话上下文。

用法：
  python batch_scan.py                                  # 扫 ../提取输出 下所有 rebuild
  python batch_scan.py --root D:/xxx/解包输出            # 指定根目录
  python batch_scan.py --out scan_result.csv             # 指定输出
  python batch_scan.py --limit 50                        # 只扫前 50 个（试跑）

输出列：
  pkg, mb, sf, mesh, smr, meshfilter, anim, tex, mat, kind, hint
  kind  = 角色 / 特效 / 图标 / 塔 / 场景 / 空包 / 未知
  hint  = 前 3 个 Mesh 名，用来人工确认
"""
import os, sys, csv, argparse, collections, re

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import t_sf

CLS = {1: 'GO', 4: 'TR', 33: 'MeshFilter', 43: 'Mesh', 137: 'SMR',
       83: 'Anim', 28: 'Tex', 21: 'Mat'}

# 角色包的特征：有 SkinnedMeshRenderer，且 Mesh 名带这些后缀
CHAR_HINT = ('_High', '_Mid', 'Body', 'Face', 'Hair', 'Sleeve', 'Skirt', 'Head')
TOWER_HINT = ('Tower', 'Defence', 'Defense', 'Jianta', 'Paota')
ICON_HINT = ('Icon', 'UI_', 'Flag', 'Emblem')


def classify(mesh_names, smr, mesh):
    if mesh == 0:
        # 只有蒙皮渲染器、没有网格 = 跨文件引用，包不完整（见解码指南 2.2）
        return '仅骨架' if smr > 0 else '空包'
    low = ' '.join(mesh_names).lower()
    if any(k.lower() in low for k in TOWER_HINT):
        return '塔'
    if any(k.lower() in low for k in ICON_HINT):
        return '图标'
    if smr >= 5 and sum(1 for n in mesh_names if any(h in n for h in CHAR_HINT)) >= 3:
        return '角色'
    if mesh_names and all('CPmj' in n or n.startswith('ms_') for n in mesh_names):
        return '特效'
    if smr == 0:
        return '场景'
    return '未知'


def scan_one(rb):
    fs = [f for f in os.listdir(rb) if f.startswith('SF_')]
    c = collections.Counter()
    names = []
    for f in fs[:40]:        # 只读前 40 个 SF，够判断类型了（大包有几百个）
        try:
            s = t_sf.load(os.path.join(rb, f))
        except Exception:
            continue
        for o in s.objects.values():
            c[o.class_id] += 1
            if o.class_id == 43 and len(names) < 60:
                try:
                    names.append(o.read().m_Name)
                except Exception:
                    pass
    return {
        'sf': len(fs),
        'mesh': c.get(43, 0),
        'smr': c.get(137, 0),
        'meshfilter': c.get(33, 0),
        'anim': c.get(83, 0),
        'tex': c.get(28, 0),
        'mat': c.get(21, 0),
    }, names


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default=os.path.join(HERE, '..', '提取输出'))
    ap.add_argument('--out', default=os.path.join(HERE, 'scan_result.csv'))
    ap.add_argument('--limit', type=int, default=0)
    a = ap.parse_args()

    root = os.path.abspath(a.root)
    reb = []
    for dirpath, dirnames, filenames in os.walk(root):
        if any(f.startswith('SF_') for f in filenames):
            reb.append(dirpath)
            dirnames[:] = []        # 命中就剪枝，不再深入（避免重复扫子目录）
    reb.sort()
    if a.limit:
        reb = reb[:a.limit]
    print('发现 %d 个 rebuild 目录，开始扫描…' % len(reb))

    rows = []
    for i, rb in enumerate(reb, 1):
        pkg = os.path.basename(os.path.dirname(rb)) or os.path.basename(rb)
        mb = round(sum(os.path.getsize(os.path.join(rb, f))
                       for f in os.listdir(rb) if f.startswith('SF_')) / 1048576, 2)
        try:
            st, names = scan_one(rb)
        except Exception as e:
            rows.append({'pkg': pkg, 'mb': mb, 'kind': '读取失败', 'hint': str(e)[:60]})
            continue
        kind = classify(names, st['smr'], st['mesh'])
        rows.append({'pkg': pkg, 'mb': mb, **st, 'kind': kind,
                     'hint': ' | '.join(n[:26] for n in names[:3]),
                     'names': ';'.join(n[:60] for n in names[:40])})
        if i % 50 == 0:
            print('  … %d/%d' % (i, len(reb)))

    cols = ['pkg', 'mb', 'sf', 'mesh', 'smr', 'meshfilter', 'anim', 'tex', 'mat', 'kind', 'hint', 'names']
    with open(a.out, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow(r)

    c = collections.Counter(r['kind'] for r in rows)
    print('\n扫描完成 %d 个包 → %s' % (len(rows), a.out))
    print('分类统计:')
    for k, v in c.most_common():
        print('   %-8s %d' % (k, v))
    ch = [r for r in rows if r['kind'] == '角色']
    print('\n角色包 %d 个（前 20）:' % len(ch))
    for r in ch[:20]:
        print('   %-16s %6.1fMB mesh%-4d smr%-4d' % (r['pkg'], r['mb'], r['mesh'], r['smr']))


if __name__ == '__main__':
    main()
