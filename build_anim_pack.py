# -*- coding: utf-8 -*-
"""build_anim_pack.py —— 把一个资源包里所有可解动画一次性注入模型，出成品 GLB

用法：
  python build_anim_pack.py --anims <动画目录> --glb <模型.glb> --out <成品.glb>
"""
import os, sys, glob, argparse
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import decode_stream as ds
from retarget_anim import read_glb, write_glb, Bin


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--anims', required=True)
    a.add_argument('--glb', required=True)
    a.add_argument('--out', required=True)
    a.add_argument('--min-rot', type=int, default=8)
    args = a.parse_args()

    js, bn = read_glb(args.glb)
    n2i = {}
    for i, nd in enumerate(js['nodes']):
        nm = nd.get('name')
        if nm and nm not in n2i:
            n2i[nm] = i
    B = Bin(js, bn)
    js.setdefault('animations', [])

    files = sorted(glob.glob(os.path.join(args.anims, '*.bin')))
    ok, bad = [], []
    for fp in files:
        try:
            c = ds.load_clip(fp)
        except Exception as e:
            bad.append((os.path.basename(fp), str(e)[:28]))
            continue
        if c['nrot'] < args.min_rot:
            bad.append((c['name'], '旋转绑定仅 %d' % c['nrot']))
            continue
        tr = ds.sample_rotations(c)
        chans, sams, miss = [], [], 0
        for t in tr:
            ni = n2i.get(t['name'])
            if ni is None:
                miss += 1
                continue
            tt = np.ascontiguousarray(t['times'], np.float32)
            v = np.ascontiguousarray(t['quats'], np.float64)
            v = np.stack([v[:, 0], -v[:, 1], -v[:, 2], v[:, 3]], 1)
            ti = B.push(tt, 5126, 'SCALAR', len(tt), True)
            vi = B.push(np.ascontiguousarray(v, np.float32), 5126, 'VEC4', len(v))
            sams.append({'input': ti, 'output': vi})
            chans.append({'sampler': len(sams) - 1,
                          'target': {'node': ni, 'path': 'rotation'}})
        if not chans:
            bad.append((c['name'], '骨架内 0 命中'))
            continue
        js['animations'].append({'name': c['name'], 'samplers': sams, 'channels': chans})
        ok.append((c['name'], len(chans), round(c['stop'], 2)))

    js['buffers'][0]['byteLength'] = len(bn)
    write_glb(args.out, js, bn)
    print('%-30s %-8s %s' % ('动画', '通道', '时长'))
    for n, k, d in ok:
        print('  %-28s %-8d %.2fs' % (n[:28], k, d))
    print('\n%d 段动画 -> %s' % (len(ok), args.out))
    if bad:
        print('跳过 %d 个：' % len(bad))
        for n, r in bad[:14]:
            print('   %-32s %s' % (n[:32], r))


if __name__ == '__main__':
    main()
