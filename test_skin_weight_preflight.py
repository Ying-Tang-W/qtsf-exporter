"""Focused tests for Unity Mesh skin-channel preflight."""
import struct
import unittest
from types import SimpleNamespace

import numpy as np

from qts_skin_weights import decode_weights


def make_mesh(*, weight_dim=4, index_dim=4, weight_offset=0,
              index_offset=16, hashes=(123,), weights=None):
    channels = [SimpleNamespace(dimension=0, format=0, offset=0, stream=0)
                for _ in range(14)]
    channels[12] = SimpleNamespace(dimension=weight_dim, format=0,
                                   offset=weight_offset, stream=0)
    channels[13] = SimpleNamespace(dimension=index_dim, format=10,
                                   offset=index_offset, stream=0)
    n = 2
    if weight_dim:
        w = np.asarray(weights if weights is not None else
                       [[1.0, 0.0, 0.0, 0.0]] * n, dtype='<f4')
        i = np.zeros((n, index_dim), dtype='<u4')
        rows = []
        for row in range(n):
            buf = bytearray(32)
            buf[weight_offset:weight_offset + weight_dim * 4] = w[row, :weight_dim].tobytes()
            buf[index_offset:index_offset + index_dim * 4] = i[row].tobytes()
            rows.append(bytes(buf))
        data = b''.join(rows)
    else:
        # Rigid layout: one uint32 index per vertex, no weight channel.
        index_dim = int(index_dim)
        stride = index_offset + index_dim * 4
        data = b''.join(bytes(stride) for _ in range(n))
    vd = SimpleNamespace(m_VertexCount=n, m_DataSize=data, m_Channels=channels)
    return SimpleNamespace(m_VertexData=vd, m_BoneNameHashes=list(hashes), m_Name="fixture")


class SkinWeightPreflightTests(unittest.TestCase):
    def test_accepts_well_formed_stream(self):
        geom = decode_weights(make_mesh())
        self.assertEqual(geom['vertex_count'], 2)
        np.testing.assert_allclose(geom['weights'].sum(axis=1), 1.0)
        self.assertEqual(geom['joints'].shape, (2, 4))

    def test_rejects_index_channel_past_stride(self):
        with self.assertRaisesRegex(ValueError, '预检失败'):
            decode_weights(make_mesh(index_offset=24))

    def test_rejects_missing_bone_hash_table(self):
        with self.assertRaisesRegex(ValueError, 'm_BoneNameHashes'):
            decode_weights(make_mesh(hashes=()))

    def test_rejects_multi_index_rigid_layout(self):
        with self.assertRaisesRegex(ValueError, '必须 di=1'):
            decode_weights(make_mesh(weight_dim=0, index_dim=2))

    def test_rejects_negative_or_nonfinite_weights(self):
        bad = [[-0.1, 1.1, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]]
        with self.assertRaisesRegex(ValueError, '权重通道探测失败'):
            decode_weights(make_mesh(weights=bad))


if __name__ == '__main__':
    unittest.main()
