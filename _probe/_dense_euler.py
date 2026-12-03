# -*- coding: utf-8 -*-
"""临时：把 dense 段当「欧拉角增量」解一版，验证身体骨能不能动"""
import os, sys, struct, json
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap
import decode_compressed as dc
from retarget_anim import read_glb, write_glb, Bin

MODE = os.environ.get('DMODE', 'delta')
AD = os.path.join(HERE, '../提取输出/3200019907/anims')
MODEL = os.path.join(HERE, '../提取输出/3200019907/glb/19907_character.glb')


def find(name):
    for f in sorted(x for x in os.listdir(AD) if x.endswith('.anim.bin')):
        b = open(os.path.join(AD, f), 'rb').read()
        L = int.from_bytes(b[:4], 'little')
        if b[4:4 + L].decode('utf-8', 'replace') == name:
            return os.path.join(AD, f)
    return None


def euler_to_quat(e):
    """XYZ 欧拉（弧度）-> 四元数 [x,y,z,w]"""
    cx, cy, cz = np.cos(e / 2)
    sx, sy, sz = np.sin(e / 2)
    return np.array([
        sx * cy * cz + cx * sy * sz,
        cx * sy * cz - sx * cy * sz,
        cx * cy * sz + sx * sy * cz,
        cx * cy * cz - sx * sy * sz])


def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return np.array([
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz])


def main():
    path = find('Come')
    b = open(path, 'rb').read()
    nm, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    r.f32(); r.i32(); r.o += 24; r.u32(); M0 = r.o
    st = None
    for p in range(M0, min(M0 + 262144, len(b) - 64), 4):
        try:
            st = ap.try_stream(b, p)
            break
        except Exception:
            continue
    fr, cc, di, after = st
    d_fc, d_cc, d_sr, _ = di
    names, nodes = dc.read_tables(b, after)
    n = struct.unpack_from('<I', b, after)[0]
    print('cc=%d dense fc=%d cc=%d n=%d 路径=%d 组=%d' % (cc, d_fc, d_cc, n, len(names), len(nodes)))

    # dense: n 是**字节数**，每帧 807 字节 = 269 绑定 × 3 分量 × 8bit
    raw = np.frombuffer(b[after + 4:after + 4 + n], dtype=np.uint8).astype(np.float64)
    per = n // d_fc
    RNG = float(os.environ.get('DRANGE', '3.141592653589793'))
    A = (raw / 255.0 * 2 - 1) * RNG
    A = A.reshape(d_fc, per)
    d_cc = per

    js, bn = read_glb(MODEL)
    n2i = {}
    for i, nd in enumerate(js['nodes']):
        k = nd.get('name')
        if k and k not in n2i:
            n2i[k] = i

    # 时间轴：dense 从 BeginTime 开始，按 sr 采样
    times = np.arange(d_fc) / d_sr
    B = Bin(js, bn)
    chans, sams = [], []
    hit = 0
    START = 174                       # dense 覆盖的绑定起点
    for bi in range(START, min(len(nodes), START + d_cc // 3)):
        node = nodes[bi]
        if node < 0 or node >= len(names):
            continue
        bone = names[node].split('/')[-1]
        ni = n2i.get(bone)
        if ni is None:
            continue
        col = (bi - START) * 3
        Eu = A[:, col:col + 3]
        rest = np.asarray(js['nodes'][ni].get('rotation', [0, 0, 0, 1]), float)
        if MODE == 'delta':
            qs = np.stack([qmul(rest, euler_to_quat(e)) for e in Eu])
        elif MODE == 'abs':
            qs = np.stack([euler_to_quat(e) for e in Eu])
        elif MODE == 'abs_pi':
            qs = np.stack([euler_to_quat(e * np.pi) for e in Eu])
        else:
            qs = np.stack([qmul(euler_to_quat(e), rest) for e in Eu])
        for k in range(1, len(qs)):
            if np.dot(qs[k], qs[k - 1]) < 0:
                qs[k] = -qs[k]
        ti = B.push(np.ascontiguousarray(times, dtype=np.float32), 5126, 'SCALAR', len(times), True)
        vi = B.push(np.ascontiguousarray(qs, dtype=np.float32), 5126, 'VEC4', len(qs))
        sams.append({'input': ti, 'output': vi})
        chans.append({'sampler': len(sams) - 1, 'target': {'node': ni, 'path': 'rotation'}})
        hit += 1
    print('命中骨骼 %d 根' % hit)
    if not chans:
        print('无通道'); return
    js.setdefault('animations', []).append(
        {'name': 'DENSE_' + MODE, 'samplers': sams, 'channels': chans})
    js['buffers'][0]['byteLength'] = len(bn)
    out = os.path.join(HERE, '../提取输出/3200019907/glb/19907_dense_%s_%s.glb' % (MODE, os.environ.get('DRANGE','pi')[:4]))
    write_glb(out, js, bn)
    print('→', out)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
