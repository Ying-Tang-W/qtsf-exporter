"""INGQ 路由表解析器：QTS 资源 ID → 包名。

数据来源：`db库/0/0.db` 里偏移 ~9.8MB 处，magic = "INGQ"（0x51474E49），version 2。
结构（对应 HOK-BetaStudio 的 QtsRoutingCatalog）：
    0x00 magic(u32) / version(u32)
    0x20 packageCount / resourceCount / collisionCount (u32 ×3)
    0x38 packages[]: name(len u32 + bytes, 8 字节对齐) + opaque8
    之后 low32Keys(u32 ×N, 升序) → packageIndices(u16 ×N, 65535 表示看冲突表)
         → collisionKeys(u64 ×M) → collisionPackages(u16 ×M)

用法：
    python ingq.py --db ../db库 --id 123456789
    python ingq.py --db ../db库 --dump        # 导出包名列表
"""
import argparse
import bisect
import os
import pickle
import struct
import sys

MAGIC = b'INGQ'
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_ingq_cache.pkl')


def find_catalog(db_root):
    """在 db 库里找带 INGQ 的索引文件，返回 (路径, 偏移)。

    已知 0/0.db 里带的是全局表（1809 包 / 161 万资源），优先用它。
    """
    preferred = [
        os.path.join(db_root, '0', '0.db'),
    ]
    others = []
    for pkg in sorted(os.listdir(db_root)):
        p = os.path.join(db_root, pkg)
        if not os.path.isdir(p):
            continue
        for f in os.listdir(p):
            if f.endswith('.db'):
                fp = os.path.join(p, f)
                if fp not in preferred:
                    others.append(fp)
    for fp in preferred + others:
        if not os.path.exists(fp) or os.path.getsize(fp) < 2048:
            continue
        with open(fp, 'rb') as fh:
            data = fh.read()
        off = data.find(MAGIC)
        if off >= 0:
            return fp, off
    return None, None


def parse(raw):
    if raw[:4] != MAGIC:
        raise ValueError('不是 INGQ')
    version = struct.unpack_from('<I', raw, 4)[0]
    pc, rc, cc = struct.unpack_from('<III', raw, 32)
    p = 56
    pkgs = []
    for _ in range(pc):
        n = struct.unpack_from('<I', raw, p)[0]
        p += 4
        pkgs.append(raw[p:p + n].decode('ascii', 'replace'))
        p += n
        while p % 8:
            p += 1
        p += 8                      # opaque8
    low32 = list(struct.unpack_from('<%dI' % rc, raw, p))
    p += 4 * rc
    pidx = list(struct.unpack_from('<%dH' % rc, raw, p))
    p += 2 * rc
    ckeys = list(struct.unpack_from('<%dQ' % cc, raw, p))
    p += 8 * cc
    cpkg = list(struct.unpack_from('<%dH' % cc, raw, p))
    return {'version': version, 'packages': pkgs, 'low32': low32,
            'pidx': pidx, 'ckeys': ckeys, 'cpkg': cpkg}


def load(db_root, verbose=False):
    if os.path.exists(CACHE):
        with open(CACHE, 'rb') as f:
            c = pickle.load(f)
        if c.get('root') == os.path.abspath(db_root):
            return c
    fp, off = find_catalog(db_root)
    if not fp:
        raise RuntimeError('没找到 INGQ 路由表')
    with open(fp, 'rb') as f:
        f.seek(off)
        raw = f.read()
    c = parse(raw)
    c['root'] = os.path.abspath(db_root)
    c['source'] = '%s@%d' % (os.path.basename(fp), off)
    with open(CACHE, 'wb') as f:
        pickle.dump(c, f)
    if verbose:
        print('解析 %s：包 %d，资源 %d，冲突 %d'
              % (c['source'], len(c['packages']), len(c['low32']), len(c['ckeys'])))
    return c


def resolve(c, rid):
    k = rid & 0xFFFFFFFF
    i = bisect.bisect_left(c['low32'], k)
    if i >= len(c['low32']) or c['low32'][i] != k:
        return None
    pkg = c['pidx'][i]
    if pkg == 65535:
        j = bisect.bisect_left(c['ckeys'], rid)
        if j >= len(c['ckeys']) or c['ckeys'][j] != rid:
            return None
        pkg = c['cpkg'][j]
    return c['packages'][pkg]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--id', type=int, default=None)
    ap.add_argument('--dump', action='store_true')
    a = ap.parse_args()
    c = load(a.db, verbose=True)
    if a.dump:
        out = os.path.join(os.path.dirname(CACHE), '_ingq_packages.txt')
        open(out, 'w', encoding='utf-8').write('\n'.join(c['packages']))
        print('包名 →', out)
    if a.id is not None:
        print('资源 %d → %s' % (a.id, resolve(c, a.id)))


if __name__ == '__main__':
    main()
