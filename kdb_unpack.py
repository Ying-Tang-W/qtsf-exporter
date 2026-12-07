# -*- coding: utf-8 -*-
"""kdb_unpack.py —— 用节点表重建 SerializedFile（替代「自址链累加到 fileSize」那套拼法）

与 `runme.export_all` / `batch_unpack.dump_sizes` 的区别：

  旧：从数据卷里找一条自址记录链 → 逐条解压 → 按 `is_sf_blob` 判头 → 累加长度直到
      等于文件头里的 fileSize。**依赖「记录连续且首尾相接」，链断即停。**

  新：走元数据卷的 B+ 树拿 FileNode（文件级真值：hash / size / 分块表）→ 走数据卷
      拿候选页 → 按 (block,page) 定页（重复身份挑 declaredSize == 期望长度那份）→
      按页拼出每个文件的完整字节。**不依赖记录是否连续，也不怕垃圾数据页。**

实测差距（同一批包，只数「头是 SerializedFile」的节点）：

    包            新    旧    差
    3200015213   207   205    +2
    3200015703   182   180    +2
    3200019907   120   118    +2
    3200052308   112   110    +2
    3200018007   189   103   +86     ← 哪吒混装包，旧路径丢了近一半

产物格式与旧路径完全一致（`<out>/rebuild/SF_%03d_%d.bin` + `.done`），
所以 `extract_anims.py` / `make_hero.py` 不用改一行。

用法：
  python kdb_unpack.py --pkg <包目录> --out <输出目录>
  python kdb_unpack.py --src <db库> --out <输出根> --only 3200018007
  python kdb_unpack.py --pkg <包目录> --out <输出目录> --legacy   # 对照旧路径
"""
import os
import re
import sys
import json
import time
import argparse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import kdb_nodes as KN
from kdb_scan import KdbError

SF_VER = re.compile(rb'\d+\.\d+\.\d+[fabcp]\d+')


def is_sf(blob):
    """SerializedFile 的判据：0x30 处是 Unity 版本串（与 runme.is_sf_blob 同口径）。"""
    return bool(blob) and len(blob) > 0x40 and bool(SF_VER.match(blob[0x30:0x40]))


def sf_declared_size(blob):
    """SerializedFile 头 0x18 处是大端 fileSize（Unity 的 SerializedFileHeader 约定）。"""
    try:
        import struct
        return struct.unpack_from('>q', blob, 0x18)[0]
    except Exception:
        return 0


def unpack_pkg(pkg_dir, out_dir, legacy=False, verbose=True, force=False):
    """解一只包。返回统计 dict（同时写进 <out>/rebuild/_kdb_unpack.json）。"""
    pkg_dir = os.path.abspath(pkg_dir)
    pkg = os.path.basename(pkg_dir.rstrip('\\/'))
    rb = os.path.join(out_dir, pkg, 'rebuild')
    os.makedirs(rb, exist_ok=True)
    t0 = time.time()
    rep = {'pkg': pkg, 'mode': 'legacy' if legacy else 'kdb', 'sb': rb}

    if legacy:
        import runme as R
        mp, dps = KN.package_volumes(pkg_dir)
        dat = b'' if mp is None else b''.join(open(p, 'rb').read() for p in dps)
        try:
            start, _ = R.find_chain_start(dat)
        except RuntimeError:
            start, _ = R.find_chain_start(dat, 2)
        recs = R.walk(dat, start)
        dec = [R.decode(dat, r) for r in recs]
        blobs = []
        i = 0
        while i < len(recs):
            d = dec[i]
            if R.is_sf_blob(d):
                fsz = R.sf_file_size(d)
                if 0 < fsz < 300_000_000:
                    j, tot = i, 0
                    while j < len(recs) and tot < fsz and dec[j] is not None:
                        tot += len(dec[j])
                        j += 1
                        if tot >= fsz:
                            break
                    if tot == fsz:
                        blobs.append(b''.join(dec[i:j]))
                        i = j
                        continue
            i += 1
        rep['records'] = len(recs)
        rep['decoded'] = sum(1 for d in dec if d is not None)
    else:
        t = KN.build_node_table(pkg_dir, verbose=False)
        rep['stat'] = dict(t.stat)
        rep['dup_samples'] = t.dup_samples[:8]
        rep['notes'] = t.notes[:8]
        blobs = []
        skipped_bad = 0
        for node in t.iter_files():
            if node.asm_bad and not force:
                skipped_bad += 1
                continue
            data = t.read_node(node, force=force)
            if not data:
                continue
            if not is_sf(data):
                continue                     # 非 SF 节点（贴图/配置/裸块）本次不落
            dsz = sf_declared_size(data)
            if dsz and dsz != len(data):
                # 节点字节长度与 SF 头声明不符：记账但不拦（asm_bad 才是硬拦截）
                rep.setdefault('sf_size_mismatch', []).append(
                    {'key': '0x%016X' % node.key, 'have': len(data), 'want': dsz})
            blobs.append(data)
        rep['skipped_asm_bad'] = skipped_bad

    for k, blob in enumerate(blobs):
        p = os.path.join(rb, 'SF_%03d_%d.bin' % (k, len(blob)))
        with open(p, 'wb') as f:
            f.write(blob)
    rep['sf'] = len(blobs)
    rep['bytes'] = sum(len(b) for b in blobs)
    rep['sec'] = round(time.time() - t0, 2)
    with open(os.path.join(rb, '_kdb_unpack.json'), 'w', encoding='utf-8') as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    if verbose:
        extra = ''
        if rep.get('stat'):
            s = rep['stat']
            extra = '  节点=%d 页=%d dup组=%d 挑不到=%d asm_bad=%d' % (
                s.get('nodes', 0), s.get('cand_records', 0), s.get('dup_groups', 0),
                s.get('dup_no_expect', 0), s.get('asm_bad', 0))
        print('[%s] %-14s SF=%-4d %6.1fMB %5.2fs%s'
              % (rep['mode'], pkg, rep['sf'], rep['bytes'] / 1048576.0, rep['sec'], extra))
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pkg', default=None, help='单个包目录')
    ap.add_argument('--src', default=None, help='db 库根（下面每个子目录是一只包）')
    ap.add_argument('--out', required=True, help='输出根目录（产物落 <out>/<包号>/rebuild/）')
    ap.add_argument('--only', default='', help='逗号分隔的包号白名单')
    ap.add_argument('--legacy', action='store_true', help='用旧的「自址链」路径（对照用）')
    ap.add_argument('--force', action='store_true', help='强制解 asm_bad 节点（默认跳过）')
    ap.add_argument('--resume', action='store_true', help='已有 .done 的包跳过')
    a = ap.parse_args()

    only = set(x.strip() for x in a.only.split(',') if x.strip())
    if a.pkg:
        pkgs = [a.pkg]
    elif a.src:
        pkgs = [os.path.join(a.src, d) for d in sorted(os.listdir(a.src))
                if os.path.isdir(os.path.join(a.src, d))
                and (not only or d in only)]
    else:
        raise SystemExit('需要 --pkg 或 --src')

    rep = []
    for p in pkgs:
        done = os.path.join(a.out, os.path.basename(p.rstrip('\\/')), '.done')
        if a.resume and os.path.exists(done):
            continue
        try:
            r = unpack_pkg(p, a.out, legacy=a.legacy, force=a.force)
            if r.get('sf'):
                with open(done, 'w') as f:
                    f.write(str(int(time.time())))
        except KdbError as e:
            r = {'pkg': os.path.basename(p), 'err': str(e)}
            print('  ! %s: %s' % (os.path.basename(p), e))
        except Exception as e:
            r = {'pkg': os.path.basename(p), 'err': '%s: %s' % (type(e).__name__, e)}
            print('  ! %s: %s' % (os.path.basename(p), e))
        rep.append(r)

    dst = os.path.join(a.out, '_kdb_unpack_%s.json' % ('legacy' if a.legacy else 'all'))
    with open(dst, 'w', encoding='utf-8') as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    print('报告 → %s' % dst)


if __name__ == '__main__':
    main()
