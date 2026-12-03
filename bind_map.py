# -*- coding: utf-8 -*-
"""bind_map.py —— 绑定映射：把「无名的曲线号」还原成「有名字的骨」

压缩型 AnimationClip 没有 bindings 表，只有
    [路径字符串表 names][链式索引 arr → 每组一条父链，末元素=节点]
链的条数 = 该 clip 的全部绑定数，**顺序就是曲线号的分配顺序**。

两条规律（已在 Idleshow / Come / Idleshow_Action1 上实测确认）：

1) stream 曲线按链序贪心分配
   游标 pos 从头走；对第 i 条链取曲线 pos..pos+3，
   若这 4 条在公共时间点上的模长恒为 1 → 该绑定是 rotation，占 4；
   否则是 translation/scale，占 3。直到 pos 用完 cc。
   Idleshow 得到 201 rotation + 33 三元组 = 234 条，pos 正好 903。

2) dense 曲线的绑定起点 = 链中某个位置，且它**不一定紧接 stream**
   （中间可能夹着「有绑定但无曲线」的场景对象：灯光、RenderSettings
   Volume、伞的骨骼副本……）。Come 就是 stream 覆盖 174 条后，空 30 条，
   dense 才从链 204 开始。
   定位办法：dense 组 k 的姿势与链 (off+k) 的骨 rest 比对，
   取中位角差最小的 off。实测唯一性极强：
       Idleshow  off=234  中位 ≈ 6°   （次优 >35°）
       Come      off=204  中位 3.9°   （次优 36°）
       Action1   off=115  中位 5.3°   （次优 42°）
   选 t=末 帧更稳，因为片段结束通常回到接近 rest 的站姿。

注意：**骨长守恒不能用来验证映射**。纯旋转不改局部位置，骨长必然守恒，
这个判据对任何配错都成立。
"""
import os, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import anim_parser as ap
import decode_stream as ds
import decode_dense as dd
import decode_compressed as dc


def angle(a, b):
    a = a / max(1e-12, float(np.linalg.norm(a)))
    b = b / max(1e-12, float(np.linalg.norm(b)))
    return float(np.degrees(2 * np.arccos(min(1.0, abs(float(np.dot(a, b)))))))


def find_stream(b):
    """定位流区起点。压缩变体的尾段是位打包的、无法顺序解析，
    所以不能用 anim_parser 的「EOF 自洽」判据；改为验证
    「dense 头合法 + 量化表通道数 ≈ dcc」，这个指纹很硬。"""
    name, o0 = ap.rs(b, 0)
    r = ap.R(b, o0)
    r.o += 32
    r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24
    r.u32()
    M0 = r.o
    import struct as _s

    def probe(p):
        try:
            frames, cc, dinfo, after = ap.try_stream(b, p)
        except Exception:
            return None
        de = after - 24 - dinfo[3] * 4
        if de + 28 > len(b):
            return None
        fc, dcc, sr, begin, _z, n = _s.unpack_from('<iiffii', b, de + 4)
        if not (0 < fc < 200000 and 0 < dcc < 20000 and 0 < sr <= 240):
            return None
        cnt, tbl = dd._find_table(b, de + 28, len(b) - 12)
        if cnt < 4:
            return None
        tot = 0
        for k in range(cnt):
            a, st, tag = _s.unpack_from('<ffi', b, tbl + 12 * k)
            tot += 4 if tag == 1 else 3
            if tot >= dcc:
                break
        # 量化表尾部可能混入别的结构被误算成记录，只要够覆盖 dcc 即可。
        if tot < dcc - 4:
            return None
        return dict(frames=frames, cc=cc, dinfo=dinfo, stream_pos=p,
                    layout='direct', residue=0, table=tbl, nrec=cnt)

    got = probe(M0)
    if got:
        return got, rate, name
    for p in range(M0, min(M0 + 65536, len(b) - 64), 4):
        got = probe(p)
        if got:
            return got, rate, name
    return None, rate, name


def load_tables(path_or_bytes):
    if isinstance(path_or_bytes, (bytes, bytearray)):
        b = bytes(path_or_bytes)
    else:
        b = open(path_or_bytes, 'rb').read()
    best, rate, name = find_stream(b)
    if best is None:
        raise ValueError('stream not found')
    sp = best['stream_pos']
    frames = best['frames']
    cc = best['cc']
    dinfo = best['dinfo']
    n0 = __import__('struct').unpack_from('<I', b, sp)[0]
    de = sp + 4 + n0 * 4          # == after - 24 - dinfo[3]*4
    import struct as _s
    fc, dcc, sr, begin, _z, n = _s.unpack_from('<iiffii', b, de + 4)
    cnt, tbl = dd._find_table(b, de + 28, len(b) - 12)
    tend = tbl + 12 * cnt
    names, nodes = dc.read_tables(b, tend)
    recs = [_s.unpack_from('<ffi', b, tbl + 12 * k) for k in range(cnt)]
    dstart = de + 28
    nsamp = (tbl - 4 - dstart) // 2
    rows = nsamp // dcc if dcc else 0
    raw = np.frombuffer(b[dstart:dstart + rows * dcc * 2], dtype='<u2').reshape(rows, dcc)
    # 曲线：idx -> [(t, value)]
    curves = {}
    for t, keys in frames:
        for idx, coeff in keys:
            curves.setdefault(idx, []).append((t, tuple(coeff)))
    for k in curves:
        curves[k].sort(key=lambda x: x[0])
    return dict(b=b, names=names, nodes=nodes, cc=cc, dcc=dcc, fc=fc,
                sr=sr, de=de, table_at=tbl, nrec=cnt, frames=frames,
                rate=rate, name=name, layout=best['layout'],
                recs=recs, raw=raw, rows=rows, n=n, begin=begin, curves=curves)


def _quat_rate(curves, pos, nsamp=9):
    """曲线 pos..pos+3 在公共时间点上的「模长=1」比例，0 表示无法判定"""
    ks = [curves.get(pos + k) for k in range(4)]
    if any(x is None or len(x) == 0 for x in ks):
        return 0.0
    tt = [p[0] for x in ks for p in x if p[0] > -1e30]
    if not tt:
        return 0.0
    t0, t1 = min(tt), max(tt)
    if t1 - t0 < 1e-9:
        return 0.0
    ts = np.linspace(t0, t1, nsamp)
    V = np.array([[ds.eval_curve(x, float(t)) for x in ks] for t in ts])
    nr = np.linalg.norm(V, axis=1)
    return float(np.mean(np.abs(nr - 1) < 0.02))


def stream_plan(curves, cc, nodes=None, limit=None, verbose=False):
    """块法分配 stream 曲线。

    流区里 rotation 是**连续前缀**（Unity/腾讯都这么排），所以不去逐条贪心
    （贪心错一组后面全错位：Idleshow 会算成 233 条、203 个旋转），而是：
        取「模长=1 的最长前缀」R，要求 (cc-4R) 能被 3 整除；
        不整除就往下退，直到整除为止。
    返回 (plan, R, n3, 用掉的曲线数)。plan[i] = (链号 i, 起点, 通道数)。
    """
    if cc >= 4:
        rates = [_quat_rate(curves, 4 * i) for i in range(cc // 4)]
    else:
        rates = []
    # 从大到小找 R：要求 (cc-4R) 能被 3 整除，且前 R 组的整体合格率高。
    # 不能只取"最长合格前缀" —— 个别组因缺帧被判不合格时，会白丢 3 个旋转
    # 并让后面所有绑定错位（Come 就会把 64 个旋转算成 61 个）。
    R = 0
    for cand in range(cc // 4, 0, -1):
        if (cc - 4 * cand) % 3 != 0:
            continue
        if not rates:
            break
        m = float(np.mean(rates[:cand]))
        tail = float(np.mean(rates[max(0, cand - 6):cand]))
        if m >= 0.85 and tail >= 0.7:
            R = cand
            break
    n3 = (cc - 4 * R) // 3
    plan = [(i, 4 * i, 4) for i in range(R)]
    for j in range(n3):
        plan.append((R + j, 4 * R + 3 * j, 3))
    used = 4 * R + 3 * n3
    if verbose:
        print('   block: R=%d 三通道=%d 链数=%d 用曲线=%d/%d' % (R, n3, len(plan), used, cc))
    return plan, R, n3, used


def dense_offset(d, curves, rest, K, rows=None, lo=None, hi=None, step=1):
    """搜索 dense 组起点：dense 组 k ↔ 链 off+k，返回 (off, 中位角差, 样本数, 明细)"""
    V = dd.values(d)
    if rows is None:
        rows = [V.shape[0] - 1]
    Q = V[:, :4 * K].reshape(V.shape[0], K, 4)
    n = len(d['nodes'])
    lo = 0 if lo is None else max(0, lo)
    hi = n - K if hi is None else min(n - K, hi)
    best = None
    scores = []
    for off in range(lo, hi + 1, step):
        ds_ = []
        for k in range(K):
            gi = off + k
            if gi >= n:
                break
            nm = d['names'][d['nodes'][gi]].split('/')[-1]
            if nm not in rest:
                continue
            for r in rows:
                q = Q[r, k]
                q = np.array([q[0], -q[1], -q[2], q[3]])
                ds_.append(angle(q, rest[nm]))
        if len(ds_) < 12:
            continue
        ds_ = np.array(ds_)
        med = float(np.median(ds_))
        scores.append((med, off, len(ds_), float(np.mean(ds_ < 15))))
        if best is None or med < best[0]:
            best = (med, off, len(ds_), float(np.mean(ds_ < 15)))
    return best, sorted(scores)


def build_tracks(path, rest, model=None, verbose=True, rest_pos=None):
    """完整解码一个压缩片段，返回带骨名的轨道"""
    d = load_tables(path)
    curves = d['curves']
    V = dd.values(d)
    K = dd.rotation_layout(V)
    cc = d['cc']
    sr = d['sr']
    rate = d['rate'] if 1 <= d['rate'] <= 240 else 30.0
    plan, R, n3, used = stream_plan(curves, cc)
    n_stream_chain = len(plan)
    dense_names = None
    off = None
    off_src = 'by-chain'
    if K:
        # dense 段排在 stream 之后，中间可能夹一段「有绑定但无曲线」的场景对象
        # （灯光 / RenderSettings Volume / 伞的骨骼副本）。宽度限制在 +90 内。
        best, scores = dense_offset(d, curves, rest, K,
                                    lo=max(0, n_stream_chain - 4),
                                    hi=min(len(d['nodes']) - K, n_stream_chain + 90))
        if best and best[0] < 26.0 and best[2] >= 12:
            off = best[1]
            off_src = 'rest-match %.1f° n=%d' % (best[0], best[2])
        else:
            off = n_stream_chain
            off_src = 'fallback(链数) best=%s' % (('%.1f° n=%d' % (best[0], best[2])) if best else 'none')
    tracks = []
    # stream
    for i, pos, nch in plan:
        if i >= len(d['nodes']):
            break
        nm = d['names'][d['nodes'][i]].split('/')[-1]
        ks = [curves.get(pos + k) for k in range(nch)]
        if any(x is None for x in ks):
            continue
        tt = [p[0] for x in ks for p in x if p[0] > -1e30]
        if not tt:
            continue
        t0, t1 = min(tt), max(tt)
        nk = max(2, min(4000, int(round((t1 - t0) * rate)) + 1))
        ts = np.linspace(t0, t1, nk)
        vals = np.array([[ds.eval_curve(x, float(t)) for x in ks] for t in ts])
        if nch == 4:
            nr = np.linalg.norm(vals, axis=1, keepdims=True); nr[nr < 1e-9] = 1
            vals = vals / nr
            kind = 'rotation'
        else:
            # 三元组：X 镜像后若接近模型 rest 局部位置 → 位移；YZ≈1 → 沿轴缩放；否则丢弃
            vals[:, 0] = -vals[:, 0]
            last = vals[-1]
            rp = rest_pos.get(nm) if rest_pos else None
            if rp is not None and float(np.linalg.norm(last - rp)) < 0.35:
                kind = 'translation'
            elif nm in rest and abs(last[1] - 1) < 0.08 and abs(last[2] - 1) < 0.08:
                kind = 'scale'
            else:
                continue
        tracks.append({'name': nm, 'ch': nch, 'src': 'stream',
                       'kind': kind, 'times': ts, 'values': vals})
    # dense
    if K and off is not None:
        for k in range(K):
            gi = off + k
            if gi >= len(d['nodes']):
                break
            nm = d['names'][d['nodes'][gi]].split('/')[-1]
            q = V[:, 4 * k:4 * k + 4]
            nr = np.linalg.norm(q, axis=1, keepdims=True); nr[nr < 1e-9] = 1
            ts = np.arange(V.shape[0]) / float(d['sr'])
            tracks.append({'name': nm, 'ch': 4, 'src': 'dense', 'kind': 'rotation',
                           'times': ts, 'values': q / nr})
        # dense 段旋转之后的三元组：位移(tag2) / 缩放(tag3)
        # 判据不依赖 tag（偶有误读）：末帧 X 镜像后接近模型 rest → 位移；
        # YZ≈1 且与 rest 相距很远 → 沿轴缩放；其余跳过。
        c0 = K * 4
        k3 = 0
        ts = np.arange(V.shape[0]) / float(d['sr'])
        while c0 + 3 <= d['dcc']:
            gi = off + K + k3
            if gi >= len(d['nodes']):
                break
            nm = d['names'][d['nodes'][gi]].split('/')[-1]
            blk = V[:, c0:c0 + 3].copy()
            blk[:, 0] = -blk[:, 0]                      # X 镜像（与旋转同一约定）
            last = blk[-1]
            rp = rest_pos.get(nm) if rest_pos else None
            kind = None
            if rp is not None and float(np.linalg.norm(last - rp)) < 0.35:
                kind = 'translation'
            elif nm in rest and abs(last[1] - 1) < 0.08 and abs(last[2] - 1) < 0.08:
                kind = 'scale'
            if kind:
                tracks.append({'name': nm, 'ch': 3, 'src': 'dense', 'kind': kind,
                               'times': ts, 'values': blk})
            c0 += 3
            k3 += 1
    if verbose:
        n3t = sum(1 for t in tracks if t.get('kind') in ('translation', 'scale'))
        print('   stream %d 条 (游标 %d/%d)   dense 起点链 %s，%d 组旋转 / %d 条位移缩放'
              % (len(plan), used, cc, off, K, n3t))
    return tracks, dict(plan=plan, used=used, dense_off=off, K=K, d=d, off_src=off_src)
