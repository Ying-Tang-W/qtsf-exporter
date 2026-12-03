# -*- coding: utf-8 -*-
"""QTS 容器能力集合（移植自 HOK-BetaStudio 的 reader，Python 实现）。

包含三块，都是我们原来的工具缺的：
  1. 多卷读取   —— 一个包可以有 <名>_0.db / _1.db / _2.db…，是**同一条数据流的续块**
  2. 校验清单   —— 包内有一份 4 行文本 `名字 0xCRC32`，用来认出系统库（ResEntriesDB 等）
  3. 按 CRC 取条目 —— 拿清单里的 CRC 精确取出对应条目，只解一个，不必整包解

用法：
    python qts_container.py --package ../db库/1              # 看包结构
    python qts_container.py --package ../db库/0 --manifest    # 打印校验清单
    python qts_container.py --package ../db库/0 --find 42BCA8C1 --out x.bin
"""
import argparse
import glob
import os
import re
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), '解包工具'))

MANIFEST_NAMES = ('TTre.db', 'ResEntriesDB.db', 'ResScriptDependenciesDB.db', 'BlobDB.db')
KV_SIGNATURE = bytes([1, 0, 0, 2, 1, 2, 3, 4])


# --------------------------------------------------------------- 多卷 ------
def list_volumes(pkg_dir, stem=None):
    """列出包的所有数据卷，按卷号排序（_0, _1, _2…）。"""
    if stem is None:
        idx = [f for f in os.listdir(pkg_dir)
               if f.endswith('.db') and not re.search(r'_\d+\.db$', f)]
        if not idx:
            return []
        stem = idx[0][:-3]
    vols = []
    for f in os.listdir(pkg_dir):
        m = re.fullmatch(re.escape(stem) + r'_(\d+)\.db', f)
        if m:
            vols.append((int(m.group(1)), os.path.join(pkg_dir, f)))
    return [p for _, p in sorted(vols)]


def read_volumes(paths):
    """把多个卷拼成一条逻辑数据流（与游戏读取方式一致）。"""
    if not paths:
        return b''
    if len(paths) == 1:
        with open(paths[0], 'rb') as f:
            return f.read()
    parts = []
    for p in paths:
        with open(p, 'rb') as f:
            parts.append(f.read())
    return b''.join(parts)


# --------------------------------------------------------------- 清单 ------
_HEX = re.compile(rb'^[0-9A-Fa-f]{8}$')


def parse_manifest(data):
    """解析校验清单：4 行 `名字 0xCRC32`。返回 {名字: crc(int)} 或 None。"""
    if not data or len(data) > 16384:
        return None
    if any(b > 127 for b in data):
        return None
    text = data.decode('ascii', 'replace').replace('\r\n', '\n')
    if text.endswith('\n'):
        text = text[:-1]
    lines = text.split('\n')
    if len(lines) != 4:
        return None
    out = {}
    for line in lines:
        sp = line.find(' ')
        if sp < 1 or len(line) != sp + 11 or line[sp + 1:sp + 3] != '0x':
            return None
        name, hexpart = line[:sp], line[sp + 3:]
        if name not in MANIFEST_NAMES:
            return None
        if not _HEX.match(hexpart.encode()):
            return None
        if name in out:
            return None
        out[name] = int(hexpart, 16)
    return out


def find_manifest(buf, limit=4 << 20):
    """在数据卷里找清单（体积小，通常在前几 MB 或末尾附近，这里全扫）。"""
    for name in MANIFEST_NAMES:
        i = buf.find(name.encode())
        while i >= 0:
            start = buf.rfind(b'TTre.db', max(0, i - 2048), i + 8)
            if start < 0:
                start = i
            seg = buf[start:start + 512]
            end = seg.find(b'\x00')
            if end > 0:
                m = parse_manifest(seg[:end])
                if m:
                    return m
            i = buf.find(name.encode(), i + 1)
    return None


# ----------------------------------------------------------- 记录 / 解码 ---
def find_chain_start(buf, min_chain=2):
    """记录链起点：u32 自址且能延续。移植自既有实现，保持行为一致。"""
    best, best_n = 0x30, 0
    p, n = 0, len(buf)
    while p + 32 <= n:
        if struct.unpack_from('<I', buf, p)[0] == p:
            q, cnt = p, 0
            while q + 32 <= n and struct.unpack_from('<I', buf, q)[0] == q:
                t = struct.unpack_from('<I', buf, q + 8)[0]
                if t < 36 or q + t > n:
                    break
                q += t
                cnt += 1
                if cnt > best_n:
                    best, best_n = p, cnt
            p += 4
        else:
            p += 4
    if best_n < min_chain:
        return None, 0
    return best, best_n


def walk(buf, start):
    recs, p, n = [], start, len(buf)
    while p + 32 <= n and buf[p:p + 4] == struct.pack('<I', p):
        t = struct.unpack_from('<I', buf, p + 8)[0]
        if t < 36 or p + t > n:
            break
        recs.append({'off': p, 'total': t,
                     'plen': struct.unpack_from('<I', buf, p + 0x18)[0],
                     'usize': struct.unpack_from('<I', buf, p + 0x1C)[0]})
        p += t
    return recs


def _decode_impl(buf, r):
    import runme
    return runme.decode(buf, r)


def iter_records(buf, max_candidates=200000):
    """枚举所有自址记录（可能有多条链）。"""
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None:
        n = len(buf) // 4
        arr = np.frombuffer(buf[:n * 4], dtype='<u4')
        idx = np.arange(n, dtype=np.uint32) * np.uint32(4)
        cands = np.nonzero(arr == idx)[0]
    else:
        cands = [i for i in range(len(buf) // 4) if i * 4 + 4 <= len(buf)]
    seen = set()
    for c in cands[:max_candidates]:
        off = int(c) * 4
        for r in walk(buf, off):
            if r['off'] in seen:
                continue
            seen.add(r['off'])
            yield r


def crc32_of(data):
    return zlib.crc32(data) & 0xFFFFFFFF


# ------------------------------------------------------------------ CLI ----
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--package', required=True, help='包含 <名>.db 与 <名>_N.db 的目录')
    ap.add_argument('--manifest', action='store_true')
    ap.add_argument('--find', default=None, help='按 CRC(hex) 找条目')
    ap.add_argument('--out', default=None)
    a = ap.parse_args()

    vols = list_volumes(a.package)
    if not vols:
        print('未找到数据卷')
        return 1
    sizes = [os.path.getsize(v) for v in vols]
    print('数据卷 %d 个: %s' % (len(vols), [os.path.basename(v) for v in vols]))
    print('  合计 %.1f MB' % (sum(sizes) / 2 ** 20))
    buf = read_volumes(vols)

    if a.manifest:
        m = find_manifest(buf)
        print('校验清单:', m if m else '未找到')
        return 0

    if a.find:
        want = int(a.find, 16)
        ok = 0
        for r in iter_records(buf):
            d = _decode_impl(buf, r)
            if d is None:
                continue
            ok += 1
            if crc32_of(d) == want:
                print('★ 命中 off=%d size=%d' % (r['off'], len(d)))
                if a.out:
                    open(a.out, 'wb').write(d)
                    print('→', a.out)
                return 0
        print('未命中（解码 %d 条记录）' % ok)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
