# -*- coding: utf-8 -*-
"""batch_tex.py —— 批量为已导出的 GLB 补贴图：Worker 导出 → 名字绑定 → V5W_*.glb

前提：<HOK_OUT>/<包号>/V5_<包号>.glb 已由 batch_hero.py 生成，
      且 <HOK_DB>/<包号>/ 下有 <包号>.db 与 <包号>_0.db 这对原包。

用法：
    python batch_tex.py                  # 扫 <HOK_OUT> 下全部包
    python batch_tex.py 3200019907 ...   # 指定包号
"""
import os
import sys
import glob
import json
import subprocess
import time

from paths import GEN, DB, OUT, CACHE, need, WORKER

PY = sys.executable


def run(cmd, timeout=900):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=timeout)
    return p.returncode, (p.stdout or '') + (p.stderr or '')


def one(pkg):
    row = {'pkg': pkg}
    glb = os.path.join(OUT, pkg, 'V5_%s.glb' % pkg)
    if not os.path.exists(glb):
        row['skip'] = 'no glb'
        return row
    d1 = os.path.join(DB, pkg, '%s.db' % pkg)
    d2 = os.path.join(DB, pkg, '%s_0.db' % pkg)
    if not (os.path.exists(d1) and os.path.exists(d2)):
        row['skip'] = 'no db pair'
        return row

    tex = os.path.join(OUT, pkg, 'TEXW')
    if len(glob.glob(os.path.join(tex, '*', '*.png'))) < 5:
        need(WORKER, 'Hok.Worker.exe')
        rc, out = run([PY, os.path.join(GEN, 'worker_tex.py'), d1, d2,
                       '--out', tex, '--cache', os.path.join(CACHE, pkg)])
        row['tex_rc'] = rc
        m = [l for l in out.splitlines() if '导出成功' in l]
        row['tex'] = m[-1] if m else (out.strip().splitlines()[-1][:80] if out.strip() else '')
        if rc != 0:
            row['error'] = 'worker fail'
            return row

    out_glb = os.path.join(OUT, pkg, 'V5W_%s.glb' % pkg)
    cmd = [PY, os.path.join(GEN, 'bind_tex.py'), '--glb', glb, '--tex', tex,
           '--out', out_glb, '--report', os.path.join(OUT, pkg, 'bind_report.json')]
    al = os.path.join(OUT, pkg, 'alias.json')
    if os.path.exists(al):
        # 手工别名必须带进去，否则每次重跑都会被打回自动匹配（踩过一次）
        cmd += ['--alias', al]
        row['alias'] = True
    rc, out = run(cmd)
    row['bind_rc'] = rc
    m = [l for l in out.splitlines() if '贴图绑定' in l]
    row['bind'] = m[-1].split('  ')[0] if m else ''
    if os.path.exists(out_glb):
        row['mb'] = round(os.path.getsize(out_glb) / 1e6, 2)
    if rc != 0:
        row['error'] = out.strip().splitlines()[-1][:100]
    return row


def main():
    pkgs = sys.argv[1:] or sorted(os.path.basename(p)
                                  for p in glob.glob(os.path.join(OUT, '*'))
                                  if os.path.isdir(p))
    rep = []
    for p in pkgs:
        t0 = time.time()
        try:
            r = one(p)
        except Exception as e:
            r = {'pkg': p, 'error': str(e)[:120]}
        r['s'] = round(time.time() - t0, 1)
        rep.append(r)
        print(json.dumps(r, ensure_ascii=False), flush=True)

    # 单包重跑不要覆盖全量报告：带包号时写独立文件
    if len(sys.argv) > 1:
        dst = os.path.join(OUT, '_tex_report_%s.json' % '_'.join(sys.argv[1:3]))
    else:
        dst = os.path.join(OUT, '_tex_report.json')
    os.makedirs(OUT, exist_ok=True)
    json.dump(rep, open(dst, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('报告 → %s' % dst)


if __name__ == '__main__':
    main()
