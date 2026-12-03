"""在 db库 的原始 .db 里按字节搜索资源名，定位资源实际所在包。

.db 未压缩，可直接搜；用于回答「某个模型/贴图到底在哪个包里」。
用法：python find_asset.py --db ../db库 --name 19106_DaQiao
"""
import argparse
import os
import sys
import time

CHUNK = 32 << 20      # 32MB 一块，块间保留重叠避免切断关键字
OVERLAP = 64


def scan_file(path, pats):
    hits = {}
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            prev = b''
            while True:
                buf = f.read(CHUNK)
                if not buf:
                    break
                data = prev + buf
                for p in pats:
                    if p in data:
                        hits[p] = hits.get(p, 0) + data.count(p)
                prev = data[-OVERLAP:]
        return hits, size
    except Exception:
        return {}, 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--name', required=True, help='要搜索的资源名，可逗号分隔多个')
    ap.add_argument('--out', default=None)
    a = ap.parse_args()
    pats = [x.strip().encode() for x in a.name.split(',') if x.strip()]

    files = []
    for d in sorted(os.listdir(a.db)):
        p = os.path.join(a.db, d)
        if not os.path.isdir(p):
            continue
        for f in os.listdir(p):
            if f.endswith('_0.db'):
                files.append((d, os.path.join(p, f)))

    print('待扫 %d 个文件' % len(files))
    t0 = time.time()
    total = 0
    results = []
    for i, (pkg, fp) in enumerate(files):
        hits, sz = scan_file(fp, pats)
        total += sz
        if hits:
            results.append((pkg, hits))
            print('  HIT %-18s %s' % (pkg, {k.decode(): v for k, v in hits.items()}))
        if i % 50 == 0:
            print('  ...%d/%d  %.1fGB  %.0fs' % (i, len(files), total / 2**30, time.time() - t0))
            sys.stdout.flush()

    print('\n扫描完成 %.1fGB 用时 %.0fs，命中 %d 个包' % (total / 2**30, time.time() - t0, len(results)))
    for pkg, hits in results:
        print('  %-18s %s' % (pkg, {k.decode(): v for k, v in hits.items()}))
    if a.out:
        with open(a.out, 'w', encoding='utf-8') as f:
            for pkg, hits in results:
                f.write('%s,%s\n' % (pkg, ';'.join('%s:%d' % (k.decode(), v) for k, v in hits.items())))
        print('→ %s' % a.out)


if __name__ == '__main__':
    main()
