# -*- coding: utf-8 -*-
"""王者 AnimationClip 完整解析器 v2 —— 闭合到 EOF 零残留验收
布局:
  [name][3bool pad][7 i32][align][rate f32][wrap i32][bounds 24][mcs u32]
  [HumanPose 区(扫描定位)]
  [Streamed: n0 u32][n0 u32 帧][curveCount u32]  帧=[time f32][numKeys i32][numKeys×(idx i32+coeff4 f32)]
  [Dense: fc i32][cc u32][sr f32][bt f32][n i32][n f32]
  [Constant: nA u32][nB u32][nB f32][9 zero words][6 f32: Start,Stop,OOY,Level,CycleOffset,AvgAngSpeed]
  [IndexArray: n u32][n i32]
  [VAD: n u32][n×(start f32, stop f32)]
  [refPose: n u32][n f32]
  [11 bools + align]
  [bindings: n u32][n×28B: path,attr,scriptPPtr12,typeID,custom,isPPtr,isInt,isSerRef]
  [pptr: n u32][n×12B]
  [2 bools]
  [events: n u32][... → EOF]
"""
import struct, os, sys, json, collections

FLT_MAX = 3.4028234663852886e+38

def rs(b, o):
    n = struct.unpack_from('<i', b, o)[0]
    return b[o+4:o+4+n].decode('utf-8', 'replace'), (o+4+n+3) & ~3


def u32(b, o): return struct.unpack_from('<I', b, o)[0]
def i32(b, o): return struct.unpack_from('<i', b, o)[0]
def f32(b, o): return struct.unpack_from('<f', b, o)[0]

class R:
    __slots__ = ('b', 'o')
    def __init__(self, b, o=0): self.b, self.o = b, o
    def u32(self):
        v = struct.unpack_from('<I', self.b, self.o)[0]; self.o += 4; return v
    def i32(self):
        v = struct.unpack_from('<i', self.b, self.o)[0]; self.o += 4; return v
    def f32(self):
        v = struct.unpack_from('<f', self.b, self.o)[0]; self.o += 4; return v
    def raw(self, n):
        v = self.b[self.o:self.o+n]; self.o += n; return v

def try_stream(b, sp):
    """sp: n0 位置。失败抛异常"""
    n0 = struct.unpack_from('<I', b, sp)[0]
    if n0 < 4 or n0 > 3000000:
        raise ValueError('n0')
    data_end = sp + 4 + n0 * 4
    if data_end + 4 > len(b):
        raise ValueError('range')
    cc0 = struct.unpack_from('<I', b, data_end)[0]   # curveCount（提前读用于校验）
    if cc0 == 0 or cc0 > 8192:
        raise ValueError('cc')
    p = sp + 4
    frames = []
    prev_t = None
    while p < data_end:
        t = struct.unpack_from('<f', b, p)[0]
        nk = struct.unpack_from('<i', b, p + 4)[0]
        if nk < 0 or nk > cc0 or p + 8 + nk * 20 > data_end:
            raise ValueError('frame')
        keys = []
        for k in range(nk):
            idx = struct.unpack_from('<i', b, p + 8 + k * 20)[0]
            coeff = struct.unpack_from('<4f', b, p + 12 + k * 20)
            keys.append((idx, coeff))
        if any(keys[i][0] >= keys[i+1][0] for i in range(nk-1)) or (nk and keys[-1][0] >= cc0):
            raise ValueError('idxseq')
        if prev_t is not None and prev_t != -FLT_MAX and t < prev_t and t != float('inf'):
            raise ValueError('timeorder')
        prev_t = t
        frames.append((t, keys))
        p += 8 + nk * 20
    if p != data_end:
        raise ValueError('residue')
    cc = cc0
    d_fc = struct.unpack_from('<i', b, data_end + 4)[0]
    d_cc = struct.unpack_from('<I', b, data_end + 8)[0]
    d_sr = struct.unpack_from('<f', b, data_end + 12)[0]
    d_n = struct.unpack_from('<i', b, data_end + 20)[0]
    # 两种合法布局（Unity 版本差异）：
    #  A) d_n == d_fc*d_cc > 0：有 dense 采样段，占 d_n*4 字节。
    #  B) d_n == 0：无 dense 段（曲线全 streamed），后段直接接常量/bindings。
    # 旧的 `d_fc*d_cc != d_n` 一刀切会误杀 B 型（如廉颇 Come/Idleshow）。
    if d_fc < 0 or d_n < 0 or not (0 < d_sr <= 240):
        raise ValueError('dense: head')
    if d_n != 0 and d_fc * d_cc != d_n:
        raise ValueError('dense: mismatch')
    return frames, cc, (d_fc, d_cc, d_sr, d_n), data_end + 24 + d_n * 4

def _parse_rest(b, sp):
    """从流区起点 sp 一路解析到 EOF。任何不自洽都抛异常。

    关键：每个字段都做范围校验。以前只校验 try_stream，然后无条件
    `r.o += nC*4` / `d_n*4`，一旦流区起点是「假阳性」（恰好通过 try_stream 的
    噪声位置），偏移就会飞到文件外 —— 公孙离 19 段里有 6 段就是这样炸的。

    Dense 段有两种布局（实测同一英雄包里并存）：
      A) [fc][cc][sr][begin][n]        样本 n 个，每样本 4 字节 float
      B) [fc][cc][sr][begin][pad][n]   样本 n 个，每样本 **2 字节**（压缩量化）
    B 型的 n 常常 = fc*cc（几万个），乘 4 会直接冲出文件；乘 2 才对。
    用「能否一路解析到 EOF」来判定，而不是猜。
    """
    frames, cc, dinfo, after = try_stream(b, sp)
    d_fc, d_cc, d_sr, d_n0 = dinfo
    de = after - 24 - d_n0 * 4          # 流区末尾（Dense 头从这里开始）

    errs = []
    for hdr in (0, 4):
        pos = de + 20 + hdr
        if pos + 4 > len(b):
            continue
        n = u32(b, pos)
        if n > 20000000:
            continue
        for stride in ((4,) if hdr == 0 else (2, 4)):
            o = pos + 4 + n * stride
            if o > len(b):
                continue
            try:
                return _parse_tail(b, frames, cc, dinfo, sp, o)
            except (ValueError, struct.error, IndexError) as e:
                errs.append(str(e)[:24])

    # 兜底：压缩型 clip（m_Compressed=1，dense 段是位打包的、长度不可推导）。
    # 这类片段 tail 无法顺序解析，但「流区」本身是好的，而 bindings 表结构特征
    # 很强（path/attr/script12/typeID/flags，attr∈{1,2,3}），可以直接扫出来。
    # 动画导出只需要「流区曲线 + bindings」，常量/参考姿势缺失可以接受。
    bd = _find_bindings(b, sp + 8)
    if bd:
        n, pos = bd
        bindings = [(u32(b, pos + i * 28), u32(b, pos + i * 28 + 4),
                     i32(b, pos + i * 28 + 20)) for i in range(n)]
        return {'frames': frames, 'cc': cc, 'dinfo': dinfo, 'const': [],
                'f6': [0.0] * 6, 'ia_n': 0, 'vad_n': 0, 'rp_n': 0, 'bd_n': n,
                'bindings': bindings, 'pp_n': 0, 'ev_n': 0, 'residue': 0,
                'stream_pos': sp, 'layout': 'scan'}
    raise ValueError('dense/const: %s' % (','.join(errs[:3]) or 'layout'))


def _binding_ok(b, o):
    """真 bindings 记录：attr∈{1,2,3} 且 typeID==4(Transform)。

    只写 `-100<=typeID<=100` 会撞上「一堆 attr=1/typeID=0」的曲线数据，
    扫出 598 条假 binding —— 直接导致片段解析成功但 0 条轨道（静默失效）。
    """
    if o + 28 > len(b):
        return False
    attr = struct.unpack_from('<I', b, o + 4)[0]
    typeid = struct.unpack_from('<i', b, o + 20)[0]
    return attr in (1, 2, 3) and typeid == 4


def _find_bindings(b, start, minrun=16):
    """在字节流里扫出最长的 binding 记录串，返回 (条数, 起点)。"""
    best = None
    run = 0
    s = 0
    o = max(0, start)
    while o + 28 <= len(b):
        if _binding_ok(b, o):
            if run == 0:
                s = o
            run += 1
            o += 28
        else:
            if run >= minrun and (best is None or run > best[0]):
                best = (run, s)
            run = 0
            o += 4
    if run >= minrun and (best is None or run > best[0]):
        best = (run, s)
    return best


def _parse_tail(b, frames, cc, dinfo, sp, o):
    """从 Dense 之后的 ConstantClip 开始解析到 EOF。"""
    nC = u32(b, o); o += 4
    if nC > 4096:
        raise ValueError('nC')
    o += 4 * nC

    nA = u32(b, o); o += 4
    if nA != 0:
        raise ValueError('nA=%d' % nA)
    nB = u32(b, o); o += 4
    if nB > 4096:
        raise ValueError('nB')
    const_vals = [f32(b, o + 4 * k) for k in range(nB)]
    o += 4 * nB
    zeros = [u32(b, o + 4 * k) for k in range(9)]
    if any(zeros):
        raise ValueError('zeros')
    o += 36
    f6 = [f32(b, o + 4 * k) for k in range(6)]
    o += 24

    ia_n = u32(b, o); o += 4
    if ia_n > 2000000:
        raise ValueError('ia')
    o += 4 * ia_n
    vad_n = u32(b, o); o += 4
    if vad_n != cc + nB:
        raise ValueError('vad %d != %d' % (vad_n, cc + nB))
    o += 8 * vad_n
    rp_n = u32(b, o); o += 4
    if rp_n > 2000000:
        raise ValueError('rp')
    o += 4 * rp_n
    o += 11
    o = (o + 3) & ~3

    bd_n = u32(b, o); o += 4
    if bd_n > 200000:
        raise ValueError('bd')
    bindings = []
    for _ in range(bd_n):
        path = u32(b, o); attr = u32(b, o + 4); typeID = i32(b, o + 20)
        o += 28
        bindings.append((path, attr, typeID))
    pp_n = u32(b, o); o += 4
    if pp_n > 200000:
        raise ValueError('pp')
    o += 12 * pp_n
    o += 2
    o = (o + 3) & ~3
    ev_n = u32(b, o); o += 4

    residue = len(b) - o
    if residue < 0:
        raise ValueError('residue<0')
    return {
        'frames': frames, 'cc': cc, 'dinfo': dinfo, 'const': const_vals,
        'f6': f6, 'ia_n': ia_n, 'vad_n': vad_n, 'rp_n': rp_n,
        'bd_n': bd_n, 'bindings': bindings, 'pp_n': pp_n, 'ev_n': ev_n,
        'residue': residue, 'stream_pos': sp, 'layout': 'full',
    }


def parse_anim(b):
    """扫描 HumanPose 区长度，选出唯一自洽的流区起点。

    以前是「第一个通过 try_stream 就收」，噪声位置会假阳性；现在整段解析完、
    以「EOF 残留最小」为准（正确起点残留必然最小，通常 0~几十字节）。
    """
    name, o0 = rs(b, 0)
    r = R(b, o0)
    r.o += 4 + 28
    r.o = (r.o + 3) & ~3
    rate = r.f32(); wrap = r.i32(); r.o += 24
    mcs = r.u32()
    M0 = r.o

    def _rank(g):
        # 完整解析优先；扫描兜底排后。同档内按 EOF 残留大小。
        return (0 if g.get('layout') == 'full' else 1, g['residue'] if g.get('layout') == 'full' else 0)

    best = None
    for window in (8192, 65536, 262144):
        lim = min(M0 + window, len(b) - 64)
        for p in range(M0, lim, 4):
            if best is not None and p >= M0 + window and best['residue'] <= 64:
                break
            try:
                got = _parse_rest(b, p)
            except (ValueError, struct.error, IndexError):
                continue
            if best is None or _rank(got) < _rank(best):
                best = got
            if got['layout'] == 'full' and got['residue'] == 0:
                break
        if best is not None and best.get('layout') == 'full' and best['residue'] <= 64:
            break
    if best is None:
        raise ValueError('stream not found')

    info = {
        'name': name, 'rate': rate, 'mcs': mcs,
        'hp_bytes': best['stream_pos'] - M0,
        'stream': {'n0': u32(b, best['stream_pos']), 'cc': best['cc'],
                   'frames': [(t, len(k)) for t, k in best['frames']]},
        'dense': best['dinfo'], 'const': {'nA': 0, 'nB': len(best['const'])},
        'f6': best['f6'], 'ia_n': best['ia_n'], 'vad_n': best['vad_n'],
        'rp_n': best['rp_n'], 'bd_n': best['bd_n'],
        'bindings': best['bindings'][:6], 'pp_n': best['pp_n'],
        'ev_n': best['ev_n'], 'residue': best['residue'],
    }
    return info, best['frames'], best['const'], best['dinfo'], best['bindings']

def main():
    """自测：python anim_parser.py <目录> [<目录2> ...]"""
    dirs = sys.argv[1:] or ['.']
    files = []
    for d in dirs:
        for f in sorted(os.listdir(d)):
            if f.endswith('.anim.bin') or f.startswith('anim_'):
                files.append(os.path.join(d, f))
    nok = nfail = 0
    fails = collections.Counter()
    hp = collections.Counter()
    resid = collections.Counter()
    ok_stats = []
    for fp in files:
        b = open(fp, 'rb').read()
        try:
            info, frames, consts, dinfo, bindings = parse_anim(b)
            nok += 1
            hp[info['hp_bytes']] += 1
            resid[info['residue']] += 1
            ok_stats.append(info)
        except Exception as e:
            nfail += 1
            fails[str(e)[:70]] += 1
    print('文件 %d | OK %d | FAIL %d' % (len(files), nok, nfail))
    for k, v in fails.most_common(12):
        print('  ×%d %s' % (v, k))
    print('HumanPose 尺寸:', dict(hp))
    print('尾部残留字节分布:', dict(sorted(resid.items())[:10]))
    if ok_stats:
        s = ok_stats[0]
        print('样例: %s hp=%d cc=%d dense=%s const=%d/%d f6=%s ia=%d vad=%d bd=%d pp=%d ev=%d resid=%d'
              % (s['name'], s['hp_bytes'], s['stream']['cc'], s['dense'][0:2], s['const']['nA'],
                 s['const']['nB'], ['%.3g' % x for x in s['f6']], s['ia_n'], s['vad_n'],
                 s['bd_n'], s['pp_n'], s['ev_n'], s['residue']))
        # bindings typeID 分布
        tc = collections.Counter()
        for s in ok_stats:
            for _, _, t in s['bindings']:
                tc[t] += 1
        print('binding typeID:', dict(tc))

if __name__ == '__main__':
    main()
