# -*- coding: utf-8 -*-
"""切分节点序列 + 解析量化表后的 8684 字节"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import anim_parser as ap
import decode_dense as dd
import decode_compressed as dc

FP = sys.argv[1] if len(sys.argv) > 1 else \
    '../提取输出/3200019907/anims/SF_051_332911_4c3f422e.anim.bin'
d = dd.load(FP)
b = d['b']
tend = d['table_at'] + 12 * len(d['recs'])
names, nodes = dc.read_tables(b, tend)
p_str, nstr = dc.find_strtab(b, tend)

print('cc=%d dcc=%d 链=%d names=%d  gap=%d..%d (%d B)' %
      (d['cc'], d['dcc'], len(nodes), len(names), tend, p_str, p_str - tend))

# ---------- 1. 单调段切分 ----------
segs, s = [], 0
for i in range(1, len(nodes)):
    if nodes[i] <= nodes[i-1]:
        segs.append((s, i - 1, nodes[s], nodes[i-1]))
        s = i
segs.append((s, len(nodes)-1, nodes[s], nodes[-1]))
print('\n=== 节点序列的单调段 ===')
print('段数=%d' % len(segs))
for a, z, v0, v1 in segs:
    print('  [%4d..%4d] len=%-4d 节点 %4d..%-4d (%s .. %s)' %
          (a, z, z-a+1, v0, v1,
           names[v0][:22] if 0 <= v0 < len(names) else '?',
           names[v1][:22] if 0 <= v1 < len(names) else '?'))

# ---------- 2. gap 结构 ----------
print('\n=== 量化表之后 gap 的头部 ===')
g0 = struct.unpack_from('<i', b, tend)[0]
print('首字 int=%d' % g0)
rest = p_str - (tend + 4)
print('剩余 %d 字节 = %d float' % (rest, rest // 4))
print('若首字是 float 个数: %d*4=%d, 与实际差 %d' % (g0, g0*4, rest - g0*4))

fl = np.frombuffer(b[tend+4:tend+4+(rest//4)*4], dtype='<f4')
print('\n前 24 float:', np.round(fl[:24], 4).tolist())
nr = np.linalg.norm(fl[:400].reshape(-1, 4), axis=1)
print('按 4 个一组取模长: 前 20 =', np.round(nr[:20], 3).tolist())
print('  模长≈1 的比例(前400float) = %.2f' % np.mean(np.abs(nr-1) < 0.05))
nr3 = np.linalg.norm(fl[:402].reshape(-1, 3), axis=1)
print('按 3 个一组取模长: 前 12 =', np.round(nr3[:12], 3).tolist())

print('\n=== gap 尾部 48 字节 ===')
tail = b[p_str-48:p_str]
print('hex:', ' '.join('%02x' % x for x in tail))
print('int:', [struct.unpack_from('<i', tail, 4*k)[0] for k in range(12)])
print('flt:', ['%.5g' % struct.unpack_from('<f', tail, 4*k)[0] for k in range(12)])
