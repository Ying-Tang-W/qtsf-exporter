# -*- coding: utf-8 -*-
"""scan_vcount.py —— 全库网格顶点数清单 + 名字命中扫描（可中断续跑）

背景：本地包全在 db库，但「花嫁 19106」的网格到底在哪个包里没有定论。
本脚本把每个包里所有 Mesh 的 (包, 名字, 顶点数) 抽出来，重点输出两样：
  1. 顶点数落在 [--vmin, --vmax] 窗口内的网格（默认 40000..52000，覆盖 45589）
  2. 名字命中 --name 正则的对象

关键：包内是「记录链 + 分片」，必须按 SerializedFile 头 0x18 的 fileSize 把连续
记录拼回整文件，才能解析（单条记录只是碎片，直接 t_sf 会失败）。

只读不导出。结果边扫边落盘（CSV），中断后 --resume 跳过已扫包。

用法：
  python scan_vcount.py --db ../db库 --out scan_vcount.csv
  python scan_vcount.py --db ../db库 --pkgs 300100019100
  python scan_vcount.py --db ../db库 --resume
"""
import argparse
import csv
import os
import re
import struct
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
UNPACK = os.path.join(os.path.dirname(HERE), '解包工具')
for p in (HERE, UNPACK):
    if p not in sys.path:
        sys.path.insert(0, p)

import qts_container as QC          # noqa: E402
import runme                        # noqa: E402
import t_sf                         # noqa: E402

VER_RE = re.compile(rb'\d+\.\d+\.\d+[fabcp]\d+')
CLS_MESH, CLS_SMR, CLS_MF, CLS_ANIM = 43, 137, 33, 83


def sf_file_size(d):
    try:
        return struct.unpack_from('>q', d, 0x18)[0]
    except Exception:
        return 0


def ordered_records(buf):
    """按单条记录链取记录（顺序即文件写入顺序，拼装必须有序）"""
    start, n = QC.find_chain_start(buf)
    if start is None:
        start, n = QC.find_chain_start(buf, 2)
    if start is not None:
        recs = QC.walk(buf, start)
        if len(recs) >= max(2, n - 2):
            return recs
    return list(QC.iter_records(buf))


def scan_pkg(pkg_dir, name_pat, tmpdir, vmin, vmax):
    vols = QC.list_volumes(pkg_dir)
    rows = []
    cnt = {'rec': 0, 'dec': 0, 'sf': 0, 'mesh': 0, 'smr': 0, 'anim': 0}
    if not vols:
        return rows, cnt
    buf = QC.read_volumes(vols)
    try:
        recs = ordered_records(buf)
        dec = [runme.decode(buf, r) for r in recs]
    finally:
        del buf
    cnt['rec'] = len(recs)
    cnt['dec'] = sum(1 for d in dec if d is not None)

    # ---- 按 fileSize 把连续记录拼回 SerializedFile ----
    blobs = []
    i = 0
    while i < len(dec):
        d = dec[i]
        if d is not None and len(d) > 0x40 and VER_RE.match(d[0x30:0x40]):
            fsz = sf_file_size(d)
            if 0 < fsz < 400_000_000:
                j, tot = i, 0
                while j < len(dec) and dec[j] is not None:
                    tot += len(dec[j])
                    j += 1
                    if tot >= fsz:
                        break
                if tot == fsz:
                    blobs.append(b''.join(dec[i:j]))
                    i = j
                    continue
        i += 1
    del dec
    cnt['sf'] = len(blobs)

    for blob in blobs:
        fd, path = tempfile.mkstemp(suffix='.sf', dir=tmpdir)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(blob)
            sf = t_sf.load(path)
        except Exception:
            continue
        for pid, o in sf.objects.items():
            cid = o.class_id
            if cid == CLS_SMR:
                cnt['smr'] += 1
            elif cid == CLS_ANIM:
                cnt['anim'] += 1
            elif cid != CLS_MESH:
                continue
            if cid == CLS_MESH:
                cnt['mesh'] += 1
            try:
                m = o.read()
                nm = getattr(m, 'm_Name', '') or ''
                vc = int(getattr(m, 'm_VertexCount', 0) or 0)
            except Exception:
                continue
            if (vmin <= vc <= vmax) or (name_pat and name_pat.search(nm)):
                rows.append({'pkg': os.path.basename(pkg_dir), 'kind': 'mesh',
                             'name': nm, 'verts': vc, 'tris': '',
                             'path_id': pid, 'sf': len(blob)})
        try:
            os.unlink(path)
        except OSError:
            pass
    return rows, cnt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--out', default=os.path.join(HERE, 'scan_vcount.csv'))
    ap.add_argument('--vmin', type=int, default=40000)
    ap.add_argument('--vmax', type=int, default=52000)
    ap.add_argument('--name', default='19106')
    ap.add_argument('--pkgs', default=None)
    ap.add_argument('--resume', action='store_true')
    ap.add_argument('--min-mb', type=float, default=0.05)
    a = ap.parse_args()

    name_pat = re.compile(a.name) if a.name else None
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

    done = set()
    if a.resume and os.path.exists(a.out):
        with open(a.out, encoding='utf-8-sig') as f:
            for row in csv.DictReader(f):
                done.add(row['pkg'])
        pkgs = [x for x in pkgs if x[0] not in done]
        print('续跑：跳过 %d 包，剩 %d 包' % (len(done), len(pkgs)))

    total_mb = sum(s for _, _, s in pkgs) / 1048576
    print('待扫 %d 包 合计 %.0f MB → %s' % (len(pkgs), total_mb, a.out))
    sys.stdout.flush()

    new_file = not (a.resume and os.path.exists(a.out))
    fout = open(a.out, 'a', newline='', encoding='utf-8-sig')
    cols = ['pkg', 'kind', 'name', 'verts', 'tris', 'path_id', 'sf']
    w = csv.DictWriter(fout, fieldnames=cols, extrasaction='ignore')
    if new_file:
        w.writeheader()

    t0 = time.time()
    donemb = 0
    agg = {'rec': 0, 'dec': 0, 'sf': 0, 'mesh': 0, 'smr': 0, 'anim': 0}
    for i, (pkg, pdir, sz) in enumerate(pkgs, 1):
        try:
            with tempfile.TemporaryDirectory() as td:
                rows, cnt = scan_pkg(pdir, name_pat, td, a.vmin, a.vmax)
        except Exception:
            print('  !! %s 失败' % pkg)
            traceback.print_exc()
            rows, cnt = [], {}
        for k in agg:
            agg[k] += cnt.get(k, 0)
        for r in rows:
            w.writerow(r)
        fout.flush()
        donemb += sz / 1048576
        el = time.time() - t0
        eta = el / donemb * (total_mb - donemb) if donemb else 0
        print('[%4d/%4d] %-16s %6.1fMB mesh=%-5d smr=%-4d sf=%-4d hit=%-3d | %.0f/%.0fMB %.0fs ETA %.0fmin'
              % (i, len(pkgs), pkg, sz / 1048576, cnt.get('mesh', 0), cnt.get('smr', 0),
                 cnt.get('sf', 0), len(rows), donemb, total_mb, el, eta / 60))
        for r in rows[:6]:
            print('        ★ %s v=%-7s %s' % (r['kind'], r['verts'], r['name'][:64]))
        sys.stdout.flush()

    fout.close()
    print('\n完成 %d 包 %.0fMB %.0fs' % (len(pkgs), donemb, time.time() - t0))
    print('累计: %s' % agg)
    print('→ %s' % a.out)


if __name__ == '__main__':
    main()
