# -*- coding: utf-8 -*-
"""qts_skin_weights.py —— 从 Unity Mesh.m_VertexData 解出真实蒙皮权重。

背景
----
王者展示包的 SkinnedMesh 权重 **没有** 存在 m_Skin（旧版 Unity BoneWeight 数组），
也不在 m_CompressedMesh（量化压缩流）里，而是在 m_VertexData 的顶点通道流：
    ShaderChannel 12 = BlendWeights   (dim 4, format 0  = float32 x4)
    ShaderChannel 13 = BlendIndices   (dim 4, format 10 = uint32  x4)
BlendIndices 是 **局部索引**，指向 m_BoneNameHashes 数组。
m_BoneNameHashes[i] = CRC32(该骨骼相对根的完整路径 / 后缀路径)。

之前的解码器只查 m_Skin / m_CompressedMesh，误判为"权重被游戏剥离"，
于是用最近骨刚性 / KNN 平滑伪造权重 —— 这正是"每个部件不同程度拐弯扭曲"的根因。

用法
----
    geom = decode_weights(mesh_obj)   # mesh_obj = UnityPy Mesh.parse_as_object()
    # geom: {name, vertex_count, joints(N,4) uint32 局部, weights(N,4) float32,
    #        bone_hashes(list), stream_strides(dict), channels(list)}

    names = hash_to_names(bone_hashes, scene)  # 反查路径末段骨名

Stream 布局
----------
m_DataSize 是所有 stream 的数据按 stream 编号顺序拼接，每个 stream 的 stride 为
该 stream 上所有 channel 的 (offset + 字节数) 最大值，4 字节对齐；
stream s 的起始 = sum(stride[t] * vertexCount for t < s)。
已在本工程 21 个部件、5 种布局（56/76/80/84/92 B）上验证：计算 stride 与实际完全一致。
"""
import struct
import numpy as np

# Unity VertexChannelFormat -> 每分量字节数 / 总字节数
# 0 float32, 1 float16, 2 Color(UNorm8 x4 = 4B 总), 10 uint32
_FORMAT_SIZE = {0: 4, 1: 2, 2: 1, 10: 4}


def _field(obj, name, default=0):
    return getattr(obj, name, default)


def _channel_size(ch):
    """返回该 channel 占用的字节数。"""
    dim = _field(ch, 'dimension')
    fmt = _field(ch, 'format')
    if dim == 0:
        return 0
    if fmt == 2:              # kShaderChannelColor: 4 x UNorm8 = 4B
        return 4
    return _FORMAT_SIZE.get(fmt, 4) * dim


def stream_strides(channels):
    """计算每个 stream 的 stride（4 字节对齐）。"""
    st = {}
    for ch in channels:
        if _field(ch, 'dimension') == 0:
            continue
        s = _field(ch, 'stream')
        st[s] = max(st.get(s, 0), _field(ch, 'offset') + _channel_size(ch))
    for s in list(st):
        st[s] = (st[s] + 3) // 4 * 4
    return st


def _validate_channel_span(ch, stride, label):
    """确保单个通道完整落在其 vertex stream 的 stride 内。"""
    dim = int(_field(ch, 'dimension', 0))
    offset = int(_field(ch, 'offset', -1))
    if dim <= 0 or offset < 0:
        raise ValueError('%s 通道维度/偏移非法: dimension=%d offset=%d'
                         % (label, dim, offset))
    size = _channel_size(ch)
    if size <= 0 or offset + size > stride:
        raise ValueError('%s 通道越过 stream stride: offset=%d size=%d stride=%d'
                         % (label, offset, size, stride))


def decode_weights(mesh_obj, verbose=False):
    """解出真实 BlendWeights / BlendIndices。

    返回 dict；若该 mesh 没有权重通道则返回 None。
    """
    vd = getattr(mesh_obj, 'm_VertexData', None)
    if vd is None:
        return None
    n = int(_field(vd, 'm_VertexCount', 0))
    if n <= 0:
        return None
    raw = getattr(vd, 'm_DataSize', None)
    if raw is None:
        return None
    data = bytes(raw)
    channels = list(_field(vd, 'm_Channels', []) or [])
    if len(channels) < 14:
        return None
    cw, ci = channels[12], channels[13]      # BlendWeights / BlendIndices
    dw, di = _field(cw, 'dimension'), _field(ci, 'dimension')
    if di == 0 or di > 4:
        return None
    # dw==0 是 Unity 的纯刚性优化：只有骨索引、没有权重通道（权重恒 1）
    if dw not in (0, di):
        return None
    # 无权重流表示纯刚性顶点；只有单个索引才有明确语义。
    if dw == 0 and di != 1:
        raise ValueError('纯刚性权重布局必须 di=1，实际 di=%d' % di)
    if dw and _field(cw, 'stream') != _field(ci, 'stream'):
        return None
    if _field(ci, 'format') != 10:
        return None
    if dw and _field(cw, 'format') != 0:
        return None

    # 先做结构预检，再创建 numpy 视图；避免异常偏移把相邻 stream
    # 的字节误读成合法权重/索引。
    try:
        s = int(_field(ci, 'stream', -1))
        ws = int(_field(cw, 'stream', -1)) if dw else s
        if s < 0 or (dw and ws != s):
            raise ValueError('BlendWeights/BlendIndices stream 编号不一致或非法')
        strides = stream_strides(channels)
        if s not in strides:
            raise ValueError('BlendIndices 指向不存在的 stream %d' % s)
        stride = strides[s]
        _validate_channel_span(ci, stride, 'BlendIndices')
        if dw:
            _validate_channel_span(cw, stride, 'BlendWeights')
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError('Mesh 权重通道预检失败: %s' % exc)
    expected = sum(strides.values()) * n
    gap = len(data) - expected
    if gap < 0 or gap >= 128:
        raise ValueError('VertexData 布局不匹配: 计算 %d B, 实际 %d B'
                         % (expected, len(data)))

    # Unity 会在 stream 之间插入 4/8/12/16/20 B 的对齐填充，且本工程里
    # 填充恰好落在权重 stream 之前。用「权重行和==1 且索引不越界」自动探测 pad，
    # 不依赖具体对齐规则，便于迁移到其它英雄/皮肤。
    hashes = list(getattr(mesh_obj, 'm_BoneNameHashes', None) or [])
    nb = len(hashes)
    if nb == 0:
        raise ValueError('Mesh 没有 m_BoneNameHashes，无法验证 BlendIndices')
    base = sum(strides[t] * n for t in sorted(strides) if t < s)
    w_off_rel = _field(cw, 'offset') if dw else 0
    i_off_rel = _field(ci, 'offset')

    best = None
    candidates = {0, gap, gap // 4 * 4}
    for pad in range(0, min(gap, 64) + 4, 4):
        candidates.add(pad)
    for pad in sorted(candidates):
        start = base + pad
        if start + stride * n > len(data):
            continue
        try:
            I = np.ndarray((n, di), dtype='<u4', buffer=data,
                           offset=start + i_off_rel, strides=(stride, 4))
            if dw:
                W = np.ndarray((n, dw), dtype='<f4', buffer=data,
                               offset=start + w_off_rel, strides=(stride, 4))
                if not np.isfinite(W).all() or (W < -1e-6).any():
                    continue
                err = float(np.abs(W.sum(1) - 1.0).max())
            else:
                W = None
                err = 0.0
            out_of_range = int((I >= nb).sum()) if nb else int(I.max())
            score = (err, out_of_range)
            if best is None or score < best[0]:
                best = (score, pad, None if W is None else W.copy(), I.copy())
        except Exception:
            continue
    if best is None or best[0][0] > 1e-3 or best[0][1] > 0:
        raise ValueError('权重通道探测失败: %s gap=%d dw=%d di=%d best=%s'
                         % (getattr(mesh_obj, 'm_Name', '?'), gap, dw, di,
                            None if best is None else best[0]))

    pad = best[1]
    stream_start = base + pad
    Wraw, Iraw = best[2], best[3]
    weights = np.zeros((n, 4), np.float32)
    joints = np.zeros((n, 4), np.uint32)
    joints[:, :di] = Iraw.astype(np.uint32)
    if dw:
        weights[:, :dw] = Wraw.astype(np.float32)
    else:
        weights[:, 0] = 1.0                    # 纯单骨刚性
    if verbose:
        print('  %s: N=%d strides=%s gap=%d pad=%d dw=%d di=%d Wsum_err=%.2e idxmax=%d bones=%d'
              % (getattr(mesh_obj, 'm_Name', '?'), n, strides, gap, pad,
                 dw, di, best[0][0], int(joints.max()), nb))
    return {
        'name': getattr(mesh_obj, 'm_Name', '') or '',
        'vertex_count': n,
        'joints': joints,                 # (N,4) 局部索引 -> bone_hashes
        'weights': weights,               # (N,4) float32, 行和 = 1
        'bone_hashes': hashes,
        'stream_strides': strides,
        'stream_pad': pad,
        'influence_dim': di,
        'w_offset': stream_start + w_off_rel,
        'i_offset': stream_start + i_off_rel,
    }


def hash_to_names(bone_hashes, hash_map):
    """把 bone_hashes 反查成骨骼名（路径末段）。

    hash_map: {crc32: [(k, full_path), ...]}，可用 diag_anim_owner.build_hash_map 生成。
    返回 list[str]；未命中为 '?'。
    """
    out = []
    for h in bone_hashes:
        cands = hash_map.get(h, [])
        out.append(cands[0][1].split('/')[-1] if cands else '?')
    return out


def check(geom):
    """返回权重的健康检查结果。"""
    w, j = geom['weights'], geom['joints']
    nb = len(geom['bone_hashes'])
    return {
        'vertices': geom['vertex_count'],
        'bones': nb,
        'weight_sum_max_error': float(np.abs(w.sum(1) - 1.0).max()),
        'unweighted_vertices': int((w.sum(1) < 0.5).sum()),
        'index_out_of_range': int((j >= nb).sum()),
        'max_influences': int((w > 1e-6).sum(1).max()),
        'mean_influences': float((w > 1e-6).sum(1).mean()),
    }
