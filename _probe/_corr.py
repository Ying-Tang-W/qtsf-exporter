# -*- coding: utf-8 -*-
"""临时诊断 3：用「同名的未压缩片段」当标定尺，验证压缩片段的曲线归属

思路：15213_Hero_Come_FS01（未压缩，骨骼已知）与 15213_Global_Come_FS01（压缩）
     是同一段动作的两个版本。若压缩片段的流区曲线能与已知骨骼的旋转曲线对上，
     就等于拿到了「曲线号 -> 骨骼」的正确答案，可以反推排序规则。
"""
import os, sys, struct
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap
from g_anim_v4 import parse_clip

AD = os.path.join(HERE, '../提取输出/_fresh_wzj/anims')


def load(name):
    for f in sorted(x for x in os.listdir(AD) if x.endswith('.anim.bin')):
        b = open(os.path.join(AD, f), 'rb').read()
        L = int.from_bytes(b[:4], 'little')
        if b[4:4 + L].decode('utf-8', 'replace') == name:
            return os.path.join(AD, f), b
    return None, None


def comp_curves(b):
    """返回 (name, times, {curve_idx: (t, v) 数组}, cc, frames)"""
    nm, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    r.f32(); r.i32(); r.o += 24; r.u32(); M0 = r.o
    best = None
    for p in range(M0, min(M0 + 262144, len(b) - 64), 4):
        try:
            fr, cc, di, after = ap.try_stream(b, p)
        except Exception:
            continue
        best = (fr, cc, di, after, p)
        break
    if best is None:
        return None
    fr, cc, di, after, sp = best
    curves = {}
    for t, keys in fr:
        for idx, coeff in keys:
            curves.setdefault(idx, []).append((t, coeff[3]))
    for k in curves:
        curves[k].sort(key=lambda x: x[0])
        curves[k] = np.array(curves[k])
    return {'name': nm, 'cc': cc, 'curves': curves, 'frames': fr, 'after': after,
            'dense': di}


def series_at(curves, idx, tgrid):
    c = curves.get(idx)
    if c is None or len(c) == 0:
        return None
    t = c[:, 0]
    t = np.where(t < -1e30, 0.0, t)
    return np.interp(tgrid, t, c[:, 1])


def main():
    fc, cb = load('15213_Global_Come_FS01')
    uf, ub = load('15213_Hero_Come_FS01')
    print('压缩:', os.path.basename(fc), ' 未压缩:', os.path.basename(uf))
    C = comp_curves(cb)
    print('压缩 cc=%d 帧=%d dense=%s' % (C['cc'], len(C['frames']), C['dense']))
    U = parse_clip(ub)
    print('未压缩轨道 %d' % len(U['tracks']))

    # 压缩片段：取前若干 4 组，检查是否单位四元数
    ts = [t for t, _ in C['frames'] if t > -1e30]
    print('压缩时间轴 %.2f..%.2f (%d 帧)' % (min(ts), max(ts), len(ts)))
    tg = np.linspace(min(ts), max(ts), 60)
    quads = []
    for i in range(C['cc'] // 4):
        cols = [series_at(C['curves'], 4 * i + k, tg) for k in range(4)]
        if any(c is None for c in cols):
            continue
        M = np.stack(cols, 1)
        n = np.linalg.norm(M, axis=1)
        quads.append((i, M, float(np.mean(np.abs(n - 1) < 0.03))))
    print('四元数组 %d 个，其中归一比例>0.7 的 %d 个'
          % (len(quads), sum(1 for q in quads if q[2] > 0.7)))

    # 未压缩片段：整理各骨骼的旋转序列（同名通道 4 维重新组合）
    # parse_clip 把四元数拆成单通道 4 分量矩阵，这里按 (path, attr) 聚合
    rot = {}
    for tr in U['tracks']:
        if tr['attr'] != 2:
            continue
        rot.setdefault(tr['path'], tr)
    print('未压缩旋转骨骼 %d 根' % len(rot))

    # 相关性匹配
    def norm_series(tr, tg):
        t = np.asarray(tr['times'], float)
        t = np.where(t < -1e30, 0.0, t)
        v = np.asarray(tr['values'], float)
        out = np.stack([np.interp(tg, t, v[:, k]) for k in range(v.shape[1])], 1)
        return out

    from g_glb_v5 import hash_index  # noqa
    print('\n压缩组 -> 最相似的未压缩骨骼（按旋转曲线相关度）:')
    for gi, M, okfrac in quads[:12]:
        best = None
        for path, tr in rot.items():
            V = norm_series(tr, tg)
            if V.shape[1] != 4:
                continue
            # 允许符号翻转
            for sg in (1, -1):
                a = (M * sg).ravel()
                bb = V.ravel()
                if a.std() < 1e-9 or bb.std() < 1e-9:
                    continue
                c = float(np.corrcoef(a, bb)[0, 1])
                if best is None or c > best[0]:
                    best = (c, path, sg)
        print('  组%2d 归一%.2f -> %s  相关 %.3f'
              % (gi, okfrac, (best[1] and ('0x%08x' % best[1])) if best else '-',
                 best[0] if best else 0))


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        import traceback
        traceback.print_exc()
