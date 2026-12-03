# -*- coding: utf-8 -*-
"""列出 rebuild 目录里所有 Mesh 的名字与顶点数（可按名字过滤）

用法：python list_bank.py --rb <rebuild目录> --filter 19106
      python list_bank.py --rb <rebuild目录> --filter DaQiao --vmin 1000
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
UNPACK = os.path.join(os.path.dirname(HERE), '解包工具')
for p in (HERE, UNPACK):
    if p not in sys.path:
        sys.path.insert(0, p)

import t_sf  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rb', required=True)
    ap.add_argument('--filter', default=None)
    ap.add_argument('--vmin', type=int, default=0)
    ap.add_argument('--all', action='store_true', help='不过滤，全列')
    a = ap.parse_args()

    files = sorted(f for f in os.listdir(a.rb) if f.startswith('SF_'))
    print('SF 文件 %d 个' % len(files))
    sys.stdout.flush()

    rows = []
    for i, f in enumerate(files, 1):
        p = os.path.join(a.rb, f)
        try:
            sf = t_sf.load(p)
        except Exception:
            continue
        for pid, o in sf.objects.items():
            if o.class_id != 43:
                continue
            try:
                m = o.read()
                nm = getattr(m, 'm_Name', '') or ''
                vc = int(getattr(m, 'm_VertexCount', 0) or 0)
            except Exception:
                continue
            if a.filter and a.filter.lower() not in nm.lower():
                continue
            if vc < a.vmin:
                continue
            rows.append((vc, nm, f, pid))
        if i % 2000 == 0:
            print('  ...%d/%d  已收 %d' % (i, len(files), len(rows)))
            sys.stdout.flush()

    rows.sort(reverse=True)
    print('\n命中 %d 个网格' % len(rows))
    tot = 0
    for vc, nm, f, pid in rows:
        tot += vc
        print('  v=%-7d %-46s %s pid=%d' % (vc, nm[:46], f, pid))
    print('合计顶点 %d' % tot)


if __name__ == '__main__':
    main()
