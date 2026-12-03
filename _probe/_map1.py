# -*- coding: utf-8 -*-
"""完整字节地图 + 链式索引语义核实"""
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
de = d['de']
tbl = d['table_at']
nrec = len(d['recs'])
rows, dcc = d['raw'].shape
dstart = de + 28
dend = dstart + rows * dcc * 2

print('文件 %d 字节  %s' % (len(b), d['name']))
print('  流区末尾 de=%d  fc=%d dcc=%d sr=%.1f n=%d' % (de, d['fc'], d['dcc'], d['sr'], d['n']))
print('  密集数据 %d..%d (%d 字节, 应为 %d)' % (dstart, dend, dend - dstart, rows * dcc * 2))
print('  量化表 @%d  条数 %d (声明 %d) 结束 %d' % (tbl, nrec, d['declared'], tbl + 12 * nrec))
print('  表后到路径表之间的空隙: %d 字节' % 0)


tend = tbl + 12 * nrec
p_str, nstr = dc.find_strtab(b, tend)         # 路径表紧跟量化表
print('  路径表 @%d  条数 %d' % (p_str, nstr))


print('\n=== 量化表结束(%d) 到 路径表(%d) 之间共 %d 字节 ===' % (tend, p_str, p_str - tend))
gap = b[tend:p_str]
print('十六进制:', ' '.join('%02x' % x for x in gap[:160]))
print('int32   :', [struct.unpack_from('<i', gap, 4 * k)[0] for k in range(min(40, len(gap) // 4))])
print('float   :', ['%.5g' % struct.unpack_from('<f', gap, 4 * k)[0] for k in range(min(40, len(gap) // 4))])

print('\n=== 路径表内容（前 20 / 后 10） ===')
names, nodes = dc.read_tables(b, tend)
print('names=%d nodes=%d' % (len(names), len(nodes)))
for i, s in enumerate(names[:20]):
    print('  %3d %s' % (i, s))
print('  ...')
for i, s in enumerate(names[-10:], len(names) - 10):
    print('  %3d %s' % (i, s))

print('\n=== 链式索引原始数组 ===')
o = p_str + 4
for _ in range(nstr):
    L = struct.unpack_from('<i', b, o)[0]
    o = (o + 4 + L + 3) & ~3
cnt = struct.unpack_from('<I', b, o)[0]
arr = [struct.unpack_from('<i', b, o + 4 + 4 * i)[0] for i in range(cnt)]
print('cnt=%d  值范围 %d..%d  -1 个数=%d' % (cnt, min(arr), max(arr), arr.count(-1)))

groups, cur = [], []
for v in arr:
    if v == -1:
        groups.append(cur); cur = []
    else:
        cur.append(v)
if cur:
    groups.append(cur)
lens = [len(g) for g in groups]
print('组数=%d  链长分布=%s' % (len(groups), {k: lens.count(k) for k in sorted(set(lens))}))
print('前 6 组:', groups[:6])
print('后 4 组:', groups[-4:])
mx = max(max(abs(x) for x in g) if g else -1 for g in groups)
print('组内最大值=%d  names 上限=%d' % (mx, len(names)))
print('组末元素(=节点)前 20:', [g[-1] if g else -1 for g in groups[:20]])
print('组末元素去重数=%d' % len(set(g[-1] for g in groups if g)))
