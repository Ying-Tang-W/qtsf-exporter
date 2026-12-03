# -*- coding: utf-8 -*-
"""scan_name.py —— 全库字节级名字反查（不解 typetree，只解码 + 搜索）

为什么不用顶点数反查：45589 是 27 块网格的总和，单块 Mesh 不会等于它。
所以改为直接搜名字（如 19106 / DaQiao），命中包再做完整解析。

用法：
  python scan_name.py --db ../db库 --pat "19106|DaQiao" --out hits.csv
  python scan_name.py --db ../db库 --pkgs 300100019100 --pat 19106
"""
import argparse
import csv
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
UNPACK = os.path.join(os.path.dirname(HERE), '解包工具')
for p in (HERE, UNPACK):
    if p not in sys.path:
        sys.path.insert(0, p)

import qts_container as QC   # noqa: E402
import runme                 # noqa: E402


def ordered_records(buf):
    start, n = QC.find_chain_start(buf)
    if start is None:
        start, n = QC.find_chain_start(buf, 2)
    if start is not None:
        return QC.walk(buf, start)
    return list(QC.iter_records(buf))


def clean(b):
    return re.sub(rb'[^\x20-\x7e]', b'.', b).decode('ascii', 'replace')


def scan_pkg(pdir, pat, ctx=28):
    vols = QC.list_volumes(pdir)
    if not vols:
        return [], {'rec': 0, 'dec': 0}
    buf = QC.read_volumes(vols)
    hits = []
    recs = ordered_records(buf)
    ndec = 0
    prev_tail = b''
    for idx, r in enumerate(recs):
        d = runme.decode(buf, r)
        if d is None:
            continue
        ndec += 1
        joined = prev_tail + d
        base = -len(prev_tail)
        for m in pat.finditer(joined):
            a = max(0, m.start() - ctx)
            b = min(len(joined), m.end() + ctx)
            hits.append({'pkg': os.path.basename(pdir), 'rec': idx,
                         'off': r['off'] + m.start() - base,
                         'text': clean(joined[a:b])})
        prev_tail = d[-ctx:]
    del buf
    return hits, {'rec': len(recs), 'dec': ndec}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--pat', default='19106')
    ap.add_argument('--out', default=os.path.join(HERE, 'scan_name.csv'))
    ap.add_argument('--pkgs', default=None)
    ap.add_argument('--min-mb', type=float, default=0.05)
    a = ap.parse_args()

    pat = re.compile(a.pat.encode())
    want = set(a.pkgs.split(',')) if a.pkgs else None

    pkgs = []
    for d in sorted(os.listdir(a.db)):
        p = os.path.join(a.db, d)
        if not os.path.isdir(p) or (want and d not in want):
            continue
        try:
            sz = sum(os.path.getsize(os.path.join(p, f))
                     for f in os.listdir(p) if f.endswith('.db'))
        except OSError:
            continue
        if sz < a.min_mb * 1048576:
            continue
        pkgs.append((d, p, sz))

    total = sum(s for _, _, s in pkgs) / 1048576
    print('待扫 %d 包 %.0fMB → %s' % (len(pkgs), total, a.out))
    sys.stdout.flush()

    fout = open(a.out, 'w', newline='', encoding='utf-8-sig')
    w = csv.DictWriter(fout, fieldnames=['pkg', 'rec', 'off', 'text'])
    w.writeheader()

    t0 = time.time()
    donemb = 0
    used = 0
    for i, (pkg, pdir, sz) in enumerate(pkgs, 1):
        try:
            hits, c = scan_pkg(pdir, pat)
        except Exception as e:
            print('  !! %s %s' % (pkg, e))
            hits, c = [], {}
        for h in hits:
            w.writerow(h)
        fout.flush()
        donemb += sz / 1048576
        used += c.get('dec', 0)
        el = time.time() - t0
        eta = el / donemb * (total - donemb) if donemb else 0
        print('[%4d/%4d] %-16s %6.1fMB rec=%-6d hit=%-4d | %.0f/%.0fMB %.0fs ETA %.0fmin'
              % (i, len(pkgs), pkg, sz / 1048576, c.get('rec', 0), len(hits),
                 donemb, total, el, eta / 60))
        for h in hits[:4]:
            print('      ★ %s' % h['text'][:100])
        sys.stdout.flush()

    fout.close()
    print('\n完成 %.0fMB %.0fs → %s' % (donemb, time.time() - t0, a.out))


if __name__ == '__main__':
    main()
