# -*- coding: utf-8 -*-
"""kdb_nodes.py —— 由元数据卷 + 数据卷构建节点表与页表（qtsvfs-unified NodeTable 的 Python 版）

三层关系（这是理解整件事的关键）：

    <包>.db        元数据卷：每个文件的 FileNode，记录 hash / size / 分块表
    <包>_0.db ...  数据卷： 每个分块被切成若干「页」，每条记录 = (hash, block, page) → 一段字节

    一个文件的字节 = 把它所有页按 (block, page) 顺序拼起来。

为什么不「按数据页顺序直接拼」：

  群里那条结论是对的 —— **数据页里记录了拼接顺序，可以不读元数据就拼，但王者荣耀存在
  垃圾数据页（不要了但不删），只靠数据页顺序拼会出错**。

  更准确地说，出错点是「同一身份有多份候选」：同一个 (hash, block, page) 在数据卷里
  可能出现好几条记录（历史上重写过），它们的 length 各不相同。参照实现的定页规则是：

      非尾页期望 = blocks[block].blockSize
      尾页期望   = FileNode.size - 已拼字节数
      同组候选里挑 declaredSize == 期望 的那份

  挑不到时参照实现退回「保留第一份硬拼」—— 那就是垃圾页进正文的来源。本实现把
  「挑不到」单独记成 dup_no_expect 并标 asm_bad，**默认不导出**（要导得显式 --force）。

口径出处：
  qtsvfs-unified/include/qtsdb/NodeTable.h     FileNode / PageInfo / DupGroup 字段与语义
  qtsvfs-unified/src/NodeTable.cpp:91-116      FileNode::parse（44 + 12*n 硬校验）
  qtsvfs-unified/src/NodeTable.cpp:294-470     scanPackage（A 元数据 / B 候选页 / C 定页）

用法：
  from kdb_nodes import build_node_table
  t = build_node_table('d:/db库/3200015213')      # 一个包目录
  for n in t.iter_files():
      data = t.read_file(n)                       # 拼好的未压缩字节
"""
import os
import struct
import collections

import kdb_scan as K
from kdb_scan import (KdbError, open_volume, walk_collect, le16, le32, le64)

NODE_HEADER = 44          # obsolete4 + version4 + hash8 + size8 + checkA8 + checkB8 + blockCount4
BLOCK_ENTRY = 12          # startPos4 + packed4 + blockSize4
DUP_SAMPLE_CAP = 32


# ─────────────────────────────────────────── 元数据侧：节点记录 ────────────

class FileNode:
    """元数据卷里的一条 FileNode（QtsfNode.cpp:14-39 的字段顺序）。"""

    __slots__ = ('obsolete', 'version', 'hash', 'size', 'check_a', 'check_b',
                 'block_count', 'blocks')

    def __init__(self):
        self.obsolete = 0
        self.version = 0
        self.hash = 0
        self.size = 0             # 声明的未压缩总长：不可信，只用于矛盾计数
        self.check_a = 0
        self.check_b = 0
        self.block_count = 0
        self.blocks = []          # [(start_pos, packed, block_size), ...]

    @staticmethod
    def parse(value):
        """返回 FileNode；不是合规节点返回 None（同参照实现，不做模糊解析）。

        字段偏移（44 字节头 = 4+4+8+8+8+8+4）：
          obsolete@0  version@4  hash@8  size@16  checkA@24  checkB@32  blockCount@40
        读错 blockCount 的位置会把 block 表切歪，症状是「页数对不上」，排查时先看这里。
        """
        n = len(value)
        if n < NODE_HEADER:
            return None
        bc = le32(value, 40)
        if n != NODE_HEADER + bc * BLOCK_ENTRY:      # 硬校验：长度必须严丝合缝
            return None
        fn = FileNode()
        fn.obsolete = le32(value, 0)
        fn.version = le32(value, 4)
        fn.hash = le64(value, 8)
        fn.size = le64(value, 16)
        fn.check_a = le64(value, 24)
        fn.check_b = le64(value, 32)
        fn.block_count = bc
        off = NODE_HEADER
        blocks = []
        for _ in range(bc):
            blocks.append((le32(value, off), le32(value, off + 4), le32(value, off + 8)))
            off += BLOCK_ENTRY
        fn.blocks = blocks
        return fn


# ─────────────────────────────────────────── 页表 / 节点表 ────────────────

class Page:
    __slots__ = ('vol', 'rec_off', 'ustart', 'ulen', 'method')

    def __init__(self, vol, rec_off, ustart, ulen, method):
        self.vol = vol
        self.rec_off = rec_off
        self.ustart = ustart      # 在节点未压缩字节里的起始
        self.ulen = ulen          # 未压缩长度
        self.method = method      # 0 裸拷贝 / 1-2 LZ4 / 3-6 Oodle / 9 ZSTD

    def __repr__(self):
        return 'Page(vol=%d off=0x%X ustart=%d ulen=%d m=%d)' % (
            self.vol, self.rec_off, self.ustart, self.ulen, self.method)


class NodeInfo:
    __slots__ = ('key', 'size', 'obsolete', 'pages', 'asm_short', 'asm_bad', 'pkg')

    def __init__(self, key, size, obsolete, pkg):
        self.key = key
        self.size = size
        self.obsolete = obsolete
        self.pkg = pkg
        self.pages = []
        self.asm_short = False    # 有页但 Σulen < 声明 size
        self.asm_bad = False      # 有重复页组挑不到期望长度，且拼装总长对不上声明

    def assembled_len(self):
        return sum(p.ulen for p in self.pages)

    def __repr__(self):
        return 'Node(key=0x%016X size=%d pages=%d%s%s)' % (
            self.key, self.size, len(self.pages),
            ' SHORT' if self.asm_short else '', ' BAD' if self.asm_bad else '')


class NodeTable:
    """一只包目录的节点表。vols[0] = 元数据卷，vols[1..] = 数据卷。"""

    def __init__(self):
        self.vols = []
        self.vol_paths = []
        self.nodes = {}                    # key -> NodeInfo
        self.order = []                    # 稳定表序（元数据记录顺序）
        self.stat = collections.Counter()
        self.dup_samples = []
        self.notes = []

    # ── 读一段节点字节（按页拼）──
    def read_node(self, node, force=False):
        """把 NodeInfo 的所有页解压拼接成 bytes。asm_bad 且非 force 时返回 None。

        页的 method：0 裸拷贝；1/2 LZ4；3-6 Oodle；9 ZSTD。王者主力是 Oodle，
        这里复用 runme 里已经调好的 ooz.dll / zstandard / lz4 解压入口，
        不另写一份（同一个 dll、同一套 tail 尝试）。
        """
        if node.asm_bad and not force:
            return None
        out = bytearray()
        for pg in node.pages:
            vol = self.vols[pg.vol]
            got, why = vol.record(pg.rec_off)
            if got is None:
                self.stat['page_view_fail'] += 1
                return None
            val = bytes(got[0])
            if len(val) < 4:
                self.stat['page_short_header'] += 1
                return None
            declared = le32(val, 0)        # 页头 u32 声明的未压缩长度
            stream = val[4:]
            if pg.method == 0:
                chunk = stream[:pg.ulen]
                if len(chunk) != pg.ulen:
                    self.stat['page_raw_length_mismatch'] += 1
                    return None
            else:
                chunk = _decompress(pg.method, stream, declared or pg.ulen)
                if chunk is None or len(chunk) != pg.ulen:
                    self.stat['page_decompress_fail'] += 1
                    return None
            out += chunk
        return bytes(out)

    def iter_files(self):
        for k in self.order:
            yield self.nodes[k]

    def __len__(self):
        return len(self.nodes)


# ─────────────────────────────────────────── 解压分派 ─────────────────────

_METHOD_NAME = {0: 'raw', 1: 'lz4', 2: 'lz4hc', 3: 'oodle', 4: 'oodle', 5: 'oodle',
                6: 'oodle', 7: 'lz3', 8: 'lz3', 9: 'zstd'}


def method_name(m):
    return _METHOD_NAME.get(m, 'm%d' % m)


def _decompress(method, src, usize):
    """按 method 解压。复用 runme 的 ooz/zstd/lz4 通道，避免两套实现给出不同结论。"""
    import runme as R
    if method in (3, 4, 5, 6):                 # Oodle 家族
        import ctypes
        for tail in (4, 5, 0):
            s = src[:len(src) - tail] if tail else src
            if not s:
                continue
            buf = ctypes.create_string_buffer(usize + 256)
            if R._ooz(s, len(s), buf, usize) == usize:
                return buf.raw[:usize]
        return None
    if method == 9:                            # ZSTD
        if R._dz is None:
            return None
        for tail in (4, 0):
            try:
                d = R._dz.decompress(src[:len(src) - tail] if tail else src,
                                     max_output_size=usize)
                if len(d) == usize:
                    return d
            except Exception:
                pass
        return None
    if method in (1, 2):                       # LZ4 / LZ4-HC（同一解压入口）
        try:
            import lz4.block
        except ImportError:
            return None
        for tail in (4, 0):
            try:
                d = lz4.block.decompress(src[:len(src) - tail] if tail else src,
                                        uncompressed_size=usize)
                if len(d) == usize:
                    return d
            except Exception:
                pass
        return None
    return None                                # 7/8 = LZ3，按裁定不接


# ─────────────────────────────────────────── 包目录 → 节点表 ──────────────

def package_volumes(pkg_dir):
    """返回 (meta_volume_path, [data_volume_paths])。

    口径照 Layout.h:28-33：
      <dir>/<stem>.db            元数据卷
      <dir>/<stem>_<digits>.db   数据卷，必须 <stem>_ 前缀 + 后缀全数字
    目录里其它东西（record.bytes 之类）都不是卷。
    """
    names = os.listdir(pkg_dir)
    metas = [n for n in names if n.endswith('.db')
             and not (n[:-3].rsplit('_', 1)[-1].isdigit() and '_' in n[:-3])]
    if not metas:
        return None, []
    # 元数据卷只应该有一个；多的按名字排序取第一个并记 note
    metas.sort()
    meta = metas[0]
    stem = meta[:-3]
    datas = []
    for n in names:
        if not n.endswith('.db'):
            continue
        body = n[:-3]
        if body.startswith(stem + '_') and body[len(stem) + 1:].isdigit():
            datas.append((int(body[len(stem) + 1:]), n))
    datas.sort()
    return os.path.join(pkg_dir, meta), [os.path.join(pkg_dir, n) for _, n in datas]


def build_node_table(pkg_dir, verbose=False):
    """扫一只包目录，返回填好的 NodeTable。"""
    meta_path, data_paths = package_volumes(pkg_dir)
    if meta_path is None:
        raise KdbError('不是包目录（找不到 <stem>.db）: %s' % pkg_dir)
    t = NodeTable()
    t.stat['pkgs'] = 1

    # ── A：元数据卷 → FileNode ──
    mv = open_volume(meta_path)
    t.vols.append(mv)
    t.vol_paths.append(meta_path)
    if mv.root_swapped:
        t.stat['meta_root_swapped'] += 1
    recs, st = walk_collect(mv)
    t.stat['meta_records'] = st.records
    t.stat['meta_bad_records'] = st.bad_records
    t.stat['meta_bad_pages'] = st.bad_pages
    local = {}                                    # key -> FileNode（同键后到覆盖）
    for off, val, key in recs:
        fn = FileNode.parse(val)
        if fn is None:
            t.stat['meta_not_filenode'] += 1      # 系统记录（QTSF_PACKAGE / INGQ 之类）
            if len(key) >= 8 and le64(key, 0) != 0:
                pass
            continue
        if len(key) >= 8 and le64(key, 0) != fn.hash:
            t.stat['key_hash_mismatch'] += 1      # 声明「hash 与记录 key 相同」，不符就报
        if fn.hash in local:
            t.stat['key_dups'] += 1               # 同键多条：后到覆盖（原厂口径）
        local[fn.hash] = fn
    t.stat['nodes'] = len(local)

    # ── B：数据卷 → 候选页，按 (hash, block, page) 归堆 ──
    cands = collections.defaultdict(list)          # hash -> [(block, page, rec_off, declared, vol)]
    for dp in data_paths:
        try:
            dv = open_volume(dp)
        except KdbError as e:
            t.stat['data_vols_skipped'] += 1
            t.notes.append('数据卷跳过: %s (%s)' % (os.path.basename(dp), e))
            continue
        vi = len(t.vols)
        t.vols.append(dv)
        t.vol_paths.append(dp)
        if dv.root_swapped:
            t.stat['data_root_swapped'] += 1
        drecs, dst = walk_collect(dv)
        t.stat['data_records'] += dst.records
        t.stat['data_bad_records'] += dst.bad_records
        t.stat['data_bad_pages'] += dst.bad_pages
        for off, val, key in drecs:
            if len(key) < 16:
                t.stat['short_keys'] += 1          # key 不足 16 字节的记录不算页
                continue
            h = le64(key, 0)
            block = le32(key, 8)
            page = le32(key, 12)
            declared = le32(val, 0) if len(val) >= 4 else 0
            cands[h].append((block, page, off, declared, vi))
            t.stat['cand_records'] += 1

    # ── C：定页（参照实现 Package.cpp:154-196 的规则，不简化）──
    for h, fn in local.items():
        node = NodeInfo(h, fn.size, fn.obsolete, 0)
        lst = cands.get(h)
        if not lst:
            t.stat['nodes_no_data'] += 1            # 盘上没有页：留在表里，不丢
            t.nodes[h] = node
            t.order.append(h)
            continue
        lst.sort(key=lambda c: (c[0], c[1], c[2], c[4]))
        # 按 (block, page) 切组
        groups = []
        i = 0
        while i < len(lst):
            j = i + 1
            while j < len(lst) and lst[j][0] == lst[i][0] and lst[j][1] == lst[i][1]:
                j += 1
            groups.append((i, j))
            i = j
        acc = 0
        pickf = []
        unmatched = False
        for gi, (b0, b1) in enumerate(groups):
            block, page = lst[b0][0], lst[b0][1]
            page_size = fn.blocks[block][2] if block < len(fn.blocks) else 0
            is_last = (gi + 1 == len(groups))
            expect = (fn.size - acc) if is_last else page_size
            if expect < 0:
                expect = 0
            pick_idx = b0
            if b1 - b0 > 1:
                t.stat['dup_groups'] += 1
                t.stat['cand_dropped'] += (b1 - b0 - 1)
                matched = False
                for k in range(b0, b1):
                    if lst[k][3] == expect:
                        pick_idx = k
                        matched = True
                        break
                if not matched:
                    t.stat['dup_no_expect'] += 1
                    unmatched = True
                if len(t.dup_samples) < DUP_SAMPLE_CAP:
                    t.dup_samples.append({
                        'key': '0x%016X' % h, 'block': block, 'page': page,
                        'expect': expect, 'pick': pick_idx - b0,
                        'candidates': [lst[k][3] for k in range(b0, b1)],
                    })
            _, _, rec_off, declared, vi = lst[pick_idx]
            method = (fn.blocks[block][1] & 0xFF) if block < len(fn.blocks) else 0
            node.pages.append(Page(vi, rec_off, acc, declared, method))
            acc += declared
            pickf.append(pick_idx)
        if node.pages and acc < fn.size:
            node.asm_short = True
            t.stat['asm_short'] += 1
        # 重复页组没有候选符合期望长度，本身就是拼装歧义；不能因总长度碰巧足够而放行。
        if unmatched:
            node.asm_bad = True
            t.stat['asm_bad'] += 1
        t.nodes[h] = node
        t.order.append(h)

    # 数据卷里存在、元数据表里没有的键
    for h in cands:
        if h not in local:
            t.stat['orphan_hashes'] += 1
            t.stat['orphan_records'] += len(cands[h])

    # 声明长度与实际拼装长度的矛盾（size 不可信，只记账）
    for h in t.order:
        n = t.nodes[h]
        if n.pages and n.assembled_len() != n.size:
            t.stat['decl_mismatch'] += 1
    if verbose:
        print('  节点 %d，页 %d，重复组 %d，挑不到期望 %d，asm_short %d，asm_bad %d'
              % (t.stat['nodes'], sum(len(n.pages) for n in t.nodes.values()),
                 t.stat['dup_groups'], t.stat['dup_no_expect'],
                 t.stat['asm_short'], t.stat['asm_bad']))
    return t


if __name__ == '__main__':
    import sys
    d = sys.argv[1] if len(sys.argv) > 1 else '.'
    t = build_node_table(d, verbose=True)
    print('统计:', dict(t.stat))
    for s in t.dup_samples[:5]:
        print('  重复页样例:', s)
    n = 0
    for node in t.iter_files():
        data = t.read_node(node)
        if data is None:
            continue
        n += 1
        if n <= 3:
            print('  %s 解出 %d 字节 头=%s' % (node, len(data), data[:16].hex()))
    print('可读节点 %d / %d' % (n, len(t)))
