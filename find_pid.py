"""按对象 PID 在 db库 全部 .db 中定位所属包（PID 是唯一标识，命中即可确定包）。

用法：python find_pid.py --db ../db库 --pids 9362258214483143729,... [--out hit.csv]
"""
import argparse
import os
import sys
import time

CHUNK = 32 << 20
OVERLAP = 32


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--pids', required=True)
    ap.add_argument('--out', default=None)
    a = ap.parse_args()

    pids = []
    for x in a.pids.split(','):
        x = x.strip()
        if x:
            pids.append(int(x) & 0xFFFFFFFFFFFFFFFF)
    pats = [(p, p.to_bytes(8, 'little')) for p in pids]
    print('待查 PID %d 个' % len(pats))

    files = []
    for d in sorted(os.listdir(a.db)):
        p = os.path.join(a.db, d)
        if os.path.isdir(p):
            for f in os.listdir(p):
                if f.endswith('_0.db'):
                    files.append((d, os.path.join(p, f)))

    t0 = time.time()
    total = 0
    hits = {}
    for i, (pkg, fp) in enumerate(files):
        try:
            with open(fp, 'rb') as f:
                prev = b''
                while True:
                    buf = f.read(CHUNK)
                    if not buf:
                        break
                    data = prev + buf
                    for pid, b in pats:
                        if b in data:
                            hits.setdefault(pkg, set()).add(pid)
                    prev = data[-OVERLAP:]
            total += os.path.getsize(fp)
        except Exception:
            pass
        if i % 200 == 0:
            print('  %d/%d %.1fGB %.0fs' % (i, len(files), total / 2**30, time.time() - t0))
            sys.stdout.flush()

    print('\n扫完 %.1fGB %.0fs' % (total / 2**30, time.time() - t0))
    for pkg, ps in sorted(hits.items(), key=lambda kv: -len(kv[1])):
        print('  %-18s 命中 %d/%d' % (pkg, len(ps), len(pats)))
    if a.out:
        with open(a.out, 'w', encoding='utf-8') as f:
            for pkg, ps in hits.items():
                f.write('%s,%d,%s\n' % (pkg, len(ps), ';'.join(str(p) for p in sorted(ps))))
        print('→ %s' % a.out)


if __name__ == '__main__':
    main()
