# -*- coding: utf-8 -*-
"""scansf.py —— 列出某 rebuild 目录下每个 SerializedFile 的名字与对象构成

用法: python scansf.py <rebuild目录> [关键词]
输出: 每行  SF文件名  内部名  T(Transform)  M(网格)  A(动画)  S(蒙皮)
挑选「人物包」靠 T 数量 + Bip001 是否存在 + 网格数。
"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import t_sf


def main():
    rd = sys.argv[1]
    kw = sys.argv[2].lower() if len(sys.argv) > 2 else ''
    rows = []
    for fn in sorted(os.listdir(rd)):
        if not fn.endswith('.bin') or not fn.startswith('SF_'):
            continue
        p = os.path.join(rd, fn)
        try:
            sf = t_sf.load(p)
        except Exception:
            continue
        c = {}
        for pid, o in sf.objects.items():
            c[o.class_id] = c.get(o.class_id, 0) + 1
        nm = os.path.basename(sf.name)
        if kw and kw not in nm.lower():
            continue
        rows.append((fn, nm, c.get(4, 0), c.get(43, 0), c.get(74, 0), c.get(137, 0)))
    rows.sort(key=lambda r: -(r[2] + r[3] * 5))
    for r in rows:
        print('%-22s %-42s T=%-5d M=%-4d A=%-4d S=%-3d' % r)


if __name__ == '__main__':
    main()
