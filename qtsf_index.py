#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
QTSF 容器解析工具（针对 3200015213.db / 3200015213_0.db 这类腾讯系 Unity 资源包）

已验证可用：
  1. 解析 *.db 索引：文件是「分页 + 链式分块」结构，每个分块 36 字节头 + 变长负载。
     - u32 self      分块自址（== 分块在文件中的偏移，可用来校验）
     - u32 0xFFFFFFFF 固定标记
     - u32 total     分块总长（92 / 104 / 156 ...）
     - u64 key       查询键（8 字节哈希）
     - u32 8         固定
     - u32 payload   负载长度 = total - 36
     负载内（以 92 字节的文件记录为例）：
       +0x08 u32 内容 ID 低 32 位
       +0x0C u32 内容 ID 高 32 位（同批记录单调递增，疑似逻辑偏移/序号）
       +0x10 u32 未压缩尺寸
       +0x18 16B MD5
       +0x30 u32 所属包 ID
       +0x34 u32 所属包偏移
  2. 从 *_0.db 数据卷里扫出 zstd 分帧（魔数 28 B5 2F FD，每帧解压固定 16384 字节）。
  3. 从数据卷里定位 Unity SerializedFile 的证据（"2022.3.5f1"、BuildTarget、资源名）。

未解出（需要继续逆向）：
  - 每个文件记录没有显式偏移字段，文件体是「自定义头 + 未公开编码」，
    所以暂时无法把 523 个条目切成独立文件。

用法：
  python qtsf_index.py <索引.db> <数据_0.db> [输出目录]
"""

import csv
import os
import struct
import sys
import zstandard


def read_header(buf):
    magic, end1, end2, filesize = struct.unpack_from("<III4s", buf, 0)
    return {"magic": magic, "file_size_field": filesize}


def parse_index(path):
    """遍历索引文件里的链式分块，返回 (文件记录列表, 其它记录列表)。"""
    b = open(path, "rb").read()
    files, others = [], []
    seen = set()
    for p in range(0, len(b) - 36, 4):
        if struct.unpack_from("<I", b, p)[0] != p:
            continue                      # 第一字段必须是自址
        if struct.unpack_from("<I", b, p + 4)[0] != 0xFFFFFFFF:
            continue                      # 第二字段固定 -1
        total = struct.unpack_from("<I", b, p + 8)[0]
        if not (36 < total <= 4096) or p + total > len(b):
            continue
        if p in seen:
            continue
        seen.add(p)
        key = struct.unpack_from("<Q", b, p + 12)[0]
        plen = struct.unpack_from("<I", b, p + 0x18)[0]
        payload = b[p + 0x1C:p + total]
        rec = {"record_off": p, "total": total, "key": key, "payload_len": plen}

        if total > 104:
            # 包描述记录：+0x1C 是名字长度，紧跟名字（如 "QTSF_PACKAGE"）
            nlen = struct.unpack_from("<I", b, p + 0x1C)[0]
            name = b[p + 0x20:p + 0x20 + nlen]
            rec["kind"] = "package"
            rec["name"] = name.decode("latin1", "replace")
            rec["name_ok"] = all(32 <= c < 127 for c in name) and 0 < nlen < 64
            others.append(rec)
            continue

        if total in (92, 104):
            cid_lo, cid_hi, size = struct.unpack_from("<III", b, p + 0x24)
            rec.update(
                kind="file",
                cid_lo=cid_lo,
                cid_hi=cid_hi,
                size=size,
                md5=b[p + 0x34:p + 0x44].hex(),
                pkg_id=struct.unpack_from("<I", b, p + 0x50)[0],
                pkg_off=struct.unpack_from("<I", b, p + 0x54)[0],
            )
            files.append(rec)
        else:
            rec["kind"] = "other"
            others.append(rec)
    return files, others


def scan_zstd(path, outdir=None):
    """扫描 zstd 分帧；返回 [(压缩偏移, 压缩长度, 解压长度)]，可选把块写出。"""
    b = open(path, "rb").read()
    magic = b"\x28\xb5\x2f\xfd"
    frames, p = [], b.find(magic)
    while p != -1:
        dctx = zstandard.ZstdDecompressor()
        try:
            obj = dctx.decompressobj()
            out = obj.decompress(b[p:])
            used = len(b[p:]) - len(obj.unused_data)
            if out:
                frames.append((p, used, len(out)))
                if outdir:
                    with open(os.path.join(outdir, f"block_{len(frames):04d}_{p:08x}.bin"), "wb") as f:
                        f.write(out)
        except Exception:
            pass
        p = b.find(magic, p + 1)
    return frames


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    idx, dat = sys.argv[1], sys.argv[2]
    outdir = sys.argv[3] if len(sys.argv) > 3 else os.path.join(os.path.dirname(os.path.abspath(idx)), "_qtsf_out")
    os.makedirs(outdir, exist_ok=True)

    files, others = parse_index(idx)
    print(f"索引: {idx}")
    print(f"  文件记录 {len(files)} 条，其它记录 {len(others)} 条，合计未压缩 {sum(f['size'] for f in files)} 字节")

    for o in others:
        if o.get("kind") == "package":
            print(f"  包记录: {o['name']!r} (偏移 {o['record_off']:#x})")

    csv_path = os.path.join(outdir, "index.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["record_off", "key", "size", "cid_lo", "cid_hi", "md5", "pkg_id", "pkg_off"])
        w.writeheader()
        for r in files:
            w.writerow({k: r[k] for k in w.fieldnames if k in r})
    print(f"  索引已导出: {csv_path}")

    frames = scan_zstd(dat, os.path.join(outdir))
    print(f"数据卷: {dat}")
    print(f"  zstd 块 {len(frames)} 个，解压后合计 {sum(f[2] for f in frames)} 字节 -> {outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
