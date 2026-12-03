# -*- coding: utf-8 -*-
"""完整解析王者 AnimationClip 全部语义: frames + bindings + 曲线空间映射"""
import struct, os, sys, json, zlib, collections

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import anim_parser as ap

def u32(b, o): return struct.unpack_from('<I', b, o)[0]
def i32(b, o): return struct.unpack_from('<i', b, o)[0]
def f32(b, o): return struct.unpack_from('<f', b, o)[0]

def parse_full(b):
    """AnimationClip 二进制 -> {name, cc, nB, bindings, curves, f6, times}

    curves[idx] = {'streamed': [(t, value, outSlope), ...]} 或 {'const': value}
    布局细节全部交给 anim_parser（含多候选扫描 + 全字段校验），这里只做
    「曲线空间 ↔ 绑定」的重组。
    """
    info, frames, const_vals, dinfo, bindings = ap.parse_anim(b)
    cc = info['stream']['cc']

    streamed = {}
    for t, keys in frames:
        for idx, coeff in keys:
            streamed.setdefault(idx, []).append((t, coeff[3], coeff[2]))
    curves = {}
    for idx, pts in streamed.items():
        pts.sort(key=lambda x: x[0])
        curves[idx] = {'streamed': pts}
    for k, v in enumerate(const_vals):
        curves[cc + k] = {'const': v}

    bds = [{'path': p, 'attr': a, 'typeID': t} for (p, a, t) in bindings]
    return {
        'name': info['name'], 'cc': cc, 'nB': len(const_vals),
        'bd_n': len(bds), 'bindings': bds, 'curves': curves,
        'f6': info['f6'], 'times': [t for t, _ in frames],
        'residue': info['residue'], 'dense': dinfo,
    }


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit('用法: python anim_full.py <xxx.anim.bin>')
    b = open(sys.argv[1], 'rb').read()
    info = parse_full(b)
    print('name:', info['name'])
    print('cc:', info['cc'], 'nB:', info['nB'], 'bd_n:', info['bd_n'])
    print('f6:', ['%.4g' % x for x in info['f6']])
    print('times 前5:', ['%.3g' % t for t in info['times'][:5]], '... 共', len(info['times']))
    print('流区曲线数:', sum(1 for c in info['curves'].values() if 'streamed' in c))
    print('常量曲线数:', sum(1 for c in info['curves'].values() if 'const' in c))
    for x in info['bindings'][:8]:
        print('  path=%08x attr=%d type=%d sfid=%d spid=%d' % (
            x['path'], x['attr'], x['typeID'], x['sfid'], x['spid']))
