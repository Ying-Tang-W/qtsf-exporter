# -*- coding: utf-8 -*-
"""extract_anims.py —— 从已解包的 SF 目录里抽出全部 AnimationClip(class 74)

用法：
  python extract_anims.py <rebuild目录> <输出anims目录>

产出：<输出目录>/<SF名>_<pid低32位hex>.anim.bin  +  _index.json
build_glb.py 的 --anims 就吃这个目录。
"""
import os, sys, json

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import t_sf


def clip_name(buf):
    try:
        n = int.from_bytes(buf[0:4], 'little', signed=True)
        return buf[4:4 + n].decode('utf-8', 'replace')
    except Exception:
        return 'unknown'


def main():
    if len(sys.argv) < 3:
        raise SystemExit('用法: python extract_anims.py <rebuild目录> <输出anims目录>')
    rd, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)

    index = []
    nsf = 0
    import glob as _glob
    _files = sorted(_glob.glob(os.path.join(rd, '**', 'SF_*.bin'), recursive=True)) \
        or sorted(_glob.glob(os.path.join(rd, 'SF_*.bin')))
    for _fp in _files:
        fn = os.path.basename(_fp)
        try:
            sf = t_sf.load(_fp)
        except Exception:
            continue
        nsf += 1
        for pid, o in sf.objects.items():
            if o.class_id != 74:
                continue
            try:
                buf = o.get_raw_data()
            except Exception:
                continue
            name = clip_name(buf)
            tag = '%s_%x' % (os.path.splitext(fn)[0], pid & 0xFFFFFFFF)
            fp = os.path.join(out, tag + '.anim.bin')
            if not os.path.exists(fp):
                open(fp, 'wb').write(buf)
            index.append({'file': fn, 'pid': pid, 'name': name, 'size': len(buf)})
    json.dump(index, open(os.path.join(out, '_index.json'), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    print('SF %d，动画片段 %d → %s' % (nsf, len(index), out))
    for x in index[:20]:
        print('  %-46s %8d B' % (x['name'], x['size']))


if __name__ == '__main__':
    main()
