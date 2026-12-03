"""Unity Hash128（SpookyHash V2, 128bit）实现 + 骨骼哈希校验。

用途：Unity 的 Mesh.boneNameHashes 存的是「骨骼路径」的 32 位哈希。
把这个算出来，才能把「共享部件网格」和「任意英雄的 prefab 骨架」对上，
从而把通用部件拼成完整角色。

用法：
    python spooky_hash.py --sf <含网格的SF> --skel-sf <含骨架的SF>
"""
import argparse
import os
import struct
import sys

M = (1 << 64) - 1
SC_CONST = 0xDEADBEEFDEADBEEF


def rot64(x, k):
    x &= M
    return ((x << k) | (x >> (64 - k))) & M


def short_mix(h0, h1, h2, h3):
    h2 = rot64(h2, 50); h2 = (h2 + h3) & M; h0 ^= h2
    h3 = rot64(h3, 52); h3 = (h3 + h0) & M; h1 ^= h3
    h0 = rot64(h0, 30); h0 = (h0 + h1) & M; h2 ^= h0
    h1 = rot64(h1, 41); h1 = (h1 + h2) & M; h3 ^= h1
    h2 = rot64(h2, 54); h2 = (h2 + h3) & M; h0 ^= h2
    h3 = rot64(h3, 48); h3 = (h3 + h0) & M; h1 ^= h3
    h0 = rot64(h0, 38); h0 = (h0 + h1) & M; h2 ^= h0
    h1 = rot64(h1, 37); h1 = (h1 + h2) & M; h3 ^= h1
    h2 = rot64(h2, 62); h2 = (h2 + h3) & M; h0 ^= h2
    h3 = rot64(h3, 34); h3 = (h3 + h0) & M; h1 ^= h3
    h0 = rot64(h0, 5);  h0 = (h0 + h1) & M; h2 ^= h0
    h1 = rot64(h1, 36); h1 = (h1 + h2) & M; h3 ^= h1
    return h0, h1, h2, h3


def short_end(h0, h1, h2, h3):
    h3 ^= h2; h2 = rot64(h2, 15); h3 = (h3 + h2) & M
    h0 ^= h3; h3 = rot64(h3, 52); h0 = (h0 + h3) & M
    h1 ^= h0; h0 = rot64(h0, 26); h1 = (h1 + h0) & M
    h2 ^= h1; h1 = rot64(h1, 51); h2 = (h2 + h1) & M
    h3 ^= h2; h2 = rot64(h2, 28); h3 = (h3 + h2) & M
    h0 ^= h3; h3 = rot64(h3, 9);  h0 = (h0 + h3) & M
    h1 ^= h0; h0 = rot64(h0, 47); h1 = (h1 + h0) & M
    h2 ^= h1; h1 = rot64(h1, 54); h2 = (h2 + h1) & M
    h3 ^= h2; h2 = rot64(h2, 32); h3 = (h3 + h2) & M
    h0 ^= h3; h3 = rot64(h3, 25); h0 = (h0 + h3) & M
    h1 ^= h0; h0 = rot64(h0, 63); h1 = (h1 + h0) & M
    return h0, h1, h2, h3


def hash128(data, seed1=0, seed2=0):
    """SpookyHash V2 128bit；data 为 bytes。返回 (low64, high64)。"""
    n = len(data)
    h0, h1, h2, h3 = seed1, seed2, SC_CONST, SC_CONST
    pos = 0
    # 32 字节一组
    while n - pos >= 32:
        a, b, c, d = struct.unpack_from('<QQQQ', data, pos)
        h2 = (h2 + a) & M; h3 = (h3 + b) & M
        h0, h1, h2, h3 = short_mix(h0, h1, h2, h3)
        h0 = (h0 + c) & M; h1 = (h1 + d) & M
        pos += 32
    rem = n - pos
    if rem >= 16:
        a, b = struct.unpack_from('<QQ', data, pos)
        h2 = (h2 + a) & M; h3 = (h3 + b) & M
        h0, h1, h2, h3 = short_mix(h0, h1, h2, h3)
        pos += 16
        rem -= 16
    tail = data[pos:]
    h3 = (h3 + (n << 56)) & M
    if rem >= 9:
        # d 累加第 8 字节起的剩余部分
        for i in range(8, rem):
            h3 = (h3 + (tail[i] << (8 * (i - 8)))) & M
        h2 = (h2 + int.from_bytes(tail[:8], 'little')) & M
    elif rem == 8:
        h2 = (h2 + int.from_bytes(tail[:8], 'little')) & M
    elif rem > 0:
        h2 = (h2 + int.from_bytes(tail[:rem], 'little')) & M
    else:
        h2 = (h2 + SC_CONST) & M
        h3 = (h3 + SC_CONST) & M
    h0, h1, h2, h3 = short_end(h0, h1, h2, h3)
    return h0, h1


def variants(path, name):
    """骨骼哈希可能基于这些字符串之一。"""
    out = [path, name]
    if '/' in path:
        out.append(path.split('/', 1)[1])
    out += [path.lower(), name.lower()]
    return out


def low32(v):
    return v & 0xFFFFFFFF


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sf', required=True, help='含 Mesh 的 SF')
    ap.add_argument('--skel-sf', required=True, help='含骨架 Transform 的 SF')
    a = ap.parse_args()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import t_sf

    s1 = t_sf.load(a.sf)
    targets = {}
    for pid, o in s1.objects.items():
        if o.class_id != 43:
            continue
        m = o.parse_as_object()
        hs = [int(x) & 0xFFFFFFFF for x in (m.m_BoneNameHashes or [])]
        if hs:
            targets[m.m_Name] = set(hs)
    print('目标网格 %d 个' % len(targets))
    for k, v in targets.items():
        print('   %-40s 骨骼哈希 %d' % (k, len(v)))

    s2 = t_sf.load(a.skel_sf)
    go = {p: o for p, o in s2.objects.items() if o.class_id == 1}
    tr = [(p, o.parse_as_object()) for p, o in s2.objects.items() if o.class_id == 4]
    name, father = {}, {}
    for pid, d in tr:
        try:
            name[pid] = go[d.m_GameObject.path_id].read().m_Name
        except Exception:
            name[pid] = None
        father[pid] = getattr(d.m_Father, 'path_id', 0)

    def path_of(pid, guard=0):
        if pid in (0, None) or guard > 80:
            return ''
        p = path_of(father.get(pid, 0), guard + 1)
        n = name.get(pid) or ''
        return (p + '/' + n) if p else n

    allh = set().union(*targets.values())
    print('骨架节点 %d，目标哈希总数 %d' % (len(name), len(allh)))
    for algo, fn in (('h1_low32', lambda s: low32(hash128(s.encode())[0])),
                     ('h2_low32', lambda s: low32(hash128(s.encode())[1]))):
        for fname in ('path', 'name', 'path_noroot'):
            hit = 0
            for pid in name:
                p = path_of(pid)
                if fname == 'name':
                    s0 = name.get(pid) or ''
                elif fname == 'path_noroot':
                    s0 = p.split('/', 1)[1] if '/' in p else p
                else:
                    s0 = p
                if not s0:
                    continue
                if fn(s0) in allh:
                    hit += 1
            print('  %-9s %-12s 命中 %d / %d' % (algo, fname, hit, len(name)))


if __name__ == '__main__':
    main()
