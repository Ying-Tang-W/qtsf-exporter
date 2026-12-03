# -*- coding: utf-8 -*-
"""扫描一个 rebuild 目录里的全部 AnimationClip，统计哪些能按「未压缩」解析"""
import os, sys, collections
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import t_sf
from g_anim_v4 import parse_clip


def main(rd):
    files = sorted(f for f in os.listdir(rd) if f.endswith('.bin'))
    ok, bad = [], []
    for i, f in enumerate(files):
        try:
            sf = t_sf.load(os.path.join(rd, f))
        except Exception:
            continue
        for pid, o in sf.objects.items():
            if o.class_id != 74:
                continue
            try:
                buf = o.get_raw_data()
                L = int.from_bytes(buf[:4], 'little')
                nm = buf[4:4 + L].decode('utf-8', 'replace')
            except Exception:
                continue
            try:
                c = parse_clip(buf)
                ok.append((nm, len(c['tracks'])))
            except Exception:
                bad.append(nm)
        if (i + 1) % 300 == 0:
            print('  ...%d/%d  SF' % (i + 1, len(files)), flush=True)
    print('SF %d 个；可解析 %d 段，失败 %d 段' % (len(files), len(ok), len(bad)))
    for nm, t in sorted(ok, key=lambda x: -x[1])[:20]:
        print('  OK  %-44s tracks=%4d' % (nm[:44], t))
    cnt = collections.Counter(nm.split('_')[0] for nm in bad)
    print('失败片段名前缀 top:', cnt.most_common(6))


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except Exception:
        import traceback
        traceback.print_exc()
