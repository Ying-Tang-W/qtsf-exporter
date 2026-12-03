# -*- coding: utf-8 -*-
"""sf_only.py —— 只解出 SerializedFile（SF_*.bin），不做 OBJ/TEX/GLB

用于大包快速扫描（例如 555MB 的公共动画包 3200000000）：
  python sf_only.py <含 *.db 的目录> <输出rebuild目录>

产出目录里只有 SF_xxx_<size>.bin，后续可直接给 extract_anims.py / build_glb.py。
"""
import os, sys, collections

TOOL = r'D:\Users\Revision-Extra\Desktop\王者模型提取工程\解包工具'
if TOOL not in sys.path:
    sys.path.insert(0, TOOL)

import runme                      # 顺带把 qtsf_index 所在目录加入 sys.path
from runme import find_chain_start, walk, decode, is_sf_blob, sf_file_size
from qtsf_index import parse_index


def main(pkg_dir, out_dir):
    idx = dat = None
    name = os.path.basename(os.path.abspath(pkg_dir))
    for f in os.listdir(pkg_dir):
        if f.endswith('.db') and not f.endswith('_0.db'):
            idx = os.path.join(pkg_dir, f)
            name = f[:-3]
            c = os.path.join(pkg_dir, name + '_0.db')
            if os.path.exists(c):
                dat = c
    if not dat:
        for f in os.listdir(pkg_dir):
            if f.endswith('_0.db'):
                dat = os.path.join(pkg_dir, f)
                name = f[:-8]
    if not idx or not dat:
        raise SystemExit('找不到 <名>.db + <名>_0.db')

    os.makedirs(out_dir, exist_ok=True)
    files, _ = parse_index(idx)
    sizes = [f['size'] for f in files]
    print('索引 %d 条 / %.1f MB' % (len(sizes), sum(sizes) / 1048576))

    d = open(dat, 'rb').read()
    start, nrec = find_chain_start(d)
    recs = walk(d, start)
    print('记录链 %d 条' % len(recs))
    dec = [decode(d, r) for r in recs]
    print('解码成功 %d' % sum(1 for x in dec if x is not None))

    n = 0
    i = 0
    while i < len(recs):
        x = dec[i]
        if is_sf_blob(x):
            fsz = sf_file_size(x)
            if 0 < fsz < 300_000_000:
                j, tot = i, 0
                while j < len(recs) and tot < fsz and dec[j] is not None:
                    tot += len(dec[j]); j += 1
                    if tot >= fsz:
                        break
                if tot == fsz:
                    blob = b''.join(dec[i:j])
                    open(os.path.join(out_dir, 'SF_%04d_%d.bin' % (n, len(blob))), 'wb').write(blob)
                    n += 1
                    i = j
                    continue
        i += 1
    print('SF 写出 %d 个 → %s' % (n, out_dir))


if __name__ == '__main__':
    try:
        main(sys.argv[1], sys.argv[2])
    except Exception as e:
        import traceback
        traceback.print_exc()
