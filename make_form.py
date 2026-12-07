# -*- coding: utf-8 -*-
"""make_form.py —— 按「形态」出成品：一套装扮一个 GLB，绝不混装

为什么需要这个脚本
------------------
展示类资产的存放方式比想象的分散：

    骨架 + SMR 绑定   →  <资源号>01/02 这类「展示包」（例：3201910602）
    网格本体           →  共享网格库 3200000000（几十 GB，几百个角色混在一起）

也就是说**一套人物被拆到了两个包里**，单包导出必然缺件。而共享库里又同时躺着
同一角色的多套装扮（本体 / 星元 / 限定），以及别的角色的部件。

所以这里的核心不是「怎么导」，而是**怎么把属于同一套的东西挑干净**：
  · 归属判据用 SMR 的名字（SMR 就是「这套装扮用了哪些网格」的权威清单）
  · 共享库里只认 SMR 点名过的网格，其余一律不要
  · 名字里的形态段（`_002_` 这种）作为兜底和分组依据

用法
----
    python make_form.py --db <db库> --out <输出目录> _1910602 19106 19106_002
    python make_form.py --db <db库> --out <输出目录> --spec spec.json

一次可以给多组，每组产出一个 GLB；组之间互不影响。
"""
import os
import re
import sys
import json
import glob
import time
import argparse
import collections

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import t_sf
import kdb_nodes as KN
import kdb_unpack
from g_glb import MergedScene, decode_smr
from g_glb_v4 import collect_parts, lo32

# 世界坐标轴：这批网格是 Z-up，出 GLB 要换成 Y-up 再做 X 镜像
def zup_to_gltf(v):
    """(x,y,z) → (-x, z, -y)。等价于先 Z-up→Y-up 再 X 镜像。"""
    return (-v[0], v[2], -v[1])


def _go_name_of(sf, o):
    """从渲染器对象的原始字节取它挂的 GameObject 名（m_GameObject 恒为第一个字段）。

    不读 typetree：这批包的渲染器 typetree 会抛 `Expected to read N bytes`，
    但「+4 处是 GameObject 的 pathID」这条在所有版本上都成立。
    """
    import struct
    try:
        raw = o.get_raw_data()
    except Exception:
        return None
    if len(raw) < 12:
        return None
    go = struct.unpack_from('<q', raw, 4)[0]
    if not go:
        return None
    for pid, oo in sf.objects.items():
        if pid == go and oo.class_id == 1:
            try:
                return oo.read().m_Name
            except Exception:
                return None
    return None


# ────────────────────────────────────────────── 形态号解析 ────────────────

FORM_RE = re.compile(r'^(\d{3,6})_(\w+?)_(?:.*?_)?(\d{2,3})_(?:High|Mid|Low)')


def parse_form(name):
    """从网格/SMR 名里取 (资源号, 形态号)。取不到形态号返回 None。

    `19106_DaQiao_002_BJ_07_High`  → ('19106', '002')
    `19106_DaQiao_High`            → ('19106', None)   本体
    `19106_DaQiao_YiFu_002_High`   → ('19106', '002')
    """
    m = FORM_RE.match(name)
    if m:
        return m.group(1), m.group(3)
    m2 = re.match(r'^(\d{3,6})_(\w+?)_', name)
    return (m2.group(1), None) if m2 else (None, None)


def is_scene_piece(name):
    """场景装饰件（背景楼/云/树/地台）不算人物本体。"""
    low = name.lower()
    return any(k in low for k in ('_bj_', 'bj_0', 'far', 'cloud', 'building',
                                  '_floor', '_tree', '_sky', '_langhua',
                                  '_shitou', '_shu_', '_smoke', '_yun_'))


# ────────────────────────────────────────────── 包定位 ────────────────────

def list_pkgs(db_root):
    return sorted(d for d in os.listdir(db_root)
                  if os.path.isdir(os.path.join(db_root, d)))


def find_show_packages(db_root, res_id):
    """找某资源号的展示包：<资源号>01 / <资源号>02 / 3200<后5位> 等。

    判据不靠猜文件名，靠**内容**：包里要同时有 SMR(137) 和 Transform(4)。
    但为了不扫全库（几十 GB），先用名字粗筛，再验证。
    """
    cands = []
    for d in list_pkgs(db_root):
        # 3201910602 / 3200019106 / 3200019104 这类都算候选
        if res_id in d or d.endswith(res_id[-3:]):
            cands.append(d)
    return cands


# ────────────────────────────────────────────── 单组产出 ──────────────────

def build_one(db_root, out_dir, res_id, form, mesh_pkgs, show_pkgs,
              anim_pkgs=None, verbose=True):
    """产出一套装扮的 GLB。

    res_id     : '19106'
    form       : '002' 或 None（本体）
    mesh_pkgs  : 网格来源包目录名列表（如 ['3200000000']）
    show_pkgs  : 骨架/SMR 来源包目录名列表（如 ['3201910602']）
    anim_pkgs  : 动画来源包目录名列表；None = 用 show_pkgs
    """
    from g_glb_v5 import export_glb_v5
    from g_anim_v4 import parse_clip
    tag = res_id if not form else '%s_%s' % (res_id, form)
    t0 = time.time()

    # ① 解包（有 .done 就跳过）
    for pkg in list(show_pkgs) + list(mesh_pkgs):
        pdir = os.path.join(db_root, pkg)
        if not os.path.isdir(pdir):
            raise SystemExit('包不存在: %s' % pdir)
        done = os.path.join(out_dir, pkg, '.done')
        if os.path.exists(done):
            continue
        kdb_unpack.unpack_pkg(pdir, out_dir, verbose=verbose)
        open(done, 'w').close()

    # ② 装载 SF
    #
    # 网格库可能上万只 SF（3200000000 有 8122 只，240MB）。全量 MergedScene 会把
    # 每个对象的 typetree 都走一遍，实测直接超时。所以分两步：
    #   1. 骨架包全装（它们是「场景」，Transform 树必须完整）；
    #   2. 网格包只装**含目标资源号**的 SF（先在原始字节里做一次廉价预筛）。
    # 预筛用字节搜索而不是解析，8 千只 SF 只要几秒。
    sfs = []
    for pkg in show_pkgs:
        G = os.path.join(out_dir, pkg, 'rebuild')
        for f in sorted(glob.glob(os.path.join(G, 'SF_*.bin'))):
            try:
                sfs.append(t_sf.load(f))
            except Exception:
                pass
    n_mesh_sf = 0
    n_mesh_hit = 0
    key = res_id.encode()
    for pkg in mesh_pkgs:
        G = os.path.join(out_dir, pkg, 'rebuild')
        for f in sorted(glob.glob(os.path.join(G, 'SF_*.bin'))):
            n_mesh_sf += 1
            try:
                with open(f, 'rb') as fh:
                    head = fh.read(1 << 20)      # 前 1MB 足够命中名字表
                    if key not in head:
                        fh.seek(0)
                        head = fh.read()
                        if key not in head:
                            continue
            except Exception:
                continue
            try:
                sfs.append(t_sf.load(f))
                n_mesh_hit += 1
            except Exception:
                pass
    if verbose:
        print('  SF 装载: 骨架包 %d 只 + 网格包 %d/%d 只（含 %s）'
              % (len(sfs) - n_mesh_hit, n_mesh_hit, n_mesh_sf, res_id))
    if not sfs:
        raise SystemExit('没有可用 SF')
    ssf = max(sfs, key=lambda s: sum(1 for o in s.objects.values() if o.class_id == 4))
    scene = MergedScene(ssf, sfs)

    # ③ 装配（collect_parts 已带跨 SF 兜底）
    skinned, static = collect_parts(sfs, scene=scene, verbose=False)

    # ④ 归属判定：**以 SMR 为权威，按资源号筛**
    #
    # SMR 就是「这套装扮用了哪些网格」的原始清单，比任何名字启发式都准。
    # 但展示包里 SMR 是**混着多个角色**的 —— 实测 3201910602 里同时有
    # 19106（大乔花嫁）、51004（孙策）、19116（大乔另一皮肤）三个角色的 SMR，
    # 因为那是个双人同框的展示场景。所以第一道筛是资源号，第二道才是形态号。
    #
    # form=None 表示「该资源号不带形态号的那一套」；form='002' 表示「带 002 的那一套」。
    smr_by_form = collections.defaultdict(set)
    smr_other = collections.Counter()      # 别的资源号，用于报告
    for sf in sfs:
        for pid, o in sf.objects.items():
            if o.class_id != 137:
                continue
            goname = _go_name_of(sf, o)
            if not goname:
                continue
            rid, fm = parse_form(goname)
            if rid != res_id:
                smr_other[rid or '?'] += 1
                continue
            smr_by_form[fm].add(goname)

    allow = smr_by_form.get(form, set())
    if not allow and form is not None:
        allow = None                       # 该形态没有 SMR（纯静态装扮）：退回名字匹配

    def belong(name):
        if allow is not None:
            return name in allow
        rid, fm = parse_form(name)
        if rid and rid != res_id:
            return False
        return (fm is None) if form is None else (fm == form)

    sk_all = list(skinned)
    skinned = [p for p in skinned if belong(p['name'])]
    if verbose:
        print('  SMR 分组(本资源号): %s   剔除其他资源号: %s'
              % ({str(k): len(v) for k, v in smr_by_form.items()}, dict(smr_other)))
        print('  形态筛选: 蒙皮 %d → %d（form=%s，白名单=%s）'
              % (len(sk_all), len(skinned), form or '本体',
                 len(allow) if allow is not None else '按名'))

    # ⑤ 静态件：只在拿到不到蒙皮件时启用（纯静态人物）
    static_keep = []
    if not skinned:
        static_keep = [p for p in static
                       if belong(p['name']) and not is_scene_piece(p['name'])]
        if verbose:
            print('  无蒙皮件，改用静态件 %d 个' % len(static_keep))

    # ⑥ 动画：从骨架包里抽 AnimationClip。多段片段里通常只有少数能落到本骨架上，
    #    parse 成功但一条通道都没过（clip_empty）的按原样如实跳过，不假装有动画。
    clips = []
    for pkg in (anim_pkgs or show_pkgs):
        adir = os.path.join(out_dir, pkg, 'anims')
        if not os.path.isdir(adir) or not os.listdir(adir):
            G = os.path.join(out_dir, pkg, 'rebuild')
            try:
                import subprocess as _sp
                _sp.run([sys.executable, os.path.join(HERE, 'extract_anims.py'), G, adir],
                        capture_output=True, timeout=180)
            except Exception:
                pass
        for f in sorted(glob.glob(os.path.join(adir, '*.anim.bin'))):
            try:
                raw = open(f, 'rb').read()
                L = int.from_bytes(raw[:4], 'little')
                nm = raw[4:4 + L].decode('utf-8', 'replace')
                if '_Scene_' in nm or nm.startswith('Scene'):
                    continue
                c = parse_clip(raw)
                if c['tracks']:
                    c['file'] = os.path.basename(f)
                    clips.append(c)
            except Exception:
                pass
    if verbose:
        print('  动画候选 %d 段' % len(clips))

    # ⑦ 导出
    out_glb = os.path.join(out_dir, '%s.glb' % tag)
    gltf = export_glb_v5(scene, skinned, static_keep, out_glb,
                         anim_clips=clips or None, only_human=False, verbose=verbose,
                         static_prefix=None)
    if verbose:
        print('  → %s  %.2f MB  meshes=%d anims=%d  %.1fs'
              % (out_glb, os.path.getsize(out_glb) / 1048576,
                 len(gltf.get('meshes', [])), len(gltf.get('animations', [])),
                 time.time() - t0))
    return out_glb


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True, help='db 库根目录')
    ap.add_argument('--out', required=True, help='输出目录')
    ap.add_argument('--spec', default=None, help='JSON: [{res,form,meshpkgs,showpkgs}]')
    ap.add_argument('specs', nargs='*', help='res:form:showpkg:meshpkg 形式')
    a = ap.parse_args()

    specs = []
    if a.spec:
        specs = json.load(open(a.spec, encoding='utf-8'))
    for s in a.specs:
        parts = s.split(':')
        specs.append({'res': parts[0],
                      'form': parts[1] if len(parts) > 1 and parts[1] != '-' else None,
                      'showpkgs': parts[2].split(',') if len(parts) > 2 else [],
                      'meshpkgs': parts[3].split(',') if len(parts) > 3 else ['3200000000']})
    if not specs:
        raise SystemExit('需要 --spec 或至少一个组定义')

    os.makedirs(a.out, exist_ok=True)
    for sp in specs:
        print('=== %s%s ===' % (sp['res'], '_' + sp['form'] if sp.get('form') else ' (本体)'))
        try:
            build_one(a.db, a.out, sp['res'], sp.get('form'),
                      sp.get('meshpkgs') or ['3200000000'],
                      sp.get('showpkgs') or [])
        except SystemExit as e:
            print('  ! %s' % e)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print('  ! %s: %s' % (type(e).__name__, e))


if __name__ == '__main__':
    main()
