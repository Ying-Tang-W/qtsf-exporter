# -*- coding: utf-8 -*-
"""
t_sf.py —— 自定义 SerializedFile 元数据解析（绕过 UnityPy 对 stripped TypeTree 的错误假设）

关键结论（第 3 轮）：
  头部 16 字节 legacy 块 + v22 扩展块 = 大端；元数据体 = 小端（endian 字节 = 0）
  type 记录 = 23 字节 (class_id4 + is_stripped1 + script_type_index2 + old_type_hash16)
              + 4 字节空 typetree 占位 = 27 字节
  对象记录 = 24 字节 (path_id i64 + byte_start i64 + byte_size u32 + type_id i32)
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import UnityPy
SF = sys.modules["UnityPy.files.SerializedFile"]   # 注意：UnityPy.files.SerializedFile 属性已被同名类遮蔽
from UnityPy.streams import EndianBinaryReader
from UnityPy.helpers.Tpk import get_typetree_node
from UnityPy.helpers.UnityVersion import UnityVersion

# ---------- 1) 重写 SerializedType.__init__：跳过 blob / type_dependencies ----------

def _patched_type_init(self, reader, serialized_file, is_ref_type):
    version = serialized_file.header.version
    self.class_id = reader.read_int()
    self.__attrs_init__(self.class_id)
    if version >= 16:
        self.is_stripped_type = reader.read_boolean()
    if version >= 17:
        self.script_type_index = reader.read_short()
    if version >= 13:
        if (
            (is_ref_type and self.script_type_index >= 0)
            or (version < 16 and self.class_id < 0)
            or (version >= 16 and self.class_id == 114)
        ):
            self.script_id = reader.read_bytes(16)
        self.old_type_hash = reader.read_bytes(16)
    # stripped typetree：只占 4 字节（node_count = 0），没有 string buffer，也没有 type_dependencies
    if serialized_file._enable_type_tree:
        nc = reader.read_int()
        assert nc == 0, "unexpected typetree node count %d" % nc
    self.node = None
    self.type_dependencies = ()

SF.SerializedType.__init__ = _patched_type_init


def load(path, ver="2022.3.5f1"):
    r = EndianBinaryReader(path)          # 默认 '>' 大端，正好匹配头部
    sf = SF.SerializedFile(r, name=os.path.basename(path))
    uver = sf.version
    for t in sf.types:
        if t.node is None:
            try:
                t.node = get_typetree_node(t.class_id, uver)
            except Exception as e:
                print("  ! typetree fail class %d: %s" % (t.class_id, e))
    return sf


if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else "out_files/00b267c4_6201524.bin"
    sf = load(p)
    print("version      :", sf.header.version, sf.unity_version)
    print("platform     :", sf.target_platform)
    print("metadata_size: %d  data_offset: %d  file_size: %d"
          % (sf.header.metadata_size, sf.header.data_offset, sf.header.file_size))
    print("types        :", [(t.class_id, t.is_stripped_type, t.node is not None) for t in sf.types])
    print("objects      :", len(sf.objects))
    for pid, o in list(sf.objects.items())[:40]:
        print("   path_id=%d cls=%d off=0x%x size=%d"
              % (pid, o.class_id, o.byte_start, o.byte_size))
