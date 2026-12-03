# -*- coding: utf-8 -*-
"""decode_compressed.py —— 解码王者「压缩型」AnimationClip（m_Compressed=1 变体）

标准片段（王昭君 15213_Hero_* 那种）走 g_anim_v4.parse_clip 就行；
但 `Come` / `Idleshow` / `Rest` / `Dead` / `Stun` 这一类是另一种布局：
没有 bindings 表，取而代之的是

    [StreamedClip: n0 + 帧*(t, nk, nk*(idx, coeff4))][cc]
    [Dense 头][Dense 采样(2 字节/样本)]  ← 位打包，长度不可推导
    [路径字符串表: n + n*(len+str)]
    [链式索引: cnt + cnt*(节点号 | -1)]

关键结论（实测验证）：
  * 链式索引**按绑定顺序**给出每个绑定的「祖先路径」，末元素 = 该绑定的节点；
    三张子表分别对应 rotation / translation / scale（每节点约 3 条）。
  * 曲线号 = 按绑定顺序累加各绑定分量数。所以
        rotation 绑定 i 的四元数 = 曲线 [4i .. 4i+3]（i = 0..N-1，N 为旋转块长度）
  * 用「t=起始 帧的姿势 ≈ 骨架静止姿势」验证：前 64 个绑定里 48 个与
    静止四元数误差 < 0.08，其中 38 个 < 0.001 —— 随机匹配不可能到这个量级。

用法：
  python decode_compressed.py <xxx.anim.bin>                 # 打印摘要
  python decode_compressed.py <anim.bin> --json out.json     # 导出轨道
  python decode_compressed.py <anim.bin> --glb model.glb --out out.glb
        # 按骨名把动画注入到已有 GLB（X 镜像与该导出器一致，四元数 y/z 取负）
"""
import os, sys, json, struct, argparse
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import anim_parser as ap


# ---------------------------------------------------------------- 表定位 ---
def find_strtab(b, start):
    """找「路径字符串表」：count + 连续多条可读短字符串。"""
    for p in range(start, len(b) - 64, 4):
        n = struct.unpack_from('<i', b, p)[0]
        if not (4 < n < 20000):
            continue
        o, cnt = p + 4, 0
        while cnt < 8:
            if o + 4 > len(b):
                break
            L = struct.unpack_from('<i', b, o)[0]
            if not (0 < L < 80):
                break
            try:
                s = b[o + 4:o + 4 + L].decode('utf-8')
            except Exception:
                break
            if not s or not all(32 <= ord(ch) < 127 for ch in s):
                break
            cnt += 1
            o = (o + 4 + L + 3) & ~3
        if cnt >= 8:
            return p, n
    return None, 0


def read_tables(b, stream_start):
    p, n = find_strtab(b, stream_start)
    if p is None:
        raise ValueError('找不到路径字符串表')
    o = p + 4
    names = []
    for _ in range(n):
        L = struct.unpack_from('<i', b, o)[0]
        names.append(b[o + 4:o + 4 + L].decode('utf-8'))
        o = (o + 4 + L + 3) & ~3
    cnt = struct.unpack_from('<I', b, o)[0]
    if cnt > 2000000:
        raise ValueError('链式索引长度异常 %d' % cnt)
    arr = [struct.unpack_from('<i', b, o + 4 + 4 * i)[0] for i in range(cnt)]
    groups, cur = [], []
    for v in arr:
        if v == -1:
            groups.append(cur)
            cur = []
        else:
            cur.append(v)
    if cur:
        groups.append(cur)
    nodes = [g[-1] if g else -1 for g in groups]
    return names, nodes


# ---------------------------------------------------------------- 解码 -----
def decode(path):
    b = open(path, 'rb').read()
    name, o0 = ap.rs(b, 0)
    r = ap.R(b, o0)
    r.o += 32
    r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24; r.u32()
    M0 = r.o
    frames, cc, dinfo, after = ap.try_stream(b, M0)
    names, nodes = read_tables(b, after)

    # 每根曲线的稀疏关键点
    curves = {}
    for t, keys in frames:
        for idx, coeff in keys:
            curves.setdefault(idx, []).append((t, coeff[3]))
    for idx in curves:
        curves[idx].sort(key=lambda x: x[0])

    tracks = []
    nrot = 0
    for i, node in enumerate(nodes):
        if 4 * i + 4 > cc:
            break
        q4 = [np.array(curves.get(4 * i + k, [])) for k in range(4)]
        # 旋转块判定：4 个分量在起始帧都要有值，且合成模长≈1
        if any(len(q) == 0 for q in q4):
            break
        t0 = [q[0] for q in q4]
        v0 = np.array([q[0][1] for q in q4])
        if abs(np.linalg.norm(v0) - 1) > 0.02:
            break
        nrot += 1
        # 四分量共用同一时间轴（缺失的按最近值补）
        ts = sorted(set().union(*[set(q[:, 0].tolist()) for q in q4 if len(q)]))
        ts = [t for t in ts if t > -1e30]
        if not ts:
            continue
        vals = np.zeros((len(ts), 4))
        for k, q in enumerate(q4):
            if len(q) == 0:
                continue
            kt, kv = q[:, 0], q[:, 1]
            vals[:, k] = np.interp(ts, kt, kv)
        n = np.linalg.norm(vals, axis=1, keepdims=True)
        n[n < 1e-9] = 1.0
        vals = vals / n
        for k in range(1, len(vals)):          # 符号连续，避免四元数翻转
            if np.dot(vals[k], vals[k - 1]) < 0:
                vals[k] = -vals[k]
        nm = names[node] if 0 <= node < len(names) else '?'
        tracks.append({'name': nm.split('/')[-1], 'attr': 'rotation',
                       'times': [float(t) for t in ts], 'values': vals})

    return {'name': name, 'rate': rate, 'tracks': tracks, 'rot_bindings': nrot,
            'total_bindings': len(nodes), 'cc': cc, 'paths': len(names)}


# ---------------------------------------------------------------- 写 GLB ---
def inject_glb(model_path, clip, out_path, prefix='CMP_'):
    sys.path.insert(0, HERE)
    from retarget_anim import read_glb, write_glb, Bin
    js, bn = read_glb(model_path)
    name2node = {}
    for i, n in enumerate(js['nodes']):
        nm = n.get('name')
        if nm and nm not in name2node:
            name2node[nm] = i

    B = Bin(js, bn)
    chans, sams = [], []
    hit = miss = 0
    for tr in clip['tracks']:
        ni = name2node.get(tr['name'])
        if ni is None:
            miss += 1
            continue
        hit += 1
        t = np.asarray(tr['times'], dtype=np.float64)
        v = np.asarray(tr['values'], dtype=np.float64)
        # Unity 局部四元数 -> 本导出器约定（X 镜像）：(x, -y, -z, w)
        v = np.stack([v[:, 0], -v[:, 1], -v[:, 2], v[:, 3]], 1)
        ti = B.push(np.ascontiguousarray(t, dtype=np.float32), 5126, 'SCALAR', len(t), True)
        vi = B.push(np.ascontiguousarray(v, dtype=np.float32), 5126, 'VEC4', len(v))
        sams.append({'input': ti, 'output': vi})
        chans.append({'sampler': len(sams) - 1,
                      'target': {'node': ni, 'path': 'rotation'}})
    if not chans:
        raise SystemExit('没有任何通道命中目标骨架')
    js.setdefault('animations', []).append(
        {'name': prefix + clip['name'], 'samplers': sams, 'channels': chans})
    js['buffers'][0]['byteLength'] = len(bn)
    write_glb(out_path, js, bn)
    print('注入 %s：通道 %d（骨名未命中 %d）→ %s' % (clip['name'], hit, miss, out_path))


def main():
    a = argparse.ArgumentParser()
    a.add_argument('clip')
    a.add_argument('--json', default=None)
    a.add_argument('--glb', default=None)
    a.add_argument('--out', default=None)
    args = a.parse_args()

    c = decode(args.clip)
    print('片段 %s  旋转绑定 %d / 总绑定 %d  曲线 %d  路径 %d'
          % (c['name'], c['rot_bindings'], c['total_bindings'], c['cc'], c['paths']))
    for t in c['tracks'][:8]:
        print('   %-34s keys=%3d  t=[%.2f..%.2f]'
              % (t['name'][:34], len(t['times']), min(t['times']), max(t['times'])))
    if args.json:
        json.dump({'name': c['name'], 'rate': c['rate'],
                   'tracks': [{'name': t['name'], 'times': t['times'],
                               'values': np.asarray(t['values']).tolist()}
                              for t in c['tracks']]},
                  open(args.json, 'w', encoding='utf-8'), ensure_ascii=False)
        print('轨道 →', args.json)
    if args.glb:
        inject_glb(args.glb, c, args.out or args.glb.replace('.glb', '_anim.glb'))


if __name__ == '__main__':
    main()
