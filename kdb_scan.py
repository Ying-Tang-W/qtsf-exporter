# -*- coding: utf-8 -*-
"""kdb_scan.py —— QtskDB 卷（.db）只读遍历原语：卷头校验 + B+ 树叶子遍历 + 记录视图

为什么要有这个文件（替代 `runme.find_chain_start` 那套「自址链」扫法）：

  旧扫法的核心假设是「记录一条挨着一条，每条 u32 自址，链断了就停」。这个假设在
  王者荣耀的包上**不成立**，实测有三种破法（来自 qtsvfs-unified / qtsvfsmgr1 的
  语料核对，以及群内讨论）：

    1. 节点之间会掺无效填充数据 → 链断，`break` 之后剩下的记录全丢；
    2. 存在不与根节点直连、位置也不一定 4096 对齐的节点 → 扫描起点就找不到；
    3. 王者的部分节点过不了「自址 == 偏移」这条校验 → 被当垃圾过滤掉。

  后果就是 README/交接文档里记的「文件大小与元数据不符」。群内结论很明确：
  **展示模型没有跨包**，报错要么是漏扫节点、要么是重复身份数据页选错。

  .db 实际是 B+ 树：卷头 magic + 两个根页偏移，页 4096 字节，页尾 16 字节 trailer
  记 self/prev/next/count/flags，内部节点存子页偏移，叶子节点存记录偏移。走树就不
  依赖「记录连续」，这才是正解。

口径出处（一个数都没改）：
  qtsvfs-unified/src/KdbScan.h       魔数/页大小/trailer 偏移/双根去重/兄弟链/倒序入栈
  qtsvfs-unified/src/Volume.cpp      记录头 0x1C 字节布局、载荷 value 在前 key 在后各自 4 对齐
  qtsvfs-unified/src/NodeTable.cpp   FileNode 44 字节头 + 12*blockCount 硬校验

用法：
  from kdb_scan import open_volume, walk_volume
  v = open_volume('3200015213_0.db')
  for rv in walk_volume(v):
      ...   # rv.value / rv.key 都是 memoryview，零拷贝
"""
import struct

# ── 卷内常量（KdbScan.h:31-36）─────────────────────────────────────────────
KDB_MAGIC = 0x0403020102000001
KDB_PAGE_SIZE = 0x1000            # 4096
KDB_MAX_SLOTS = 0x1FE             # 单页最多 510 个槽
KDB_NULL = 0xFFFFFFFF
SLOT_REFS = 0x7F8                 # 页内子页/记录偏移数组起点
TRAILER = 0xFF0                   # 页尾 16 字节：self(4) prev(4) next(4) count(2) flags(2)

# ── 记录头（Volume.cpp:35）───────────────────────────────────────────────
REC_HEADER_SIZE = 0x1C
REC_MAX_TOTAL = KDB_PAGE_SIZE * 256    # 单记录上限（超了就是不自洽，别硬解）


class KdbError(Exception):
    pass


def _align4(v):
    return (v + 3) & ~3


def le16(b, o):
    return b[o] | (b[o + 1] << 8)


def le32(b, o):
    return b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24)


def le64(b, o):
    return le32(b, o) | (le32(b, o + 4) << 32)


class Volume:
    """一只只读映射的 .db 卷。只管寻址与校验，不猜语义。"""

    __slots__ = ('path', 'buf', 'size', 'root_page', 'root_page_alias',
                 'root_swapped', 'page_ok')

    def __init__(self, path, buf):
        self.path = path
        self.buf = buf
        self.size = len(buf)
        self.root_page = KDB_NULL
        self.root_page_alias = KDB_NULL
        self.root_swapped = False     # True = 根页是空壳，遍历实际从别名页起
        self.page_ok = {}             # off -> 该页 trailer 自校验是否通过（遍历时填）

    # ── 单页 trailer 有效性（KdbScan.h:116-121）──
    def page_valid(self, off):
        if off == KDB_NULL or off + KDB_PAGE_SIZE > self.size:
            return False
        count = le16(self.buf, off + TRAILER + 12)
        return (le32(self.buf, off + TRAILER) == off
                and 0 < count <= KDB_MAX_SLOTS)

    # ── 卷头校验（KdbScan.h:61-80）──
    def check_head(self):
        if self.size < KDB_PAGE_SIZE:
            raise KdbError('文件太小（%d < %d），不是 QtskDB: %s'
                           % (self.size, KDB_PAGE_SIZE, self.path))
        magic = le64(self.buf, 0)
        if magic != KDB_MAGIC:
            raise KdbError('魔数不符 0x%016X（期望 0x%016X）: %s'
                           % (magic, KDB_MAGIC, self.path))
        self.root_page = le32(self.buf, 16)
        self.root_page_alias = le32(self.buf, 20)
        if self.root_page == KDB_NULL or self.root_page + KDB_PAGE_SIZE > self.size:
            raise KdbError('根页偏移越界: rootPage=0x%X size=0x%X'
                           % (self.root_page, self.size))
        # 实测：部分包的 rootPage 指向一个 count=0/flags=0 的空壳页（如 0x5000），
        # 真正有记录的根在 rootPageAlias（如 0x1000）。参照实现的遍历会把两个根都入栈、
        # 空壳页因 count==0 被判坏页 —— 结果没错但「坏页 +1」会把统计读歪，看起来
        # 像卷有问题。这里在入口就把空壳根换掉，root_swapped 记下来，异常可见但不误报。
        if not self.page_valid(self.root_page) and self.page_valid(self.root_page_alias):
            self.root_swapped = True
            self.root_page, self.root_page_alias = self.root_page_alias, self.root_page
        return self

    # ── 单条记录 → (value, key) 两个 memoryview（Volume.cpp:75-99）──
    def record(self, off):
        """返回 (value_view, key_view)；不自洽返回 (None, 原因串)。"""
        b, n = self.buf, self.size
        if off > n or n - off < REC_HEADER_SIZE:
            return None, '记录头越界 @0x%X' % off
        self_u32 = le32(b, off)
        total = le32(b, off + 8)
        key_len = le32(b, off + 0x14)
        val_len = le32(b, off + 0x18)
        if self_u32 != (off & 0xFFFFFFFF) or total < REC_HEADER_SIZE or total > REC_MAX_TOTAL:
            return None, '记录头不自洽 @0x%X' % off
        body = off + REC_HEADER_SIZE
        body_len = total - REC_HEADER_SIZE
        if body > n or body_len > n - body:
            return None, '记录载荷越界 @0x%X' % off
        if key_len > body_len or val_len > body_len:
            return None, '长度对不上 @0x%X' % off
        vpad = _align4(val_len)
        kpad = _align4(key_len)
        if vpad > body_len or kpad > body_len - vpad:
            return None, '长度对不上 @0x%X' % off
        val = memoryview(b)[body:body + val_len]
        key = memoryview(b)[body + vpad:body + vpad + key_len]
        return (val, key), None


def open_volume(path):
    """读整卷进内存并做卷头校验。返回 Volume；不是 QtskDB 抛 KdbError。"""
    with open(path, 'rb') as f:
        buf = f.read()
    return Volume(path, buf).check_head()


class WalkResult:
    __slots__ = ('records', 'bad_records', 'pages', 'bad_pages', 'dup_records', 'emitted')

    def __init__(self):
        self.records = 0        # 成功给出视图的叶子记录数
        self.bad_records = 0    # 记录头不自洽/越界
        self.pages = 0          # 走到的合法页
        self.bad_pages = 0      # 越界或自校验失败的页
        self.dup_records = 0    # 被双根/兄弟链重复引用的记录（按偏移去重掉的）
        self.emitted = 0        # walk_volume 实际 yield 的记录数

    def __repr__(self):
        return ('WalkResult(records=%d bad_records=%d pages=%d bad_pages=%d dup=%d)'
                % (self.records, self.bad_records, self.pages, self.bad_pages,
                   self.dup_records))


def walk_volume(vol, limit=None):
    """B+ 树前向遍历，yield (rec_off, value_view, key_view)。

    三条实测事实（KdbScan.h:89-94）一个都不能省：
      ① 两个根（@16 与 @20）可能引用同一批记录 → 按**记录偏移**去重，否则同一页算两次；
      ② 叶子页 trailer 的 next 是**兄弟链**，数据卷只有叶子时靠它铺满全表；
      ③ 内部节点的子页**倒序入栈**，弹出顺序才是按 key 升序。

    遍历过程中的坏页/坏记录只计数、不中断 —— 与 NodeTable 同口径：一个都不静默，
    但也不许一条坏页把整卷判死。
    """
    st = WalkResult()
    stack = [vol.root_page]
    # 只在别名页确实有别的内容时才入栈：root_swapped 说明别名已经退化成空壳根
    if (vol.root_page_alias != KDB_NULL and vol.root_page_alias != vol.root_page
            and not vol.root_swapped):
        stack.append(vol.root_page_alias)
    visited = set()
    rec_seen = set()
    b, n = vol.buf, vol.size
    emitted = 0
    while stack:
        off = stack.pop()
        if off == KDB_NULL or off in visited:
            continue
        visited.add(off)
        if off + KDB_PAGE_SIZE > n:
            st.bad_pages += 1
            continue
        count = le16(b, off + TRAILER + 12)
        flags = le16(b, off + TRAILER + 14)
        # 页尾 self 必须等于本页偏移；count 为 0 或超上限即坏页
        if le32(b, off + TRAILER) != off or count == 0 or count > KDB_MAX_SLOTS:
            st.bad_pages += 1
            continue
        st.pages += 1
        if flags & 1:                       # 叶子
            for i in range(count):
                rec_off = le32(b, off + SLOT_REFS + i * 4)
                if rec_off == KDB_NULL:
                    continue
                if rec_off in rec_seen:
                    st.dup_records += 1
                    continue
                rec_seen.add(rec_off)
                got, why = vol.record(rec_off)
                if got is None:
                    st.bad_records += 1
                    continue
                st.records += 1
                yield rec_off, got[0], got[1]
                emitted += 1
                if limit is not None and emitted >= limit:
                    return
            nxt = le32(b, off + TRAILER + 8)
            if nxt != KDB_NULL:
                stack.append(nxt)
        else:                               # 内部节点：倒序入栈 → 弹出时按 key 升序
            for i in range(count, 0, -1):
                stack.append(le32(b, off + SLOT_REFS + (i - 1) * 4))
    # 计数留在函数属性上：生成器没法 return 多个值，调用方要统计就再走一遍或读 st
    st.emitted = emitted


def walk_collect(vol, limit=None):
    """一次走完并返回 (records, stats)。records = [(rec_off, value, key), ...]

    要走两遍（一遍出表、一遍统计）时用 walk_volume 自己拿 stats；这里为了调用方便
    把两条合成一次，内存里留全部视图（memoryview 不复制字节，代价可接受）。
    """
    recs = []
    st = WalkResult()
    # 复制 walk_volume 的循环体只为了能拿到 st —— 逻辑必须与上面逐字一致
    stack = [vol.root_page]
    if (vol.root_page_alias != KDB_NULL and vol.root_page_alias != vol.root_page
            and not vol.root_swapped):
        stack.append(vol.root_page_alias)
    visited, rec_seen = set(), set()
    b, n = vol.buf, vol.size
    while stack:
        off = stack.pop()
        if off == KDB_NULL or off in visited:
            continue
        visited.add(off)
        if off + KDB_PAGE_SIZE > n:
            st.bad_pages += 1
            continue
        count = le16(b, off + TRAILER + 12)
        flags = le16(b, off + TRAILER + 14)
        if le32(b, off + TRAILER) != off or count == 0 or count > KDB_MAX_SLOTS:
            st.bad_pages += 1
            continue
        st.pages += 1
        if flags & 1:
            for i in range(count):
                rec_off = le32(b, off + SLOT_REFS + i * 4)
                if rec_off == KDB_NULL:
                    continue
                if rec_off in rec_seen:
                    st.dup_records += 1
                    continue
                rec_seen.add(rec_off)
                got, why = vol.record(rec_off)
                if got is None:
                    st.bad_records += 1
                    continue
                st.records += 1
                recs.append((rec_off, got[0], got[1]))
                if limit is not None and len(recs) >= limit:
                    return recs, st
            nxt = le32(b, off + TRAILER + 8)
            if nxt != KDB_NULL:
                stack.append(nxt)
        else:
            for i in range(count, 0, -1):
                stack.append(le32(b, off + SLOT_REFS + (i - 1) * 4))
    return recs, st


# ── 便捷：一眼看清一只 .db 是什么（诊断用）────────────────────────────────
def probe(path):
    """不解语义，只报卷头 + 遍历统计 + 前 3 条记录的 keyLen/valueLen。"""
    v = open_volume(path)
    recs, st = walk_collect(v, limit=3)
    return {
        'path': path,
        'size': v.size,
        'root_page': v.root_page,
        'root_page_alias': v.root_page_alias,
        'walk': st,
        'sample': [(off, le64(k, 0) if len(k) >= 8 else None, len(val), len(k))
                   for off, val, k in recs],
    }


if __name__ == '__main__':
    import sys
    if len(sys.argv) < 2:
        raise SystemExit('用法: python kdb_scan.py <卷.db> [...]')
    for p in sys.argv[1:]:
        try:
            r = probe(p)
            w = r['walk']
            print('%-46s size=%.1fMB root=0x%X/%s  records=%d pages=%d bad=%d/%d sample=%s'
                  % (p.split('/')[-1].split('\\')[-1], r['size'] / 1048576.0,
                     r['root_page'],
                     'null' if r['root_page_alias'] == KDB_NULL else '0x%X' % r['root_page_alias'],
                     w.records, w.pages, w.bad_records, w.bad_pages, r['sample']))
        except KdbError as e:
            print('%-46s 不是 KDB: %s' % (p, e))
