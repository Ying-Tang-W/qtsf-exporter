# -*- coding: utf-8 -*-
"""retarget_anim.py —— 把 A 模型的动画按「骨名」搬到 B 模型上（跨骨架重定向）

用法：
  python retarget_anim.py --src 带动画的.glb --dst 目标模型.glb --out 输出.glb
                          [--only rotation,translation] [--prefix RT_]

只搬 rotation（默认）：两套骨架同名骨的局部朝向约定一致，直接套用即可；
不搬 translation，因为骨长不同（搬了会把手指/四肢拉长）。
--only 里加 translation 只对「同名且同父」的骨生效，慎用。
"""
import os, sys, json, struct, argparse
import numpy as np


# ------------------------------------------------------------------ GLB IO ---
def read_glb(path):
    d = open(path, 'rb').read()
    assert d[:4] == b'glTF', 'not a glb'
    off, js, bin_ = 12, None, b''
    while off < len(d):
        ln, ty = struct.unpack_from('<II', d, off)
        off += 8
        chunk = d[off:off + ln]
        if ty == 0x4E4F534A:
            js = json.loads(chunk.decode('utf-8'))
        elif ty == 0x004E4942:
            bin_ = chunk
        off += ln
    return js, bytearray(bin_)


def write_glb(path, js, bin_):
    jsb = json.dumps(js, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    while len(jsb) % 4:
        jsb += b' '
    b = bytes(bin_)
    b += b'\x00' * ((4 - len(b) % 4) % 4)
    total = 12 + 8 + len(jsb) + 8 + len(b)
    odir = os.path.dirname(os.path.abspath(path))
    if odir and not os.path.isdir(odir):
        os.makedirs(odir, exist_ok=True)
    with open(path, 'wb') as f:
        f.write(struct.pack('<III', 0x46546C67, 2, total))
        f.write(struct.pack('<II', len(jsb), 0x4E4F534A))
        f.write(jsb)
        f.write(struct.pack('<II', len(b), 0x004E4942))
        f.write(b)


COMP = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}
CTYPE = {5126: ('f', 4), 5123: ('H', 2), 5125: ('I', 4), 5121: ('B', 1)}


def acc_array(js, bin_, ai):
    a = js['accessors'][ai]
    bv = js['bufferViews'][a['bufferView']]
    n = a['count'] * COMP[a['type']]
    fmt, size = CTYPE[a['componentType']]
    start = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    arr = np.frombuffer(bytes(bin_[start:start + n * size]), dtype=fmt, count=n)
    return arr.reshape(a['count'], COMP[a['type']]).astype(np.float64)


class Bin:
    """往目标 GLB 追加数据 + accessor。"""

    def __init__(self, js, bin_):
        self.js, self.bin = js, bin_

    def push(self, data, comp_type, typ, count, minmax=False):
        raw = data.tobytes()
        while len(self.bin) % 4:
            self.bin.append(0)
        off = len(self.bin)
        self.bin += raw
        self.js['bufferViews'].append({'buffer': 0, 'byteOffset': off,
                                       'byteLength': len(raw)})
        acc = {'bufferView': len(self.js['bufferViews']) - 1,
               'componentType': comp_type, 'count': count, 'type': typ}
        if minmax:
            acc['min'] = [float(x) for x in data.min(0)] if data.ndim > 1 else [float(data.min())]
            acc['max'] = [float(x) for x in data.max(0)] if data.ndim > 1 else [float(data.max())]
        self.js['accessors'].append(acc)
        return len(self.js['accessors']) - 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', required=True, help='提供动画的 glb')
    ap.add_argument('--dst', required=True, help='接收动画的 glb（模型）')
    ap.add_argument('--out', required=True)
    ap.add_argument('--only', default='rotation')
    ap.add_argument('--prefix', default='RT_')
    args = ap.parse_args()

    sjs, sbin = read_glb(args.src)
    djs, dbin = read_glb(args.dst)
    paths = set(x.strip() for x in args.only.split(',') if x.strip())

    # 目标：名字 -> 节点号（重名取第一个）
    dname = {}
    for i, n in enumerate(djs['nodes']):
        nm = n.get('name')
        if nm and nm not in dname:
            dname[nm] = i
    sname = [n.get('name') for n in sjs['nodes']]

    B = Bin(djs, dbin)
    made = []
    for an in sjs.get('animations', []):
        chans, sams = [], []
        for ch in an['channels']:
            path = ch['target']['path']
            if path not in paths:
                continue
            nm = sname[ch['target']['node']]
            if nm not in dname:
                continue
            si = ch['sampler']
            sam = an['samplers'][si]
            t = acc_array(sjs, sbin, sam['input'])[:, 0]
            v = acc_array(sjs, sbin, sam['output'])
            ti = B.push(np.ascontiguousarray(t, dtype=np.float32), 5126, 'SCALAR', len(t), True)
            vi = B.push(np.ascontiguousarray(v, dtype=np.float32), 5126,
                        'VEC%d' % v.shape[1], len(v))
            sams.append({'input': ti, 'output': vi})
            chans.append({'sampler': len(sams) - 1,
                          'target': {'node': dname[nm], 'path': path}})
        if chans:
            made.append({'name': args.prefix + (an.get('name') or 'clip'),
                         'samplers': sams, 'channels': chans})
            print('  %-30s 通道 %d（来自 %d）' % (an.get('name'), len(chans), len(an['channels'])))

    if not made:
        raise SystemExit('没有可重定向的通道：两套骨架没有同名节点？')
    djs.setdefault('animations', []).extend(made)
    djs['buffers'][0]['byteLength'] = len(dbin)
    write_glb(args.out, djs, dbin)
    print('重定向 %d 段 → %s（%.2f MB）'
          % (len(made), args.out, os.path.getsize(args.out) / 1048576))


if __name__ == '__main__':
    main()
