# -*- coding: utf-8 -*-
"""infer_report.py —— 把 batch_scan.py 的统计结果推断成「包里大概是什么」

输入：
  ../提取输出/_scan_unknown/scan_unknown_raw.csv   （batch_scan.py 输出）
  ../提取输出/_scan_unknown/_unpack_index.json     （解包结果）
输出：
  ../提取输出/_scan_unknown/scan_unknown.csv        （全量非标准包，含推断）
  ../提取输出/_scan_unknown/非标准包内容推断报告.md
"""
import os, re, csv, json, collections

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
DB = os.path.join(ROOT, 'db库')
OUT = os.path.join(ROOT, '提取输出', '_scan_unknown')
RAW = os.path.join(OUT, 'scan_unknown_raw.csv')
IDX = os.path.join(OUT, '_unpack_index.json')
CSV_OUT = os.path.join(OUT, 'scan_unknown.csv')
MD_OUT = os.path.join(OUT, '非标准包内容推断报告.md')

# 角色判据收紧：单独 _High/_Mid 会误命中 CombinedMesh_xxx_high 等场景物件，
# 必须与身体部位/英雄名同现才算角色特征。
CHAR_HINT = ('Body_', 'Face_', 'Hair_', 'Sleeve_', 'Skirt_', 'Head_',
             'PVPMonster', 'DaQiao', 'JiaLuo', 'Xishi', 'Mst_', '_Show')
FX_HINT = ('CPmj', 'cpmj', 'CPgt', 'CPdr', 'CPxs', 'CPqds', 'CPGQ', 'CPhz',
           'cphgz', 'vfx', 'ms_', '_ZS_', '特效')

# 角色部件命名规律：<英雄码>_<拼音>_<部件>_<Low/Mid/High>，或 Hero_/Mst_ 前缀。
# 场景合并网格 (CombinedMesh/IMD/PGD...) 与特效 (ms_/UX_ms) 必须排除，否则误判。
NON_CHAR_PREFIX = ('combinedmesh', 'imd', 'pgd', 'pjd', 'pts', 'dk_m', 'artblock',
                   'v1_01', 'ms_', 'ux_ms', 'm_fx', 'plane', 'tutorial', 'object',
                   'cylinder', 'light', '1v1_', 'jgc_m', 'hero_fx')
CHAR_WORDS = ('body', 'face', 'hair', 'sleeve', 'skirt', 'head', 'qunzi', 'jijia',
              'weapon', 'shizhi', '_show', 'hero_', 'mst_', 'pvpmonster')


def is_char_name(n):
    s = n.lower().strip()
    if s.startswith(NON_CHAR_PREFIX):
        return False
    # 英雄部件：<英雄码>_<拼音>_..._<Low|Mid|High>（排除 100_PJD_..._mid 这类场景网格）
    if re.match(r'^\d{3,5}_[a-z]+.*_(low|mid|high)$', s) and not any(
            w in s for w in ('pjd', 'pgd', 'imd', 'plant', 'tree', 'bush', 'grass',
                             'jungle', 'terrain', 'combined', 'artblock', 'river')):
        return True
    return any(w in s for w in CHAR_WORDS)
UI_HINT = ('Icon', 'UI_', 'Flag', 'Emblem', 'Logo', 'Btn', 'Panel')
TOWER_HINT = ('Tower', 'Defence', 'Defense', 'Jianta', 'Paota')
SCENE_HINT = ('PGD_', 'SWT_', 'PJD_', 'PTS01', 'DK_M', 'IMD', 'CombinedMesh',
              'ArtBlock', 'V1_01', 'Terrain', 'Jungle', 'Grass', 'Bush', 'Tree',
              'Stone', 'Wall', 'River', 'Plane', 'Tutorial', 'Trainning',
              'Base', 'Decal', 'LOD', 'YeQu', 'Scene', 'Props')


def db_size(p):
    return sum(os.path.getsize(os.path.join(r, f))
               for r, ds, fs in os.walk(p) for f in fs if f.endswith('.db')) / 1048576.0


def all_targets():
    out = []
    for d in sorted(os.listdir(DB)):
        p = os.path.join(DB, d)
        if not os.path.isdir(p) or d.startswith('.') or re.match(r'^32000\d{5}$', d):
            continue
        out.append((d, db_size(p)))
    return out


HERO_CN = {
    'DaJi': '妲己', 'YingZheng': '嬴政', 'SunShangXiang': '孙尚香', 'LiuChan': '刘禅',
    'GaoJianLi': '高渐离', 'JingKe': '荆轲', 'Jingk': '荆轲', 'CaoCao': '曹操',
    'DiRenJie': '狄仁杰', 'XiaHouDun': '夏侯惇', 'ZhenJj': '甄姬',
    'ZhuangZhou': '庄子', 'GongBenWuZang': '宫本武藏', 'MaKeBoLuo': '马可波罗',
    'XiShi': '西施', 'DaQiao': '大乔', 'JiaLuo': '伽罗', 'PVPMonster': 'PVP野怪',
    'Mst': '怪物', 'HeiYao': '黑曜', 'Bingxianwizard': '冰霜法师',
    'Jing': '荆轲', 'JinKe': '荆轲', 'ZhaoYun': '赵云', 'LiBai': '李白',
    'DiaoChan': '貂蝉', 'LvBu': '吕布', 'ZhouYu': '周瑜', 'HanXin': '韩信',
    'WangZhaoJun': '王昭君', 'HuaMuLan': '花木兰', 'SunWuKong': '孙悟空',
    'YuJi': '虞姬', 'CaiWenJi': '蔡文姬', 'XiaoQiao': '小乔', 'DianWei': '典韦',
    'GuanYu': '关羽', 'LiuBei': '刘备', 'YaSeWang': '亚瑟', 'SunBin': '孙膑',
    'LanLingWang': '兰陵王', 'WuZeTian': '武则天', 'ZhuGeLiang': '诸葛亮',
    'DongFangYao': '东方曜', 'BaiLiShouYue': '百里守约', 'BaiLiXuanCe': '百里玄策',
    'ShangGuanWanEr': '上官婉儿', 'SunCe': '孙策', 'LvMeng': '吕蒙',
    'DunShan': '盾山', 'Yao': '瑶', 'YunZhongJun': '云中君', 'MiLaiDi': '米莱狄',
    'JinChan': '金蝉', 'GongShuBan': '鲁班', 'GonShuBan': '鲁班', 'PangTong': '庞统',
}


def guess_hero(names):
    for n in names:
        m = re.match(r'^(\d{3,5})_([A-Za-z]+)', n)
        if m and is_char_name(n):
            p = m.group(2)
            return '%s(%s)' % (HERO_CN.get(p, p), p)
    for n in names:
        m = re.match(r'^(Hero|Mst|PVPMonster)_([A-Za-z]+)', n, re.I)
        if m:
            p = m.group(2)
            return '%s(%s)' % (HERO_CN.get(p, p), p)
    return ''


def base_type(detail):
    """把「角色模型 · 1093_DaJi_201_Low（混合场景）」归并成「角色模型」"""
    return detail.split(' · ')[0].split('（')[0]


def describe(row):
    """根据类计数 + Mesh 名推断「包里大概是什么」，返回 (细化类型, 说明, 是否可导出)"""
    kind = row.get('kind', '未知')
    names = row.get('names', '')
    hints = [n for n in names.split(';') if n]
    mesh = int(row.get('mesh') or 0)
    smr = int(row.get('smr') or 0)
    anim = int(row.get('anim') or 0)
    tex = int(row.get('tex') or 0)
    mb = float(row.get('mb') or 0)
    exportable = '是' if mesh > 0 and smr > 0 else '否'

    if kind in ('超大包-未解包', '解包失败', '未解出网格', '配置/索引包'):
        return kind, row.get('note', ''), '否'

    def pick(keys):
        return [n for n in hints if any(k.lower() in n.lower() for k in keys)]

    # 指南 2.2：只有 SMR 没有 Mesh = 跨文件引用，判缺模型而不是空包
    if mesh == 0 and smr > 0:
        return '仅骨架/缺模型', '有 %d 个蒙皮渲染器但包内 0 Mesh，网格在别的文件或未下发' % smr, '否'
    if mesh == 0 and smr == 0:
        if anim > 0:
            return '动画数据', '%d 个动画片段、无网格' % anim, '否'
        if tex > 0:
            return '贴图资源', '%d 张贴图、无网格' % tex, '否'
        return '空包/配置', '%.2fMB，无 Mesh / SMR' % mb, '否'

    ch = [n for n in hints if is_char_name(n)] or pick(CHAR_HINT)
    fx, sc, ui, tw = (pick(FX_HINT), pick(SCENE_HINT), pick(UI_HINT), pick(TOWER_HINT))
    score = {'场景': len(sc), '特效': len(fx), '角色': len(ch),
             '图标': len(ui), '塔': len(tw)}
    ranked = sorted(score.items(), key=lambda x: -x[1])
    primary, top = ranked[0]
    second, second_n = ranked[1]
    feat = ' '.join('%s×%d' % (k, v) for k, v in ranked if v)
    mixed = second_n >= max(2, top * 0.5)

    # 角色模型必须有蒙皮 + 网格 + 足够比例的身体/英雄特征，
    # 避免把含一两个野怪部件的场景包误判成角色包
    total = max(1, len(hints))
    ratio = len(ch) / total
    if smr >= 5 and mesh > 0 and len(ch) >= 3 and ratio >= 0.30:
        tag = '角色模型'
        if ch:
            tag += ' · ' + re.sub(r'_(Body|Face|Hair|Head)(_.*)?$', '', ch[0])[:32]
        if mixed:
            tag += '（混合%s）' % (primary if primary != '角色' else second)
        return tag, 'Mesh %d / SMR %d；%s' % (mesh, smr, feat), exportable
    if smr >= 5 and mesh > 0 and len(ch) >= 1:
        return ('疑似角色部件包' + ('（混合%s）' % primary if primary != '角色' else ''),
                'Mesh %d / SMR %d；仅少量角色部件名，%s' % (mesh, smr, feat), exportable)
    if primary == '塔' and top:
        return '防御塔', '%s；含 %s' % (feat, tw[0][:32]), exportable
    if primary == '图标' and top:
        return '图标/UI', '%s；含 %s' % (feat, ui[0][:32]), exportable
    if primary == '特效' and top:
        return '技能/场景特效' + ('（混合%s）' % second if mixed else ''), \
               '%s；形如 %s' % (feat, fx[0][:36]), exportable
    if primary == '场景' and top:
        return '场景/地图部件' + ('（混合%s）' % second if mixed else ''), \
               '%s；形如 %s' % (feat, sc[0][:36]), exportable
    if smr > 0 and mesh > 0:
        return '含蒙皮网格的混合包', 'Mesh %d / SMR %d；%s' % (mesh, smr, feat or '无显著命名特征'), exportable
    if smr == 0 and mesh > 0:
        return '静态模型/物件', '%d 个网格、无蒙皮；%s' % (mesh, feat or '无显著命名特征'), '否'
    return '未知', '网格 %d / SMR %d；%s' % (mesh, smr, feat), exportable


def main():
    # 解包器按 db 文件名命名输出目录，个别包与包目录名不同（db库/1 -> rebuild 在 1_1/）
    ALIAS = {'1_1': '1'}

    raw = {}
    if os.path.exists(RAW):
        with open(RAW, encoding='utf-8-sig') as f:
            for r in csv.DictReader(f):
                r['pkg'] = ALIAS.get(r['pkg'], r['pkg'])
                raw[r['pkg']] = r
    idx = {}
    for fn in sorted(os.listdir(OUT)):
        if fn.startswith('_unpack_index') and fn.endswith('.json'):
            try:
                idx.update(json.load(open(os.path.join(OUT, fn), encoding='utf-8')))
            except Exception:
                pass

    rows = []
    for pkg, mb in all_targets():
        if pkg in raw:
            r = dict(raw[pkg])
            r['mb'] = r.get('mb') or round(mb, 2)
        else:
            info = idx.get(pkg, {})
            err = info.get('err', '')
            if 'sf' in info and info['sf'] == 0:
                kind, note = '未解出网格', '%.0fMB，解包成功但容器里没识别出 SF blob（格式特殊）' % mb
            elif mb > 100:
                kind, note = '超大包-未解包', '%.0fMB，按指南跳过（>100MB 解不动）' % mb
            elif 'no db pair' in err:
                kind, note = '配置/索引包', '无成对 .db（索引或配置目录），非模型资源包'
            elif err:
                kind, note = '解包失败', err[:70]
            else:
                kind, note = '未解出网格', '%.2fMB，解包后无可用 Mesh' % mb
            r = {'pkg': pkg, 'mb': round(mb, 2), 'sf': 0, 'mesh': 0, 'smr': 0,
                 'meshfilter': 0, 'anim': 0, 'tex': 0, 'mat': 0,
                 'kind': kind, 'hint': '', 'names': '', 'note': note}
        detail, note, exportable = describe(r)
        r['detail'] = detail
        if not r.get('note') or r['note'] == note:
            r['note'] = note
        else:
            r['note'] = r['note'] + '；' + note
        r['exportable'] = exportable
        r['hero'] = guess_hero([n for n in r.get('names', '').split(';') if n])
        rows.append(r)

    cols = ['pkg', 'mb', 'sf', 'mesh', 'smr', 'meshfilter', 'anim', 'tex', 'mat',
            'kind', 'detail', 'hero', 'exportable', 'note', 'hint', 'names']
    with open(CSV_OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow(r)

    c = collections.Counter(base_type(r['detail']) for r in rows)
    # 指南验收标准：疑似角色模型 = SMR >= 5 且 Mesh > 0（无论 batch_scan 判成什么）
    suspected = [r for r in rows if int(r.get('smr') or 0) >= 5 and int(r.get('mesh') or 0) > 0]
    exportable = [r for r in rows if r['exportable'] == '是']

    lines = []
    lines.append('# 王者荣耀 db 库 · 非标准命名包内容推断报告')
    lines.append('')
    lines.append('> 生成命令：`python batch_scan.py --root .../提取输出/_scan_unknown --out scan_unknown_raw.csv` '
                 '→ `python infer_report.py`')
    lines.append('> 推断依据：SerializedFile 类计数 + Mesh 名特征（见 `解码指南.md` 第 2 节）。'
                 '未建模型、未解析动画。')
    lines.append('> 大包已全部解包（共 27 个 >100MB 的包，最大 1.36GB 用时 71 秒）；'
                 '但 batch_scan.py 每包只读前 40 个 SF，大包有上千 SF，'
                 '其 mesh/smr 计数只是抽样下限，分类可能偏保守。')
    lines.append('')
    lines.append('## 一、总览')
    lines.append('')
    lines.append('- 非标准包总数：**%d** 个（已排除 `^32000\\d{5}$` 的标准英雄皮肤包）' % len(rows))
    lines.append('- 成功解出网格并给了明确类型：**%d** 个' % sum(1 for r in rows if r['mesh'] != '0' or r['smr'] != '0'))
    lines.append('- 数据齐全（Mesh>0 且 SMR>0）：**%d** 个（仅表示网格与蒙皮在同一包内，'
                 '未实际导出 glb 验证；指南 3.4 记录的「网格/动画绑两套骨架」仍可能发生）' % len(exportable))
    lines.append('- 疑似/确认角色模型：**%d** 个' % len(suspected))
    lines.append('')
    lines.append('| 推断类型 | 数量 |')
    lines.append('|---|---:|')
    for k, v in c.most_common():
        lines.append('| %s | %d |' % (k, v))
    lines.append('')

    lines.append('## 二、疑似角色模型清单（SMR≥5 且 Mesh>0，重点）')
    lines.append('')
    if suspected:
        lines.append('| 包名 | 大小 | 英雄/角色 | Mesh | SMR | 推断 | 线索 | 可导出 |')
        lines.append('|---|---:|---|---:|---:|---|---|---|')
        for r in suspected:
            lines.append('| %s | %sMB | %s | %s | %s | %s | %s | %s |' %
                         (r['pkg'], r['mb'], r.get('hero', ''), r['mesh'], r['smr'],
                          r['detail'], (r['hint'] or r['note']).replace('|', '/')[:60], r['exportable']))
    else:
        lines.append('未发现满足「SMR≥5 且 Mesh>0」的角色模型包。')
    lines.append('')

    # 命名规律：指南只排除 ^32000\d{5}$，但 320+英雄码+皮肤码 的扩展命名包同样装角色模型
    def pkg_group(p):
        if re.match(r'^320\d{7}$', p):
            return '320扩展命名英雄皮肤包'
        if p.startswith('300100'):
            return '300100 共享部件包'
        if p.startswith('305000'):
            return '305000 系列包'
        if p.isdigit():
            return '其它纯数字包'
        return '其它'

    groups_all = collections.Counter(pkg_group(r['pkg']) for r in rows)
    groups_ch = collections.Counter(pkg_group(r['pkg']) for r in suspected)
    lines.append('## 三、命名规律：角色模型藏在哪')
    lines.append('')
    lines.append('指南的排除规则是 `^32000\\d{5}$`，但实测发现 **320 + 英雄码 + 皮肤码** 的扩展命名包'
                 '（如 `3205310303` 含 `53102_Jing`）也装英雄皮肤，只是命名规则不同。')
    lines.append('')
    lines.append('| 包命名族 | 包总数 | 其中疑似角色 |')
    lines.append('|---|---:|---:|')
    for k, v in groups_all.most_common():
        lines.append('| %s | %d | %d |' % (k, v, groups_ch.get(k, 0)))
    lines.append('')
    hidden = [r for r in suspected if pkg_group(r['pkg']) != '320扩展命名英雄皮肤包']
    lines.append('### 非 320 扩展命名的疑似角色包（%d 个，更值得关注）' % len(hidden))
    lines.append('')
    lines.append('| 包名 | 大小 | 英雄/角色 | Mesh | SMR | 推断 |')
    lines.append('|---|---:|---|---:|---:|---|')
    for r in hidden:
        lines.append('| %s | %sMB | %s | %s | %s | %s |' %
                     (r['pkg'], r['mb'], r.get('hero', ''), r['mesh'], r['smr'], r['detail']))
    lines.append('')

    lines.append('## 四、缺模型（只有骨架）的包')
    lines.append('')
    skel = [r for r in rows if r['detail'] == '仅骨架/缺模型']
    lines.append('共 %d 个。这些包有蒙皮渲染器但包内没有 Mesh，按指南直接判「缺模型」，不要硬解。' % len(skel))
    lines.append('前 30 个：' + '、'.join('%s(%sMB,%s SMR)' % (r['pkg'], r['mb'], r['smr']) for r in skel[:30]))
    lines.append('')

    lines.append('## 五、超大包 / 失败包')
    lines.append('')
    big = [r for r in rows if r['detail'] in ('超大包-未解包', '解包失败')]
    lines.append('共 %d 个（>100MB 按指南跳过）。清单：' % len(big))
    lines.append('')
    lines.append('| 包名 | 大小 | 说明 |')
    lines.append('|---|---:|---|')
    for r in big:
        lines.append('| %s | %sMB | %s |' % (r['pkg'], r['mb'], r['note'][:80]))
    lines.append('')

    lines.append('## 六、全部包逐包推断（%d 条）' % len(rows))
    lines.append('')
    lines.append('完整机器可读结果见同目录 `scan_unknown.csv`；下表给出每个包的推断与关键线索。')
    lines.append('')
    lines.append('| 包名 | 大小MB | Mesh | SMR | 动画 | 推断类型 | 依据线索 |')
    lines.append('|---|---:|---:|---:|---:|---|---|')
    for r in rows:
        clue = (r['hint'] or r['note']).replace('|', '/')[:70]
        lines.append('| %s | %s | %s | %s | %s | %s | %s |' %
                     (r['pkg'], r['mb'], r['mesh'], r['smr'], r['anim'], r['detail'], clue))
    lines.append('')

    with open(MD_OUT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print('写出 %s（%d 行）' % (CSV_OUT, len(rows)))
    print('写出 %s' % MD_OUT)
    print('分类统计:')
    for k, v in c.most_common():
        print('  %-18s %d' % (k, v))


if __name__ == '__main__':
    main()
