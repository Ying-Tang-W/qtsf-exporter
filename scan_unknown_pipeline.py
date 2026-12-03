# -*- coding: utf-8 -*-
"""scan_unknown_pipeline.py —— 非标准命名包批量解包驱动

只负责调度现成的 解包工具/batch_unpack.py（容器 -> SerializedFile），
不写任何资源解析器。支持断点续跑，每批打印进度。

用法：
  python scan_unknown_pipeline.py                  # 解包全部目标包
  python scan_unknown_pipeline.py --limit 50       # 先试 50 个
  python scan_unknown_pipeline.py --min-mb 0.5     # 跳过 <0.5MB
"""
import os, sys, re, json, time, argparse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
DB = os.path.join(ROOT, 'db库')
UNPACKER = os.path.join(ROOT, '解包工具')
OUT = os.path.join(ROOT, '提取输出', '_scan_unknown')
sys.path.insert(0, UNPACKER)
import batch_unpack as B

INDEX = os.path.join(OUT, '_unpack_index.json')


def db_size(p):
    return sum(os.path.getsize(os.path.join(r, f))
               for r, ds, fs in os.walk(p) for f in fs if f.endswith('.db')) / 1048576.0


def list_targets(min_mb, max_mb):
    out = []
    for d in sorted(os.listdir(DB)):
        p = os.path.join(DB, d)
        if not os.path.isdir(p) or d.startswith('.'):
            continue
        if re.match(r'^32000\d{5}$', d):
            continue
        sz = db_size(p)
        if sz < min_mb or sz > max_mb:
            continue
        out.append((d, p, sz))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--min-mb', type=float, default=0)
    ap.add_argument('--max-mb', type=float, default=100)
    ap.add_argument('--batch', type=int, default=50)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--shard', type=int, default=0)
    ap.add_argument('--shards', type=int, default=1)
    a = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    index_path = INDEX if a.shards == 1 else os.path.join(OUT, '_unpack_index_%d.json' % a.shard)
    index = {}
    if os.path.exists(index_path):
        try:
            index = json.load(open(index_path, encoding='utf-8'))
        except Exception:
            pass

    targets = list_targets(a.min_mb, a.max_mb)
    if a.shards > 1:
        targets = targets[a.shard::a.shards]
    if a.limit:
        targets = targets[:a.limit]
    print('目标包 %d 个（%.0f~%.0f MB），已有记录 %d 个' %
          (len(targets), a.min_mb, a.max_mb, len(index)), flush=True)

    t0 = time.time()
    done = 0
    for i, (nm, p, sz) in enumerate(targets, 1):
        rb = os.path.join(OUT, nm, 'rebuild')
        if os.path.exists(os.path.join(OUT, nm, '.done')):
            done += 1
            continue
        try:
            r = B.unpack_one(p, OUT)
            if 'err' not in r:
                open(os.path.join(OUT, nm, '.done'), 'w').write(str(int(time.time())))
                r['src_mb'] = round(sz, 2)
            index[nm] = r
        except Exception as e:
            index[nm] = {'pkg': nm, 'err': repr(e)[:150], 'src_mb': round(sz, 2)}
        done += 1
        print('[%d/%d] %-20s %7.1fMB SF=%-5s %s' %
              (i, len(targets), nm, sz, index[nm].get('sf', '-'),
               index[nm].get('err', '%.1fs' % index[nm].get('sec', 0))), flush=True)
        if i % a.batch == 0:
            json.dump(index, open(index_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            print('  ---- 已处理 %d 个，累计 %.0fs ----' % (done, time.time() - t0), flush=True)

    json.dump(index, open(index_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    errs = [k for k, v in index.items() if 'err' in v]
    print('完成：%d 个包，耗时 %.0fs；失败 %d 个：%s' %
          (len(index), time.time() - t0, len(errs), errs[:20]), flush=True)


if __name__ == '__main__':
    main()
