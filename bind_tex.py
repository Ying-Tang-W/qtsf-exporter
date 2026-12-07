# -*- coding: utf-8 -*-
"""bind_tex.py —— 把 HOK 贴图按「部件名 + 通道后缀」确定性接进 GLB 并内嵌。

为什么按名字而不按 resS 哈希：
  HOK 包的 Material 对象数为 0，材质链不可读；贴图归属只能靠
  `Texture2D.name`（形如 `15703_BuZhiHuoWu_Fight_YiFu_D_Show`）与网格名
  （形如 `15703_BuZhiHuoWu_Fight_YiFu_High`）的前缀对齐。哈希是导出时按
  pathId 派生的尾缀，跨包不稳，不能进映射表。

通道语义（见 hok-texture-binding/references/channel-dictionary.md）：
  D  → baseColorTexture (+ alphaMode)
  N  → normalTexture
  E/EM → emissiveTexture
  Mask/M/RMA/Ramp/SSS/Diss/T2/Thickness/LiuGuang → 只登记，不接主链

用法：
  python bind_tex.py --glb <in.glb> --tex <TEX目录> --out <out.glb>
                     [--alias map.json] [--no-embed] [--report r.json]
"""
import os, sys, json, struct, argparse, base64, re, glob

CH_COLOR = {'D', 'D2', 'D3'}
CH_NORMAL = {'N'}
CH_EMIT = {'E', 'EM'}
CH_DATA = {'Mask', 'M', 'SSS', 'RMA', 'Ramp', 'T2', 'Diss', 'S',
           'Thickness', 'LiuGuang', 'LightMask', 'PiaoDai', 'Alpha'}
CH_ALL = CH_COLOR | CH_NORMAL | CH_EMIT | CH_DATA

# 叠加图层的标记：名字里带这些的不许抢主件（见 SKILL.md 铁律 5）
LAYER_TOKENS = ('_Iris', '_Highlight', '_Decal', '_EyeShadow', '_EyesLash',
                '_EyesMask', '_EyeMask', '_Lash')

TAIL_PARTS = ('_High', '_Low', '_Mid', '_LOD0', '_LOD1')


# ---------------- GLB 容器 ----------------

def read_glb(path):
    b = open(path, 'rb').read()
    magic, ver, total = struct.unpack('<III', b[:12])
    assert magic == 0x46546C67, '不是 GLB'
    o, js, bin_ = 12, None, b''
    while o < total:
        ln, ty = struct.unpack('<II', b[o:o + 8])
        chunk = b[o + 8:o + 8 + ln]
        if ty == 0x4E4F534A:
            js = json.loads(chunk.decode('utf-8'))
        elif ty == 0x004E4942:
            bin_ = chunk
        o += 8 + ln
    return js, bin_


def write_glb(path, js, bin_):
    jb = json.dumps(js, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    jb += b' ' * ((4 - len(jb) % 4) % 4)
    bb = bin_ + b'\x00' * ((4 - len(bin_) % 4) % 4)
    total = 12 + 8 + len(jb) + (8 + len(bb) if bb else 0)
    with open(path, 'wb') as f:
        f.write(struct.pack('<III', 0x46546C67, 2, total))
        f.write(struct.pack('<II', len(jb), 0x4E4F534A))
        f.write(jb)
        if bb:
            f.write(struct.pack('<II', len(bb), 0x004E4942))
            f.write(bb)


# ---------------- 贴图清单 ----------------

def parse_tex_name(nm):
    """`<stem>_<channel>_Show[N](_<HASH8>)` → (stem, channel)；不合格返回 (None, None)

    裸名兜底：包里有一批贴图**完全没有通道后缀**，名字就是 `Leg` / `Leg2` 这种
    （Worker 导出的 `<name>_<HASH8>/` 目录名去尾哈希即得）。这类是漫反射本体，
    通道记 D——否则整张被当成「无法解析」丢掉，网格只剩法线、渲出来一片白。
    实测 3200015213 王昭君：Leg_High / Leg2_High 就是靠 `Leg` / `Leg2` 上色，
    参考工程（人工做好）两张腿共用同一张 256 图，UV 各占左/右半区，完全吻合。
    """
    nm = re.sub(r'_[0-9A-Fa-f]{8}$', '', nm)      # Worker 导出的 hash8 尾缀，语义无关
    m = re.match(r'^(?P<stem>.+)_(?P<ch>[A-Za-z0-9]+)_(?:Show\d*|\d+)$', nm)
    if not m:
        return (nm, 'D') if nm else (None, None)
    ch = m.group('ch')
    # 通道别名归一
    alias = {'mask': 'Mask', 'm': 'M', '3s': 'SSS', '3S': 'SSS',
             'em': 'E', 'EM': 'E', 'n': 'N', 'd': 'D', 'e': 'E'}
    ch = alias.get(ch.lower(), ch)
    if ch.lower() == 'd':
        ch = 'D'
    elif ch.lower() == 'n':
        ch = 'N'
    elif ch.lower() == 'e':
        ch = 'E'
    elif ch.lower() == 'mask':
        ch = 'Mask'
    return m.group('stem'), ch


def load_inventory(tex_dir):
    inv = os.path.join(tex_dir, 'inventory.json')
    rows = []
    if os.path.exists(inv):
        d = json.load(open(inv, encoding='utf-8'))
        for t in d.get('textures', []):
            rows.append({'name': t['name'], 'png': os.path.join(tex_dir, t['png']),
                         'w': t.get('w'), 'h': t.get('h'),
                         'alpha_coverage': t.get('alpha_coverage', 0.0)})
        return rows
    # Worker 布局：<name>_<HASH8>/<name>_<HASH8>.png，递归两层收
    for f in sorted(glob.glob(os.path.join(tex_dir, '**', '*.png'), recursive=True)):
        rows.append({'name': os.path.splitext(os.path.basename(f))[0], 'png': f,
                     'w': None, 'h': None, 'alpha_coverage': -1.0})
    return rows


def index_textures(rows):
    """stem → channel → row，同时统计「同名同通道被顶掉」的情况。

    旧实现用 `setdefault(stem, {}).setdefault(ch, r)`：同一 stem 同一通道出现第二张时
    **静默丢弃**，且不留痕。Worker 导出的目录名带 pathId 派生的 hash8 尾缀，正常不会重名，
    但一旦重名（同一部件两个 hash、或 worker 重复导出），被丢掉的那张就再也没人知道，
    排查时只能看到「明明有这张图却没接上」。

    这里保留「先到者胜」的原行为（保证既有产物不变），但把被顶掉的记进
    returns 的 dropped 列表，由调用方决定打印或落盘。
    """
    out = {}
    allstems = []
    dropped = []
    for r in rows:
        stem, ch = parse_tex_name(r['name'])
        r['stem'], r['channel'] = stem, ch
        if not stem or ch not in CH_ALL:
            r['role'] = 'ignored'
            continue
        r['role'] = 'layer' if any(k.lower() in r['name'].lower() for k in LAYER_TOKENS) else 'main'
        slot = out.setdefault(stem, {})
        if ch in slot:
            dropped.append({'stem': stem, 'channel': ch,
                            'kept': slot[ch]['name'], 'dropped': r['name']})
            continue
        slot[ch] = r
        if stem not in allstems:
            allstems.append(stem)
    return out, allstems, dropped


# ---------------- 网格 → 贴图 ----------------

def norm_mesh(nm):
    s = nm.split('@')[0]        # @ 后面是挂点/场景装饰，不属于资产名
    for t in TAIL_PARTS:
        if s.endswith(t):
            s = s[:-len(t)]
    return s


def steals_layer(stem, mesh):
    """叠加图层不许抢主件（SKILL.md 铁律 5 / pitfalls P04）。

    实测血案：网格 `19907_GongSunLi_Eyes` 被 `..._Eyes_Iris` 抢走，
    眼球只剩虹膜层，眼白和睫毛全丢。
    规则：stem 里出现叠加标记、而网格名里没有同一个标记 → 该候选作废。
    """
    ml = mesh.lower()
    for tok in LAYER_TOKENS:
        if tok.lower() in stem.lower() and tok.lower() not in ml:
            return True
    return False


def match_stem(mesh, tex) -> tuple:
    """四级命中：exact → casefold → prefix → mesh_extends_stem。返回 (stem, how)"""
    if mesh in tex:
        return mesh, 'exact'
    low = {k.lower(): k for k in tex}
    if mesh.lower() in low:
        return low[mesh.lower()], 'casefold'
    # 网格名可以是贴图名的前缀（网格比贴图短）或反之（贴图带子部件后缀）
    cands = [s for s in tex if s.startswith(mesh) and not steals_layer(s, mesh)]
    if cands:
        return max(cands, key=len), 'prefix'
    cands = [s for s in tex if mesh.startswith(s) and not steals_layer(s, mesh)]
    if cands:
        return max(cands, key=len), 'mesh_extends_stem'
    cands = [s for s in tex if mesh.lower().startswith(s.lower()) and not steals_layer(s, mesh)]
    if cands:                      # 18405_CaiwenJi_* ↔ 18405_CaiWenJi 这类大小写不一致
        return max(cands, key=len), 'mesh_extends_stem_cf'
    cands = [s for s in tex if s.lower().startswith(mesh.lower()) and not steals_layer(s, mesh)]
    if cands:
        return max(cands, key=len), 'prefix_casefold'
    return None, 'none'


def form_prefix(mesh):
    """取 `<资源号>_<英雄>_<形态>_` 这一段作为"同套贴图"的分组键"""
    parts = mesh.split('_')
    return '_'.join(parts[:3]) + '_' if len(parts) >= 3 else mesh


def main_prefix(tex):
    """包内出现最多的 `<资源号>_<英雄>_` 前缀"""
    import collections
    c = collections.Counter()
    for s in tex:
        parts = s.split('_')
        if len(parts) >= 3:
            c['_'.join(parts[:3])] += 1
    return c.most_common(1)[0][0] if c else ''


def fallback_body(mesh, tex):
    """小配件（头饰/袜子/围巾/拖鞋）常常没有独立贴图，共用 Body 图集。
    只在同形态前缀内找，且优先带 Body 的 stem，绝不跨形态乱配。"""
    pre = form_prefix(mesh)
    if len(pre.split('_')) < 3:
        pre = main_prefix(tex)      # 网格名没有资源前缀时，用包内主前缀
    cands = [s for s in tex if s.startswith(pre) and ('D' in tex[s])]
    if not cands:
        return None, 'none'
    body = [s for s in cands if s.lower().endswith('_body') or '_body_' in s.lower()]
    pool = body or cands
    best = max(pool, key=lambda s: len(os.path.commonprefix([s, mesh])))
    return best, ('fallback_body' if body else 'fallback_form')


def resolve_d_stem(stem, tex):
    """命中 stem 但只有法线/遮罩、没有漫反射时，找同尾名的兄弟 stem 借 D。

    血案（3200015213 王昭君）：`15213_WangZhaoJun_Leg` 这个 stem 只有 Mask 和 N，
    漫反射放在裸名 `Leg` 里，结果两条腿渲成纯白。`Leg2` 同理，而且它的 N 也是
    走 `..._Leg`（mesh_extends_stem），说明美术就是「腿的 D 用通用 Leg 图，
    N/Mask 用带前缀的那张」。所以按「尾名」找 D 是对的。

    只借 D，不换整个 stem——N/Mask/E 仍用原 stem 的，避免把法线也换错。
    """
    m = tex.get(stem) or {}
    if 'D' in m or 'D2' in m:
        return stem
    tok = stem.split('_')[-1]
    cands = [tok]
    base = re.sub(r'\d+$', '', tok)          # Leg2 → Leg
    if base != tok and len(base) >= 3:
        cands.append(base)
    for t in cands:
        for s in tex:
            if s.lower() == t.lower() and ('D' in tex[s] or 'D2' in tex[s]):
                return s
    return stem


# ---------------- 图像 ----------------

def embed_png(bin_, png_path, flip=True):
    """返回 (png_bytes, w, h)；flip 时用 PIL 上下翻转（Unity UV 原点在左下）"""
    import io
    from PIL import Image
    im = Image.open(png_path)
    w, h = im.size
    if flip:
        im = im.transpose(Image.FLIP_TOP_BOTTOM)
    buf = io.BytesIO()
    im.save(buf, format='PNG', optimize=False)
    return buf.getvalue(), w, h


def add_image(js, bin_, png_bytes, sampler):
    bin_ = bin_ + b'\x00' * ((-len(bin_)) % 4)
    off = len(bin_)
    bin_ = bin_ + png_bytes
    js['bufferViews'].append({'buffer': 0, 'byteOffset': off,
                              'byteLength': len(png_bytes), 'name': 'tex'})
    bv = len(js['bufferViews']) - 1
    js['images'].append({'bufferView': bv, 'mimeType': 'image/png'})
    img = len(js['images']) - 1
    js['textures'].append({'sampler': sampler, 'source': img})
    return bin_, len(js['textures']) - 1


def read_uvs(js, bin_, prim):
    """取该图元的 TEXCOORD_0（Unity UV，v 向上）"""
    attrs = prim.get('attributes') or {}
    if 'TEXCOORD_0' not in attrs:
        return None
    a = js['accessors'][attrs['TEXCOORD_0']]
    bv = js['bufferViews'][a['bufferView']]
    off = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    stride = bv.get('byteStride') or 8
    out = []
    for k in range(a['count']):
        p = off + k * stride
        out.append(struct.unpack_from('<ff', bin_, p))
    return out


def uv_alpha_cov(png, uvs):
    """按网格实际 UV 采样漫反射贴图的透明比例（0..1）。

    为什么要按 UV 而不是整图：一张 1024 图集被 Skin/Skirt/YiFu 等十几件共用，
    图集里大片留白是透明的，整图统计会得出 cov≈0.6 → 全部判成 BLEND，
    结果衣服和身体一起发透、像没穿。按本网格的 UV 采样才是它真正用到的像素。
    """
    try:
        from PIL import Image as _I
        im = _I.open(png).convert('RGBA')
        A = im.getchannel('A')
        W, H = A.size
        if A.getextrema()[0] == 255:
            return 0.0
        px = A.load()
        bad = 0
        n = 0
        step = max(1, len(uvs) // 2000)
        for i in range(0, len(uvs), step):
            u, v = uvs[i]
            x = int((u % 1.0) * (W - 1))
            y = int((1.0 - (v % 1.0)) * (H - 1))     # Unity v 向上 → 图像 y 向下
            if px[x, y] < 250:
                bad += 1
            n += 1
        return (bad / n) if n else 0.0
    except Exception:
        return 0.0


def alpha_mode(cov):
    if cov is None or cov <= 0.0005:
        return 'OPAQUE', None
    if cov < 0.40:
        return 'MASK', 0.5
    return 'BLEND', None


def emissive_strength(png):
    """返回 Em 通道的平均亮度（0..1）。

    部分包的 Em 是整张纯白的占位图（实测 1506_HanXin_Face_Em mean=1.000），
    直接配 emissiveFactor=1 会把整张脸渲成自发光白板——五官全没。
    同包的 Body_Em 反而是 mean=0.002 的正常黑底遮罩，说明「白」不是自发光语义，
    而是「该部件无自发光」。所以亮度接近 1 时就不接 emissive。
    """
    try:
        from PIL import Image as _I
        im = _I.open(png).convert('RGB')
        im.thumbnail((128, 128))
        px = list(im.getdata())
        if not px:
            return 0.0
        return sum((r + g + b) / 3.0 for r, g, b in px) / (len(px) * 255.0)
    except Exception:
        return 0.0


# ---------------- 主流程 ----------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--glb', required=True)
    ap.add_argument('--tex', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--alias', default=None, help='JSON: {"网格名": "贴图stem"}')
    ap.add_argument('--no-embed', action='store_true')
    ap.add_argument('--no-flip', action='store_true')
    ap.add_argument('--report', default=None)
    a = ap.parse_args()

    js, bin_ = read_glb(a.glb)
    rows = load_inventory(a.tex)
    tex, _, dropped = index_textures(rows)
    alias = json.load(open(a.alias, encoding='utf-8')) if a.alias else {}

    js.setdefault('materials', [])
    js.setdefault('textures', [])
    js.setdefault('images', [])
    js.setdefault('samplers', [])
    js.setdefault('bufferViews', [])
    js.setdefault('buffers', [{'byteLength': 0}])

    if not js['samplers']:
        js['samplers'].append({'magFilter': 9729, 'minFilter': 9987,
                               'wrapS': 10497, 'wrapT': 10497})
    sampler = 0
    js['materials'] = [{'name': 'M_default', 'doubleSided': True,
                        'pbrMetallicRoughness': {'metallicFactor': 0.0,
                                                 'roughnessFactor': 0.8}}]
    js['textures'] = []
    js['images'] = []
    BIN = [bin_]

    rep = {'glb': a.glb, 'tex': a.tex, 'parts': [], 'unmatched': [], 'warn': [],
           'dup_dropped': dropped}
    mat_cache = {}
    if dropped:
        print('  ! 同名同通道贴图 %d 张被先到者顶掉（明细见 report.dup_dropped）' % len(dropped))

    def build_mat(stem, force_blend=False, uvs=None):
        """同一 stem 只建一份材质；返回 material index

        uvs 给了就按网格实际 UV 采样算 alpha，否则退回整图统计。
        注意缓存键要带 alpha 结论——同 stem 被多件共享时（主体大图集），
        各件 UV 落在图集不同区域，透明与否可能不一样，不能只按 stem 缓存。
        """
        # 先按 UV 判 alpha，再决定缓存键
        _mats = tex.get(stem) or {}
        _dstem = resolve_d_stem(stem, tex)
        _dmats = tex.get(_dstem) or _mats
        _d = _dmats.get('D') or _dmats.get('D2')
        if _d and uvs:
            cov = uv_alpha_cov(_d['png'], uvs)
            _d['alpha_coverage'] = cov
            _d['alpha_source'] = 'uv'
        else:
            cov = _d.get('alpha_coverage') if _d else 0.0
            if _d and (cov is None or cov < 0):
                try:
                    from PIL import Image as _I
                    _a = _I.open(_d['png']).convert('RGBA').getchannel('A')
                    _a = _a.resize((128, 128))
                    cov = sum(1 for v in _a.getdata() if v != 255) / 16384.0
                    _d['alpha_coverage'] = cov
                except Exception:
                    cov = 0.0
        _mode, _ = alpha_mode(cov)
        key = (stem, force_blend, 'BLEND' if force_blend else _mode)
        if key in mat_cache:
            return mat_cache[key]
        mats = _mats
        d = _d
        n = mats.get('N')
        e = mats.get('E')
        mat = {'name': 'M_' + stem.replace('15703_', '').replace('BuZhiHuoWu_', ''),
               'doubleSided': True,
               'pbrMetallicRoughness': {'metallicFactor': 0.0,
                                        'roughnessFactor': 0.85}}
        mode, cutoff = alpha_mode(cov)
        if force_blend:
            mode, cutoff = 'BLEND', None
        mat['alphaMode'] = mode
        if cutoff is not None:
            mat['alphaCutoff'] = cutoff
        info = {'alpha': mode, 'alpha_cov': cov,
                'skipped': sorted(set(mats.keys()) - {'D', 'D2', 'N', 'E'})}
        if d and not a.no_embed:
            pb, w, h = embed_png(BIN[0], d['png'], not a.no_flip)
            BIN[0], ti = add_image(js, BIN[0], pb, sampler)
            mat['pbrMetallicRoughness']['baseColorTexture'] = {'index': ti}
            info['base'] = os.path.basename(d['png'])
        if n and not a.no_embed:
            pb, w, h = embed_png(BIN[0], n['png'], not a.no_flip)
            BIN[0], ti = add_image(js, BIN[0], pb, sampler)
            mat['normalTexture'] = {'index': ti, 'scale': 1.0}
            info['normal'] = os.path.basename(n['png'])
        if e and not a.no_embed:
            es = emissive_strength(e['png'])
            if es < 0.95:
                pb, w, h = embed_png(BIN[0], e['png'], not a.no_flip)
                BIN[0], ti = add_image(js, BIN[0], pb, sampler)
                mat['emissiveTexture'] = {'index': ti}
                mat['emissiveFactor'] = [1.0, 1.0, 1.0]
                info['emissive'] = os.path.basename(e['png'])
                info['emissive_mean'] = round(es, 3)
            else:
                info['emissive_skipped'] = 'Em 近似纯白(%.2f)，按占位遮罩跳过' % es
        js['materials'].append(mat)
        mat_cache[key] = (len(js['materials']) - 1, info)
        return mat_cache[key]

    for mesh in js.get('meshes', []):
        mname = mesh.get('name', '')
        base = norm_mesh(mname)
        stem0, how0 = match_stem(base, tex)
        if stem0 is None and base in alias:
            stem0, how0 = alias[base], 'alias'
        if stem0 is None:
            stem0, how0 = fallback_body(base, tex)
        rec = {'mesh': mname, 'stem': stem0, 'matched_by': how0, 'prims': []}
        soft_blend = '_Alpha' in mname      # 名字带 Alpha 的件是叠加层，必须 BLEND

        for pi, pr in enumerate(mesh['primitives']):
            stem, how = stem0, how0
            a1 = alias.get('%s#%d' % (base, pi))
            if a1:                          # 按子网格单独指定（共用贴图集的多件）
                stem, how = a1, 'alias_prim'
            if stem is None:
                pr['material'] = 0
                rec['prims'].append({'i': pi, 'stem': None})
                continue
            mi, info = build_mat(stem, soft_blend, read_uvs(js, bin_, pr))
            pr['material'] = mi
            rec['prims'].append({'i': pi, 'stem': stem, 'mat': mi,
                                 'base': info.get('base'), 'alpha': info['alpha']})

        got = [x['stem'] for x in rec['prims'] if x.get('stem')]
        if not got:
            rep['unmatched'].append(mname)
        else:
            rec['stem'] = got[0]
            if len(set(got)) > 1:
                rec['stem'] = '%d 个子网格各接一张' % len(set(got))
            rec['alpha'] = rec['prims'][0].get('alpha') if rec['prims'] else None
            rec['channels'] = sorted((tex.get(got[0]) or {}).keys())
        rep['parts'].append(rec)

    bin_ = BIN[0]
    js['buffers'][0]['byteLength'] = len(bin_) + ((-len(bin_)) % 4)
    write_glb(a.out, js, bin_)

    rep['ok'] = sum(1 for p in rep['parts'] if p.get('stem'))
    rep['total'] = len(js.get('meshes', []))
    if a.report:
        json.dump(rep, open(a.report, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    for p in rep['parts']:
        print('  %-44s → %-38s %-16s %-6s %s'
              % (p['mesh'][:44], str(p.get('stem') or '')[-38:], p.get('matched_by') or '',
                 p.get('alpha') or '-', ','.join(p.get('channels') or [])))
    print('贴图绑定 %d/%d  未匹配 %d  材质 %d  → %s'
          % (rep['ok'], rep['total'], len(rep['unmatched']),
             len(js['materials']), a.out))


if __name__ == '__main__':
    main()
