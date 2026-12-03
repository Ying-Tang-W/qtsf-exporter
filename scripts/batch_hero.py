# -*- coding: utf-8 -*-
"""batch_hero.py —— 批量：解包 → 抽动画 → 出 GLB。失败即跳过并记账。

用法：
    python batch_hero.py                 # 跑默认小包
    python batch_hero.py 3200019907 ...  # 指定包号

目录约定见 paths.py；产物落在 <HOK_OUT>/<包号>/。
"""
import os
import sys
import json
import glob
import subprocess
import time

from paths import GEN, DB, OUT, bootstrap

bootstrap()
import batch_unpack as BU

PKGS = sys.argv[1:] or ['3200015501', '3200016904', '3200011402', '3200050401',
                        '3200014906', '3200050808']


def unpack(pkg):
    """复用 batch_unpack 的容器解码，只落 SerializedFile。

    注意 unpack_one 会把 out_dir 再套一层 <pkg>/rebuild/，所以解完要按
    「SF 最多的目录」反查，不能假定路径。
    """
    base = os.path.join(OUT, pkg)
    dst = os.path.join(base, 'rebuild')
    if len(glob.glob(os.path.join(base, '**', 'SF_*.bin'), recursive=True)) > 20:
        return _sf_dir(base), 'skip'
    os.makedirs(dst, exist_ok=True)
    BU.unpack_one(os.path.join(DB, pkg), dst)
    return _sf_dir(base), 'ok'


def _sf_dir(base):
    best, bd = -1, base
    for root, dirs, files in os.walk(base):
        n = sum(1 for f in files if f.startswith('SF_') and f.endswith('.bin'))
        if n > best:
            best, bd = n, root
    return bd


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding='utf-8', errors='replace')
    return p.returncode, (p.stdout or '') + (p.stderr or '')


def main():
    rep = []
    for pkg in PKGS:
        t0 = time.time()
        row = {'pkg': pkg}
        try:
            rb, st = unpack(pkg)
            row['unpack'] = st
            n = len(glob.glob(os.path.join(rb, 'SF_*.bin')))
            row['sf'] = n
            if n < 10:
                row['error'] = 'SF 太少'
                rep.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                continue

            anim = os.path.join(OUT, pkg, 'anims')
            rc, out = run([sys.executable, os.path.join(GEN, 'extract_anims.py'), rb, anim])
            row['anims'] = len(glob.glob(os.path.join(anim, '*.anim.bin')))

            glb = os.path.join(OUT, pkg, 'V5_%s.glb' % pkg)
            rc, out = run([sys.executable, os.path.join(GEN, 'make_hero.py'),
                           '--pack', rb, '--anims', anim, '--out', glb, '--skip-scene'])
            row['rc'] = rc
            if os.path.exists(glb):
                row['glb_mb'] = round(os.path.getsize(glb) / 1e6, 2)
            if 'Traceback' in out:
                row['error'] = out.strip().splitlines()[-1][:100]
        except Exception as e:
            row['error'] = str(e)[:120]
        row['s'] = round(time.time() - t0, 1)
        rep.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)

    os.makedirs(OUT, exist_ok=True)
    json.dump(rep, open(os.path.join(OUT, '_report.json'), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
