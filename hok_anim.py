# -*- coding: utf-8 -*-
"""hok_anim.py —— HOK 私有 AnimationClip 解析器（Python 移植）

移植自 qtsvfs-unified/src/HokAnimation.cpp（其对位实现是 Studio-HoK 的
AssetStudio/Classes/AnimationClip.cs）。解决了原 anim_parser.py 只覆盖
non-legacy muscle 路径、且完全不认 HOK 压缩 dense 段的问题。

覆盖两条分支：
  A) m_Legacy = 1 —— 曲线在 m_HokLegacyAnimation（路径字符串表 + 链式索引 + bindings）
  B) m_Legacy = 0 —— 曲线在 m_MuscleClip.m_Clip，dense 段是 HOK u16 位打包

两者共用 decode_hok_dense()：每帧位宽 = Σ range 位宽，按 16-bit 字 LSB-first 读。

对外：
  parse(raw, phase=0, deep=False) -> dict
    {'name','legacy','sample_rate','begin','duration','tracks':[...], 'euler_tracks':[...]}
    track = {'path': str|None, 'path_hash': int|None, 'attr': int, 'class_id': int,
             'times': [...], 'values': ndarray(N,K)}
"""

import struct
import numpy as np


class ParseError(Exception):
    pass


class Cur:
    """Unity ObjectReader 口径的游标：对齐按绝对流位置，phase = 对象起点 % 4。"""

    __slots__ = ('b', 'o', 'base')

    def __init__(self, b, o=0, phase=0):
        self.b = b
        self.o = o
        self.base = phase

    def left(self):
        return len(self.b) - self.o

    def need(self, k):
        if self.o + k > len(self.b):
            raise ParseError('越界 @%d 需要 %d 剩 %d' % (self.o, k, self.left()))

    def i8(self):
        self.need(1)
        v = self.b[self.o]
        self.o += 1
        return v

    def i32(self):
        self.need(4)
        v = struct.unpack_from('<i', self.b, self.o)[0]
        self.o += 4
        return v

    def u32(self):
        self.need(4)
        v = struct.unpack_from('<I', self.b, self.o)[0]
        self.o += 4
        return v

    def u64(self):
        self.need(8)
        v = self.b[self.o:self.o + 8]
        self.o += 8
        return v

    def f32(self):
        self.need(4)
        v = struct.unpack_from('<f', self.b, self.o)[0]
        self.o += 4
        return v

    def align4(self):
        # 相对 0 对应绝对位置 base；把绝对位置对齐到 4 的倍数
        abs_o = self.o + self.base
        abs_o = (abs_o + 3) & ~3
        self.o = abs_o - self.base

    def skip(self, k):
        self.need(k)
        self.o += k

    def astring(self):
        n = self.i32()
        if n < 0 or n > self.left():
            raise ParseError('字符串长度异常 %d @%d' % (n, self.o))
        s = self.b[self.o:self.o + n].decode('utf-8', 'replace')
        self.o += n
        self.align4()
        return s

    def count(self, n, min_bytes):
        """有界 count：返回元素个数，越界即抛。"""
        if n < 0:
            raise ParseError('count<0 @%d' % self.o)
        avail = self.left() // max(1, min_bytes)
        if n > avail:
            raise ParseError('count %d 超出剩余字节 (%d 元素可用) @%d' % (n, avail, self.o))
        return n

    # --- 数组 ---
    def f32_array(self):
        n = self.count(self.i32(), 4)
        a = np.frombuffer(self.b, dtype='<f4', count=n, offset=self.o).astype(np.float64)
        self.o += 4 * n
        return a

    def u16_array(self):
        n = self.count(self.i32(), 2)
        a = np.frombuffer(self.b, dtype='<u2', count=n, offset=self.o)
        self.o += 2 * n
        self.align4()
        return a

    def u32_array(self):
        n = self.count(self.i32(), 4)
        a = np.frombuffer(self.b, dtype='<u4', count=n, offset=self.o)
        self.o += 4 * n
        self.align4()
        return a


# ------------------------------------------------------------------ dense 段 ---

def decode_hok_dense(frames, curves, words, ranges):
    """HOK 压缩 dense → (frames, curves) 的 float 矩阵。逐句移植自 DecodeHokSamples。"""
    dim_of = {1: 4, 2: 3, 3: 1}
    dim_sum = 0
    for r in ranges:
        gt = r['kind'] & 255
        if gt not in dim_of:
            raise ParseError('unknown group kind=%d' % r['kind'])
        if (r['kind'] >> 8) > 16:
            raise ParseError('bitWidth > 16')
        dim_sum += dim_of[gt]
    if dim_sum != curves:
        raise ParseError('dense 维度不符 dims=%d curveCount=%d' % (dim_sum, curves))

    bits_per_frame = 0
    for r in ranges:
        gt = r['kind'] & 255
        bw = r['kind'] >> 8
        d = dim_of[gt]
        bits_per_frame += d * 16 if bw == 0 else (3 + bw * 3 if gt == 1 else d * bw)

    words_per_frame = (bits_per_frame + 15) // 16

    nw = len(words)
    # 变体：每帧末尾多一个 0 padding 字
    if bits_per_frame > 0 and bits_per_frame % 16 == 0 and \
            nw == frames * (words_per_frame + 1):
        pad_ok = True
        for f in range(frames):
            if words[(f + 1) * (words_per_frame + 1) - 1] != 0:
                pad_ok = False
                break
        if pad_ok:
            words_per_frame += 1

    if words_per_frame * frames != nw:
        raise ParseError('dense 打包长度不符 wordsPerFrame=%d frames=%d words=%d'
                         % (words_per_frame, frames, nw))

    out = np.zeros((frames, curves), dtype=np.float32)
    wi_all = words.astype(np.uint32)

    def read_bits(width, bit):
        """LSB-first 读 width 位，返回 (值, 新 bit 位置)。"""
        v = 0
        for shift in range(width):
            wi = (bit + shift) // 16
            if wi >= nw:
                return v, bit + shift
            v |= ((int(wi_all[wi]) >> ((bit + shift) % 16)) & 1) << shift
        return v, bit + width

    for f in range(frames):
        bit = f * words_per_frame * 16
        col = 0

        for r in ranges:
            gt = r['kind'] & 255
            bw = r['kind'] >> 8
            mn = r['min']; st = r['step']
            d = dim_of[gt]
            if gt == 1 and bw != 0:
                x, bit = read_bits(bw, bit)
                y, bit = read_bits(bw, bit)
                z, bit = read_bits(bw, bit)
                x = mn + x * st; y = mn + y * st; z = mn + z * st
                flags, bit = read_bits(3, bit)
                omitted = flags & 3
                vals = [x, y, z]
                k = 0
                ssum = 0.0
                for comp in range(4):
                    if comp == omitted:
                        continue
                    v = vals[k]
                    k += 1
                    out[f, col + comp] = v
                    ssum += float(v) * float(v)
                if ssum > 1.01:
                    raise ParseError('非法压缩四元数 sum=%.4f' % ssum)
                last = (1.0 - ssum) ** 0.5
                out[f, col + omitted] = last * (-1.0 if (flags & 4) else 1.0)
                col += 4
            else:
                w = 16 if bw == 0 else bw
                for _ in range(d):
                    raw_v, bit = read_bits(w, bit)
                    out[f, col] = mn + raw_v * st
                    col += 1
    return out


def read_dense_clip(c, hok):
    dc = {
        'frames': c.i32(),
        'curves': c.u32(),
        'rate': c.f32(),
        'begin': c.f32(),
        'samples': None,
        'packed': None,
        'ranges': [],
    }
    dc['samples'] = c.f32_array()
    if hok:
        dc['packed'] = c.u16_array()
        rc = c.count(c.i32(), 12)
        for _ in range(rc):
            dc['ranges'].append({'min': c.f32(), 'step': c.f32(), 'kind': c.u32()})
        if dc['packed'] is not None and len(dc['packed']):
            if dc['samples'] is not None and len(dc['samples']):
                raise ParseError('dense 两种编码同时非空')
            dc['samples'] = decode_hok_dense(dc['frames'], dc['curves'],
                                             dc['packed'], dc['ranges']).reshape(-1)
    return dc


def read_streamed_clip(c):
    data = c.u32_array()
    return {'data': np.asarray(data, dtype=np.uint32), 'curve_count': c.u32()}


def _curve_keys(c, dim):
    n = c.count(c.i32(), 4 + dim * 12 + 20)
    keys = []
    for _ in range(n):
        t = c.f32()
        v = [c.f32() for _ in range(dim)]
        for _ in range(dim):   # inSlope
            c.f32()
        for _ in range(dim):   # outSlope
            c.f32()
        c.i32()                # weightedMode
        for _ in range(dim):   # inWeight
            c.f32()
        for _ in range(dim):   # outWeight
            c.f32()
        keys.append((t, v))
    c.i32(); c.i32(); c.i32()  # Pre/PostInfinity, RotationOrder
    return keys


def _skip_human_pose(c):
    def xform():
        c.skip(4 * 10)
    xform()             # m_RootX
    c.skip(4 * 3)       # m_LookAtPosition
    c.skip(4 * 4)       # m_LookAtWeight
    ng = c.count(c.i32(), 40)
    c.skip(4 * 16 * ng)  # HumanGoal: XForm(10)+2+3+1 = 16 floats
    for _ in range(2):  # left/right HandPose
        c.skip(4 * 10)
        nh = c.count(c.i32(), 4)
        c.skip(4 * nh)
        c.skip(4 * 4)
    nd = c.count(c.i32(), 4)
    c.skip(4 * nd)
    nt = c.count(c.i32(), 12)
    c.skip(4 * 3 * nt)


# ------------------------------------------------------------ legacy 分支 ---

def read_hok_legacy(c):
    """返回 {'bindings':[...], 'start','stop','streamed','dense','constant'}"""
    hok = {'size_field': c.u32()}
    hok['streamed'] = read_streamed_clip(c)
    hok['dense'] = read_dense_clip(c, True)
    hok['constant'] = c.f32_array()
    c.skip(36)

    size_field = hok['size_field']
    packed = hok['dense']['packed']
    ranges = hok['dense']['ranges']
    legacy_word = (size_field != 0 and packed is not None and len(packed) > 0
                   and len(ranges) > 0
                   and all((r['kind'] >> 8) == 0 for r in ranges))

    def read_tail(cur, extra_word):
        if extra_word:
            cur.u32()
        start = cur.f32()
        stop = cur.f32()
        if not (np.isfinite(start) and np.isfinite(stop)) or stop < start:
            raise ParseError('legacy tail 时间非法')
        nn = cur.count(cur.i32(), 1)
        names = [cur.astring() for _ in range(nn)]
        np_ = cur.count(cur.i32(), 4)
        path_idx = [cur.i32() for _ in range(np_)]
        nb = cur.count(cur.i32(), 24)

        paths = []
        parts = []
        for idx in path_idx:
            if idx == -1:
                paths.append('/'.join(parts))
                parts = []
            else:
                if idx < 0 or idx >= len(names):
                    raise ParseError('pathIndex 越界 %d/%d' % (idx, len(names)))
                parts.append(names[idx])
        if parts or len(paths) != nb:
            raise ParseError('path 还原失败 parts=%d paths=%d nb=%d'
                             % (len(parts), len(paths), nb))

        bs = []
        for i in range(nb):
            attr = cur.astring()
            cur.i32()    # script.m_FileID
            cur.u64()    # script.m_PathID
            class_id = cur.i32()
            cur.u32()    # hash
            bs.append({'attr': attr, 'class_id': class_id, 'path': paths[i]})
        return start, stop, bs

    for extra in (legacy_word, not legacy_word):
        cur = Cur(c.b, c.o, c.base)
        try:
            start, stop, bs = read_tail(cur, extra)
        except ParseError:
            continue
        c.o = cur.o
        hok['start'] = start
        hok['stop'] = stop
        hok['bindings'] = bs
        hok['extra_word'] = extra
        return hok
    raise ParseError('legacy tail 两种布局都失败')


def _binding_dim(b):
    if b['class_id'] == -1:
        try:
            a = int(b['attr'])
        except Exception:
            a = 0
        if a < 1 or a > 4:
            raise ParseError('transform binding attribute 非法: %r' % b['attr'])
        return 4 if a == 2 else 3
    return 1


def tracks_from_legacy(hok):
    bindings = hok['bindings']
    dc = hok['dense']
    dims = [_binding_dim(b) for b in bindings]
    total = sum(dims)
    expect = hok['streamed']['curve_count'] + dc['curves'] + len(hok['constant'])
    if total != expect:
        raise ParseError('binding 维度与样本列不符 dims=%d expect=%d (stream=%d dense=%d const=%d)'
                         % (total, expect, hok['streamed']['curve_count'],
                            dc['curves'], len(hok['constant'])))

    ncurves = dc['curves']
    frames = dc['frames']
    tracks = []
    warn = []

    if ncurves == 0:
        # 数据在 constant 里：按 binding 维度展开成单帧
        const = hok['constant']
        if len(const) and len(bindings) <= len(const):
            col = 0
            t0 = float(hok['stop'])
            for i, b in enumerate(bindings):
                d = dims[i]
                if col + d > len(const):
                    break
                tracks.append({
                    'path': b['path'], 'path_hash': None,
                    'attr': _attr_int(b), 'class_id': 4 if b['class_id'] == -1 else b['class_id'],
                    'times': [t0], 'values': np.asarray([const[col:col + d]], dtype=np.float32),
                })
                col += d
            rate = dc['rate'] if dc['rate'] > 0 else 30.0
            return tracks, rate, warn
        raise ParseError('dense/constant 都为空 bindings=%d stream=%d const=%d'
                         % (len(bindings), hok['streamed']['curve_count'], len(const)))

    samples = dc['samples']
    if samples is None or len(samples) < frames * ncurves:
        raise ParseError('dense 样本不足 need=%d have=%d'
                         % (frames * ncurves, 0 if samples is None else len(samples)))
    S = np.asarray(samples, dtype=np.float32).reshape(frames, ncurves)

    stream_cols = hok['streamed']['curve_count']
    dense_begin = stream_cols
    dense_end = stream_cols + ncurves

    if stream_cols or len(hok['constant']):
        warn.append('streamed/constant 曲线未导出（仅 dense）')

    rate = dc['rate'] if dc['rate'] != 0 else 1.0
    col = 0
    for i, b in enumerate(bindings):
        d = dims[i]
        if col >= dense_begin and col + d <= dense_end:
            off = col - dense_begin
            times = [dc['begin'] + f / rate for f in range(frames)]
            tracks.append({
                'path': b['path'], 'path_hash': None,
                'attr': _attr_int(b), 'class_id': 4 if b['class_id'] == -1 else b['class_id'],
                'times': times, 'values': S[:, off:off + d].copy(),
            })
        col += d
    if not tracks:
        raise ParseError('没有 binding 完全落在 dense 列区间')
    return tracks, rate, warn


def _attr_int(b):
    try:
        return int(b['attr'])
    except Exception:
        return 0


# --------------------------------------------------------- non-legacy 分支 ---

def tracks_from_muscle(dense, bindings, sample_rate):
    ncurves = dense['curves']
    frames = dense['frames']
    samples = dense['samples']
    if ncurves == 0 or frames == 0 or samples is None or not len(samples):
        raise ParseError('muscle dense 为空 curves=%d frames=%d' % (ncurves, frames))
    S = np.asarray(samples, dtype=np.float32).reshape(frames, ncurves)

    spans = []
    ci = 0
    for bi, b in enumerate(bindings):
        if b['is_pptr']:
            continue
        if b['class_id'] == 4 and b['attr'] == 2:
            d = 4
        elif b['class_id'] == 4 and b['attr'] in (1, 3, 4):
            d = 3
        else:
            d = 1
        if ci + d > ncurves:
            break
        spans.append((bi, ci, d))
        ci += d
    if not spans:
        raise ParseError('muscle: 无 binding 覆盖 dense 列')

    rate = dense['rate'] if dense['rate'] != 0 else 1.0
    times = [dense['begin'] + f / rate for f in range(frames)]
    tracks = []
    for bi, col, d in spans:
        b = bindings[bi]
        tracks.append({
            'path': None, 'path_hash': b['path_hash'],
            'attr': b['attr'], 'class_id': b['class_id'],
            'times': times, 'values': S[:, col:col + d].copy(),
        })
    return tracks, rate


def parse(raw, phase=0):
    """解析一只 HOK AnimationClip 对象字节。失败抛 ParseError。"""
    c = Cur(raw, 0, phase)
    name = c.astring()
    b0, b1, b2 = c.i8(), c.i8(), c.i8()
    legacy = b0 != 0
    c.align4()

    # 六类标准曲线
    nr = c.count(c.i32(), 8)
    quat_tracks = []
    for _ in range(nr):
        keys = _curve_keys(c, 4)
        path = c.astring()
        if keys:
            quat_tracks.append({
                'path': path, 'path_hash': None, 'attr': 2, 'class_id': 4,
                'times': [k[0] for k in keys],
                'values': np.asarray([k[1] for k in keys], dtype=np.float32),
            })
    ncr = c.count(c.i32(), 4)
    if ncr != 0:
        raise ParseError('compressed rotation curves 非零（未实现）=%d' % ncr)
    for dim, attr in ((3, 4), (3, 1), (3, 3)):
        n = c.count(c.i32(), 8)
        for _ in range(n):
            keys = _curve_keys(c, dim)
            path = c.astring()
            if keys:
                quat_tracks.append({
                    'path': path, 'path_hash': None, 'attr': attr, 'class_id': 4,
                    'times': [k[0] for k in keys],
                    'values': np.asarray([k[1] for k in keys], dtype=np.float32),
                })
    nf = c.count(c.i32(), 8)
    for _ in range(nf):
        _curve_keys(c, 1)
        c.astring(); c.astring()
        c.i32(); c.i32(); c.u64(); c.i32()
    npp = c.count(c.i32(), 4)
    for _ in range(npp):
        n2 = c.count(c.i32(), 16)
        for _ in range(n2):
            c.f32(); c.i32(); c.u64()
        c.astring()

    sample_rate = c.f32()
    c.i32()          # wrapMode
    c.skip(24)       # bounds: center(3) + extent(3)

    hok = read_hok_legacy(c)

    out = {'name': name, 'legacy': legacy, 'sample_rate': sample_rate,
           'begin': 0.0, 'duration': 0.0, 'tracks': [], 'warnings': []}

    if legacy:
        tracks, rate, warn = tracks_from_legacy(hok)
        out['tracks'] = tracks + quat_tracks
        out['sample_rate'] = rate
        out['begin'] = hok['start']
        out['duration'] = hok['stop']
        out['warnings'] = warn
        out['branch'] = 'legacy'
        return out

    # non-legacy：m_MuscleClip
    c.u32()          # m_MuscleClipSize
    _skip_human_pose(c)     # m_DeltaPose
    c.skip(4 * 10 * 4)      # StartX/StopX/LeftFootStartX/RightFootStartX
    c.skip(4 * 3)           # m_AverageSpeed

    mstream = read_streamed_clip(c)
    mdense = read_dense_clip(c, True)
    mconst = c.f32_array()
    c.skip(36)
    c.skip(4 * 6)           # m_Clip 之后 6 个 float
    nia = c.count(c.i32(), 4)
    c.skip(4 * nia)         # m_IndexArray
    nvd = c.count(c.i32(), 8)
    c.skip(8 * nvd)         # m_ValueArrayDelta
    c.f32_array()           # refPose
    c.skip(11)
    c.align4()

    nb = c.count(c.i32(), 20)
    bindings = []
    for _ in range(nb):
        path_hash = c.u32()
        attr = c.u32()
        c.i32()          # fileID
        c.u64()          # pathID
        class_id = c.i32()
        c.i8(); is_pptr = c.i8(); c.i8()
        c.align4()
        bindings.append({'path_hash': path_hash, 'attr': attr,
                         'class_id': class_id, 'is_pptr': is_pptr != 0})
    nmap = c.count(c.i32(), 12)
    c.skip(12 * nmap)

    if mdense['curves'] == 0:
        raise ParseError('muscle dense 无曲线（streamed=%d const=%d），本实现只导 dense'
                         % (mstream['curve_count'], len(mconst)))
    tracks, rate = tracks_from_muscle(mdense, bindings, sample_rate)
    out['tracks'] = tracks + quat_tracks
    out['sample_rate'] = rate
    out['duration'] = 0.0
    out['branch'] = 'muscle'
    out['warnings'] = ['muscle: 路径为 hash，需按场景链反查']
    return out


def parse_auto(raw):
    """依次试 phase 0..3，返回首个成功结果。只吞 ParseError，代码错误照常抛。"""
    last = None
    for ph in (0, 1, 2, 3):
        try:
            return parse(raw, ph)
        except ParseError as e:
            last = e
    raise ParseError(str(last))


if __name__ == '__main__':
    import sys, glob, os
    args = sys.argv[1:]
    files = []
    for a in args:
        if os.path.isdir(a):
            files.extend(sorted(glob.glob(os.path.join(a, '*.anim.bin'))))
        else:
            files.append(a)
    for fp in files:
        b = open(fp, 'rb').read()
        nm = os.path.basename(fp)
        try:
            r = parse_auto(b)
            print('OK  %-44s %-6s tracks=%3d rate=%5.1f dur=%6.2f'
                  % (nm[:44], r['branch'], len(r['tracks']), r['sample_rate'], r['duration']))
        except Exception as e:
            print('ERR %-44s %s' % (nm[:44], str(e)[:70]))
