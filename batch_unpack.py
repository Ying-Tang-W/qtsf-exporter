# -*- coding: utf-8 -*-
"""batch_unpack.py —— 批量解开 db库 里所有 QTSF 包，只产出 SerializedFile(.bin)

与 runme.py 的区别：
  * 不做 OBJ/TEX/GLB 导出（那一步最容易崩、也最慢），只做「容器 -> SF」
  * 支持断点续跑（每个包留 .done）
  * 支持 --grep 关键字：解完就在 SF 里搜一遍，命中记进汇总（用来定位某个英雄/皮肤的包）
  * 汇总写到 <out>/_batch_index.json

用法:
  python batch_unpack.py --src ../db库 --out ../提取输出/_all --jobs 1
  python batch_unpack.py --src ../db库 --out ../提取输出/_all --max-mb 8 --grep Li_High
  python batch_unpack.py --src ../db库 --out ../提取输出/_all --only 3200019900,19900000001
"""
import os, sys, json, time, argparse, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import runme as R
from qtsf_index import parse_index


def dump_sizes(dat, recs, dec):
    """把解码后的记录按 SerializedFile 边界切出来，返回 [bytes]"""
    sfs = []
    i = 0
    n = len(recs)
    while i < n:
        d = dec[i]
        if R.is_sf_blob(d):
            fsz = R.sf_file_size(d)
            if 0 < fsz < 300_000_000:
                j, tot = i, 0
                while j < n and tot < fsz and dec[j] is not None:
                    tot += len(dec[j])
                    j += 1
                    if tot >= fsz:
                        break
                if tot == fsz:
                    sfs.append(b''.join(dec[i:j]))
                    i = j
                    continue
        i += 1
    return sfs


def unpack_one(pkg_dir, out_dir, grep=None):
    idx = datp = None
    name = os.path.basename(pkg_dir.rstrip('\\/'))
    for f in os.listdir(pkg_dir):
        if f.endswith('.db') and not f.endswith('_0.db'):
            idx = os.path.join(pkg_dir, f)
            name = f[:-3]
            c = os.path.join(pkg_dir, name + '_0.db')
            if os.path.exists(c):
                datp = c
    if not datp:
        for f in os.listdir(pkg_dir):
            if f.endswith('_0.db'):
                datp = os.path.join(pkg_dir, f)
    if not idx or not datp:
        return {'pkg': name, 'err': 'no db pair'}

    t0 = time.time()
    dat = open(datp, 'rb').read()
    try:
        start, nrec = R.find_chain_start(dat)
    except RuntimeError:
        start, nrec = R.find_chain_start(dat, 2)
    recs = R.walk(dat, start)
    dec = [R.decode(dat, r) for r in recs]
    sfs = dump_sizes(dat, recs, dec)

    rb = os.path.join(out_dir, name, 'rebuild')
    os.makedirs(rb, exist_ok=True)
    hits = []
    for k, blob in enumerate(sfs):
        p = os.path.join(rb, 'SF_%03d_%d.bin' % (k, len(blob)))
        if not os.path.exists(p):
            open(p, 'wb').write(blob)
        if grep:
            for kw in grep:
                if kw.encode() in blob:
                    hits.append({'kw': kw, 'sf': os.path.basename(p)})
    return {'pkg': name, 'sf': len(sfs), 'bytes': sum(len(x) for x in sfs),
            'recs': len(recs), 'hits': hits, 'sec': round(time.time() - t0, 1)}


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--src', required=True)
    a.add_argument('--out', required=True)
    a.add_argument('--only', default='')
    a.add_argument('--min-mb', type=float, default=0)
    a.add_argument('--max-mb', type=float, default=1e9)
    a.add_argument('--grep', default='')
    a.add_argument('--limit', type=int, default=0)
    g = a.parse_args()

    os.makedirs(g.out, exist_ok=True)
    only = set(x.strip() for x in g.only.split(',') if x.strip())
    greps = [x for x in g.grep.split(',') if x]

    pkgs = []
    for f in sorted(os.listdir(g.src)):
        p = os.path.join(g.src, f)
        if not os.path.isdir(p):
            continue
        if only and f not in only:
            continue
        sz = sum(os.path.getsize(os.path.join(p, x)) for x in os.listdir(p)
                 if x.endswith('.db')) / 1048576.0
        if sz < g.min_mb or sz > g.max_mb:
            continue
        pkgs.append((f, p, sz))
    if g.limit:
        pkgs = pkgs[:g.limit]
    print('待解 %d 个包' % len(pkgs), flush=True)

    idxp = os.path.join(g.out, '_batch_index.json')
    index = {}
    if os.path.exists(idxp):
        try:
            index = json.load(open(idxp, encoding='utf-8'))
        except Exception:
            index = {}

    t_all = time.time()
    for i, (nm, p, sz) in enumerate(pkgs):
        done = os.path.join(g.out, nm, '.done')
        if os.path.exists(done):
            continue
        try:
            r = unpack_one(p, g.out, greps)
        except Exception as e:
            r = {'pkg': nm, 'err': str(e)[:120]}
            traceback.print_exc()
        index[nm] = r
        if 'err' not in r:
            open(done, 'w').write(str(int(time.time())))
        print('[%d/%d] %-22s %6.1fMB  SF=%-5s %s%s'
              % (i + 1, len(pkgs), nm, sz, r.get('sf', '-'),
                 ('%.0fs' % r['sec']) if 'sec' in r else r.get('err', ''),
                 ('  HIT:' + ','.join(sorted({h['kw'] for h in r['hits']}))) if r.get('hits') else ''),
              flush=True)
        if (i + 1) % 10 == 0 or i + 1 == len(pkgs):
            json.dump(index, open(idxp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    json.dump(index, open(idxp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    hitp = [k for k, v in index.items() if v.get('hits')]
    print('完成 %d 个包，耗时 %.0fs；命中关键字 %d 个包: %s'
          % (len(index), time.time() - t_all, len(hitp), hitp[:20]))


if __name__ == '__main__':
    main()
