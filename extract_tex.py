# -*- coding: utf-8 -*-
"""
extract_tex.py —— 从 rebuild 目录抽取 Texture2D，保留**真实资产名**。

为什么不用 runme.py 的 raw_NNN：
  runme 的裸块兜底路径只得到 raw_000_128px.png，丢掉资产名，
  HOK 贴图的语义（<部件>_<通道>_Show_<hash>）全在里面，
  丢了名字就只能靠像素猜，正是 hok-texture-binding 里反复警告的坑。

HOK 贴图的像素不在 SerializedFile 内联，而是每个贴图一个 *.resS 外部流：
  m_StreamData.path = '<hash8>/<hash32>.resS'，offset=0，size=ci
  这些 resS 在 runme.py 的解包产物里就是 RS_<n>_<size>.bin，**size 精确等于 ci**。
  所以按 size 匹配即可定位，然后按 TextureFormat 解码（实测主力是 50 = ASTC 6x6）。

用法：
  python extract_tex.py <rebuild目录> <输出TEX目录>
"""
import sys, os, glob, json, hashlib, collections

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import t_sf

# Unity TextureFormat → (解码器, 参数)
ASTC_BLOCK = {48: (4, 4), 49: (5, 5), 50: (6, 6), 51: (8, 8), 52: (10, 10), 53: (12, 12)}

FMT_NAME = {1: 'Alpha8', 4: 'RGBA32', 5: 'ARGB32', 7: 'RGB565', 10: 'DXT1',
            12: 'DXT5', 47: 'ETC2_RGBA8', 48: 'ASTC4x4', 49: 'ASTC5x5',
            50: 'ASTC6x6', 51: 'ASTC8x8', 52: 'ASTC10x10', 53: 'ASTC12x12'}


def load_sfs(pack_dir):
    fs = sorted(glob.glob(os.path.join(pack_dir, '**', 'SF_*.bin'), recursive=True))
    if not fs:
        fs = sorted(glob.glob(os.path.join(pack_dir, 'SF_*.bin')))
    out = []
    for f in fs:
        try:
            out.append((f, t_sf.load(f)))
        except Exception as e:
            print('  ! load fail %s: %s' % (os.path.basename(f), str(e)[:60]))
    return out


def build_rs_index(pack_dir):
    """size → [RS 文件路径...]，同尺寸多个时按文件名排序保证可复现。"""
    idx = collections.defaultdict(list)
    for f in sorted(glob.glob(os.path.join(pack_dir, 'RS_*.bin'))):
        idx[os.path.getsize(f)].append(f)
    return idx


def decode_pixels(blob, w, h, fmt):
    """返回 PIL RGBA 图像；不支持返回 None。"""
    from PIL import Image
    import numpy as np
    import texture2ddecoder

    if fmt in ASTC_BLOCK:
        bx, by = ASTC_BLOCK[fmt]
        raw = texture2ddecoder.decode_astc(blob, w, h, bx, by)
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)
        return Image.fromarray(arr, 'RGBA')
    if fmt == 47:  # ETC2_RGBA8
        raw = texture2ddecoder.decode_etc2a8(blob, w, h)
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)
        return Image.fromarray(arr, 'RGBA')
    if fmt == 12:  # DXT5
        raw = texture2ddecoder.decode_bc3(blob, w, h)
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)
        return Image.fromarray(arr, 'RGBA')
    if fmt == 10:  # DXT1
        raw = texture2ddecoder.decode_bc1(blob, w, h)
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)
        return Image.fromarray(arr, 'RGBA')
    if fmt == 4:  # RGBA32
        return Image.frombytes('RGBA', (w, h), blob[:w * h * 4])
    return None


def extract(pack_dir, tex_dir, flip=True):
    from PIL import Image
    os.makedirs(tex_dir, exist_ok=True)
    sfs = load_sfs(pack_dir)
    rs = build_rs_index(pack_dir)
    print('SF 载入 %d 个 / RS 索引 %d 个尺寸' % (len(sfs), len(rs)))

    rows, hashes = [], {}
    n_ok = n_dup = n_fail = 0
    used_rs = set()

    for fp, sf in sfs:
        for pid, o in sf.objects.items():
            if o.class_id != 28:
                continue
            try:
                t = o.parse_as_object()
                nm = (t.m_Name or 'tex_%x' % (pid & 0xFFFFFFFF)).replace('/', '_')
                w, h = int(t.m_Width), int(t.m_Height)
                fmt = int(t.m_TextureFormat)
                ci = int(t.m_CompleteImageSize)
                if w <= 0 or h <= 0:
                    n_fail += 1
                    continue

                img = None
                # 路径 1：像素内联，UnityPy 直接能解
                try:
                    img = t.image
                except Exception:
                    img = None

                # 路径 2：外部 resS —— 按 size 匹配 RS 裸文件后自行解码
                if img is None:
                    cands = [c for c in rs.get(ci, []) if c not in used_rs] or rs.get(ci, [])
                    if not cands:
                        n_fail += 1
                        if n_fail <= 6:
                            print('  ! 无匹配 resS: %-40s %dx%d fmt=%s ci=%d'
                                  % (nm[:40], w, h, FMT_NAME.get(fmt, fmt), ci))
                        continue
                    rsf = cands[0]
                    used_rs.add(rsf)
                    img = decode_pixels(open(rsf, 'rb').read(), w, h, fmt)
                    if img is None:
                        n_fail += 1
                        print('  ! 不支持格式: %-40s fmt=%s' % (nm[:40], FMT_NAME.get(fmt, fmt)))
                        continue

                img = img.convert('RGBA')
                hh = hashlib.md5(img.tobytes()).hexdigest()
                if hh in hashes:
                    n_dup += 1
                    continue
                hashes[hh] = 1

                if flip:
                    img = img.transpose(Image.FLIP_TOP_BOTTOM)

                base = nm
                outp = os.path.join(tex_dir, nm + '.png')
                k = 1
                while os.path.exists(outp):
                    nm = '%s_%d' % (base, k)
                    k += 1
                    outp = os.path.join(tex_dir, nm + '.png')
                img.save(outp)

                a = img.getchannel('A')
                amin, _ = a.getextrema()
                nz = sum(1 for v in a.getdata() if v != 255)
                cov = nz / float(w * h)

                rows.append({'name': base, 'png': os.path.basename(outp),
                             'w': w, 'h': h, 'format': FMT_NAME.get(fmt, str(fmt)),
                             'alpha_min': amin, 'alpha_coverage': round(cov, 4),
                             'sf': os.path.basename(fp), 'path_id': pid})
                n_ok += 1
            except Exception as e:
                n_fail += 1
                if n_fail <= 5:
                    print('  ! tex fail pid=%d: %s' % (pid, str(e)[:70]))

    print('贴图 导出 %d / 重复 %d / 失败 %d' % (n_ok, n_dup, n_fail))
    with open(os.path.join(tex_dir, 'inventory.json'), 'w', encoding='utf-8') as f:
        json.dump({'root': tex_dir, 'count': len(rows), 'textures': rows}, f,
                  ensure_ascii=False, indent=1)
    return rows


if __name__ == '__main__':
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    rs = extract(sys.argv[1], sys.argv[2])
    for r in sorted(rs, key=lambda x: -x['w'] * x['h'])[:20]:
        print('  %-50s %4dx%-4d %-9s alpha_cov=%.3f'
              % (r['name'][:50], r['w'], r['h'], r['format'], r['alpha_coverage']))
