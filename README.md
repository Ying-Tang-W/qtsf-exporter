# QTSF 资源导出器

从 Unity 打包的 QTSF 资源包（`.db` + `_0.db`）导出 **模型 + 真实蒙皮权重 + 骨架 + 原生动画 + 贴图** 为 glTF 2.0（GLB）的一套通用脚本。

不含任何骨名、部件名、资源名的硬编码；同一个包里的所有部件、骨骼、动画都在运行时自动发现。

---

## 1. 环境

```
Python 3.10+
pip install -r requirements.txt
```

Windows 需要 `ooz.dll`（已随仓库放在根目录，**必须和脚本同目录**）。
`ooz.dll` 是 Oodle 解压库的封装，负责解压包内用 Kraken/Mermaid/Leviathan 压缩的数据块。

**可选的两件外部工具**（不随仓库分发，用你自己的合法副本）：

| 工具 | 用途 | 环境变量 | 不装会怎样 |
|---|---|---|---|
| `Hok.Worker.exe` | 导出贴图（读原包资源表，`resS` 绑定才正确） | `HOK_WORKER` | 只能出模型/动画，没有贴图 |
| `blender.exe`（5.x 或 4.x） | 无头渲染验收 | `HOK_BLENDER` | 不能自动出预览图 |

```bash
set HOK_WORKER=D:\HOK BetaStudio\worker\Hok.Worker.exe
set HOK_BLENDER=D:\Blender Foundation\Blender 5.3\blender.exe
```

---

## 2. 流水线

```
资源包目录（<stem>.db + <stem>_0.db + <stem>_N.db）
        │
        │  kdb_unpack.py       B+ 树 + 节点表 → 还原 SerializedFile
        ▼
   <out>/<pkg>/rebuild/        一堆 SerializedFile
        │
        │  extract_anims.py    抽出 AnimationClip → *.anim.bin
        ▼
   <out>/<pkg>/anims/
        │
        │  make_hero.py        装部件 → 建骨架 → 解权重 → 写 glTF → 挂动画
        ▼
   成品.glb + 成品_manifest.json
        │
        │  worker_tex.py       用原包资源表导出贴图（resS 正解）
        │  bind_tex.py         贴图名↔网格名匹配 → PNG 内嵌进 GLB
        ▼
   成品贴图版.glb
```

批量化由 `scripts/batch_hero.py`（前三步）和 `scripts/batch_tex.py`（后两步）串起来。

### 2.1 解包

**推荐：走节点表**

```bash
python kdb_unpack.py --pkg <包目录> --out <输出目录>
python kdb_unpack.py --src <包目录的父目录> --out <输出根> --only <stem>,<stem>
```

走元数据卷的 B+ 树拿文件级真值（hash / size / 分块表），再按 `(block, page)` 定页拼字节。
**不依赖记录连续**，也不怕垃圾数据页。格式细节见 [`docs/容器层真相.md`](docs/容器层真相.md)。

旧的「自址链」路径保留作对照：

```bash
python runme.py <包目录> <输出目录>
python kdb_unpack.py --pkg <包目录> --out <输出目录> --legacy   # 同一条旧逻辑，产物口径统一
```

`<包目录>` 里要有 `<stem>.db` 和 `<stem>_0.db`（多卷包还会有 `_1.db`…，会自动拼）。
判据：元数据卷 = `<stem>.db`；数据卷 = `<stem>_<纯数字>.db`。目录里其它文件不是卷。

产物：

| 路径 | 内容 |
|---|---|
| `<输出目录>/<pkg>/rebuild/SF_*.bin` | 还原出的 SerializedFile（后续导出只读这里） |
| `<输出目录>/<pkg>/rebuild/_kdb_unpack.json` | 解包统计（节点/页/重复组/asm_bad 等） |
| `<输出目录>/rebuild/SF_*.bin` | （`runme.py` 路径）平铺布局 |
| `<输出目录>/rebuild/RS_*.bin` | 裸数据块，非 SerializedFile，导出时忽略 |
| `<输出目录>/OBJ/`、`<输出目录>/TEX/` | （仅 `runme.py`）全部网格 obj+mtl、全部贴图 PNG |
| `<输出目录>/manifest.csv` | （仅 `runme.py`）总清单 |

只要 SerializedFile、不要 OBJ/TEX 的快路径，用 `batch_unpack.py`（支持断点续跑）：

```bash
python batch_unpack.py --src <包根目录> --out <输出目录> [--only <stem>,...]
```

### 2.2 抽动画

```bash
python extract_anims.py <输出目录>/rebuild <输出目录>/anims
```

把 `rebuild` 里所有 `AnimationClip` 原样写成 `<SF名>_<pid>.anim.bin`，附 `_index.json`。
目录会递归扫描（解包常多套一层 `<pkg>/rebuild/<pkg>/`，只扫顶层会整包丢失）。

### 2.3 出成品

```bash
python make_hero.py --pack <输出目录>/rebuild \
                    --anims <输出目录>/anims \
                    --out 成品.glb \
                    --skip-scene
```

参数：

| 参数 | 作用 |
|---|---|
| `--pack` | `rebuild` 目录（必填） |
| `--out` | 输出 GLB 路径（必填） |
| `--anims` | `anims` 目录；给了才会写动画 |
| `--filter 关键字` | 只收名字含该关键字的片段。**慎用**：按片段名过滤，包里没有该命名的会被全部滤掉 |
| `--skip-scene` | 跳过 `_Scene_` 过场片段 |
| `--rig 根名` | 指定骨架根，默认取顶点最多的那套 |
| `--rest-rig 根名` | 用另一套同名骨架的静止姿势覆盖（修预览骨架 rest 错误） |
| `--parts 子串` | 只保留名字含该子串的部件（剔掉混进来的场景件） |
| `--static-prefix 子串` | 把该前缀下的静态件（无 SMR）也带进来并摆到正确位置 |
| `--all-parts` | 不筛人物，把特效 / 场景网格一起导 |
| `--limit N` | 最多写 N 段动画 |
| `--donor 别的.glb` | 借别的骨架的动画做重定向兜底（名字加 `RT_` 前缀） |
| `--rig-filter` / `--no-rig-filter` | 人物筛选按骨架归属（默认）/ 按关键词，用于 A/B |
| `--engine v4\|v5` | 选导出引擎，默认 v5 |

产物：`成品.glb` + `成品_manifest.json`。清单把动画分成四类写清楚：

- `native_animations` —— 本包自己的、真正写进 GLB 的
- `parsed_but_no_channel` —— 解析成功但一条通道都没落到骨架上
- `retargeted_animations` —— 从 `--donor` 借来的
- `failed_clips` —— 解析失败，附原因

### 2.4 贴图

```bash
python worker_tex.py <stem>.db <stem>_0.db --out <贴图目录> [--cache <缓存目录>]
python bind_tex.py   --glb 成品.glb --tex <贴图目录> --out 成品贴图版.glb \
                     [--alias alias.json] [--report bind_report.json]
```

**贴图必须走 `Hok.Worker.exe`。** 自己按 `m_CompleteImageSize` 去配 `RS_*.bin` 一定错：
同一个包里同尺寸的 ASTC 块有几十个候选（1024×1024 可达 26 个、512×512 可达 44 个、
256×256 可达 127 个），按尺寸配对会大面积错位 —— 法线图被接到漫反射槽，
渲出来是粉红脸。Worker 走原包资源表，`path`/`offset` 天然正确。

绑定规则（`bind_tex.py`）：

1. 网格名 ↔ 贴图 stem 多级匹配：`exact → casefold → prefix → mesh_extends_stem → *_casefold`
2. **小配件兜底**：头饰 / 袜子 / 围巾 / 拖鞋常常共用 Body 图集，只在 `<资源号>_<名>_<形态>_` 同前缀内找 Body
3. **叠加层不许抢主件**：stem 里出现 `_Iris/_EyesLash/_EyesMask/_Highlight/_Decal/_EyeShadow` 而网格名里没有同一标记时，该候选作废 —— 否则主件会被图层抢走，只剩虹膜、眼白和睫毛全丢
4. `@` 后面的挂点/场景装饰先剥掉；大小写不一致容错
5. `Mask/M/RMA/Ramp/SSS/Diss` 只登记不接主链
6. `alphaMode` 按 **本网格 UV 采样** 的 D 通道 alpha 覆盖率决定（0 → OPAQUE，<40% → MASK，≥40% → BLEND）；名字带 `_Alpha` 的叠加层强制 BLEND
7. PNG 内嵌时上下翻转（Unity 的 UV 原点在左下，glTF 在左上）
8. **Em 近似纯白时丢弃**：部分包的 Em 是整张纯白占位图，直接配 `emissiveFactor=1` 会把整个部件渲成自发光白板。平均亮度 > 0.95 即按占位处理，不接 emissive

匹配不上的网格，在 `<包目录>/alias.json` 里写一行即可，不用改代码：

```json
{ "某网格名": "某贴图stem", "某网格名#0": "某贴图stem" }
```

### 2.5 批量

```bash
python scripts/batch_hero.py <stem>        # 解包 → 抽动画 → 裸 GLB
python scripts/batch_tex.py  <stem>        # 贴图 → 绑定 → V5W_*.glb
python scripts/batch_tex.py                # 不给包号则扫 <HOK_OUT> 下全部
```

目录约定与路径覆盖见 `scripts/paths.py`（自检：`python scripts/paths.py`）：

| 变量 | 含义 | 默认 |
|---|---|---|
| `HOK_EXPORTER` / `HOK_UNPACKER` | 脚本目录 | 仓库根 |
| `HOK_DB` | 原包 `.db` 根（`<HOK_DB>/<pkg>/<pkg>.db`） | `<repo>/data/db` |
| `HOK_OUT` | 产物根（`<HOK_OUT>/<pkg>/V5_<pkg>.glb`） | `<repo>/data/out` |
| `HOK_WORKER` / `HOK_BLENDER` | 外部工具 | — |

### 2.6 渲染验收

```bash
"%HOK_BLENDER%" -b -P render_glb.py -- <glb绝对路径> <输出前缀> -1 640
```

`-1` 表示静止姿势，给帧号则先跳帧再渲（验动画）。输出三视角 `_front/_q34/_back.png`。

浏览器预览用 `scripts/viewer.html`（three.js，可切动画）：

```bash
cd <含 glb 的目录> && python -m http.server 8777 --bind 127.0.0.1
# 访问 http://127.0.0.1:8777/viewer.html
```

---

## 3. 模块职责

| 文件 | 作用 |
|---|---|
| `kdb_scan.py` | **容器原语**：卷头校验 + B+ 树遍历 + 记录视图（零拷贝）。替代「自址链」扫法 |
| `kdb_nodes.py` | **节点表**：元数据卷 → FileNode，数据卷 → 候选页，按 (block,page) 定页，解压拼字节 |
| `kdb_unpack.py` | **推荐解包入口**：用节点表重建 SerializedFile，产物与旧路径同格式 |
| `runme.py` | 旧的第一段：容器解包（记录链 → Oodle/zstd/lz4 解压 → 按索引切 SF/RS → 导 OBJ/TEX）。保留作对照 |
| `batch_unpack.py` | 解包快路径（旧逻辑）：只落 SerializedFile，支持断点续跑与 `--only` |
| `qtsf_index.py` | 读包内索引，给出每个原始文件的尺寸 |
| `t_sf.py` | 读单个 SerializedFile，绕过 UnityPy 对这批 stripped TypeTree 的解析问题 |
| `qts_container.py` | 容器层解析（记录链、偏移、体积校验） |
| `g_glb.py` | `Scene` / `MergedScene`（多 SF 合并成一张对象图）、`mesh_data()` 取顶点/索引/UV/**真实权重**、`GlbBuilder` 写 glTF 二进制 |
| `qts_skin_weights.py` | 权重解码兜底：直接解析 `m_VertexData` channel 12/13 的裸字节 |
| `g_glb_v4.py` | `collect_parts()` 装部件、`build_bones()` 建骨骼表、`split_human()` 筛人物、v4 导出器 |
| `g_glb_v5.py` | **默认导出引擎**：场景 TRS 建骨架 + 顶点烘焙到静止姿势 + 动画曲线直通 + 静态件摆位 |
| `g_anim_v4.py` | 把 AnimationClip 二进制转成 `{path, attr, times, values}` 轨道；先走私有格式再退回通用解析 |
| `hok_anim.py` | **私有 AnimationClip 解析**：legacy（路径串 + pathIndices 链）与 dense u16 位打包曲线 |
| `anim_parser.py` | AnimationClip 布局解析（闭合到 EOF） |
| `anim_full.py` | 在 `anim_parser` 之上重建 binding ↔ curve 的对应关系 |
| `extract_anims.py` | 从 `rebuild` 抽出全部 AnimationClip |
| `make_hero.py` | 一条命令：模型 + 骨架 + 原生动画 + 重定向兜底 + 清单 |
| `retarget_anim.py` | 跨骨架动画重定向（按骨名，只搬旋转） |
| `worker_tex.py` | 驱动 `Hok.Worker.exe` 导出贴图（stdin/stdout 逐行 JSON） |
| `bind_tex.py` | 贴图名匹配 + PNG 内嵌 + 材质/alphaMode 生成 |
| `render_glb.py` | Blender 无头渲染，三视角自动取景（按 FOV 反算距离） |
| `scripts/paths.py` | 统一路径解析（环境变量优先） |
| `scripts/batch_hero.py` / `scripts/batch_tex.py` | 批量驱动 |
| `scripts/viewer.html` | three.js 预览器 |
| `ooz.dll` | Oodle 解压（Windows x64） |

### 3.1 独立工具（不在主链上，按需单独跑）

这些脚本不参与流水线，但排查问题时很好用，全部可直接 `python <脚本> --help` 或读文件头注释。

| 文件 | 用途 |
|---|---|
| `check_glb.py` | 对任意导出的 GLB 做结构自检（骨架、蒙皮、动画通道是否自洽） |
| `pose_preview.py` | 把 GLB 骨架姿势画成 PNG 线框图，不依赖 Blender |
| `split_forms.py` | 把「一个 GLB 里并存的多形态外观」拆成每形态一个文件 |
| `scan_db.py` | 单包体检：列出网格/动画/贴图数量 |
| `batch_scan.py` | 批量识别已解包目录「是什么东西」，结果写 CSV |
| `infer_report.py` | 把 `batch_scan.py` 的统计推断成「包里大概是什么」 |
| `scansf.py` | 列出 rebuild 目录下每个 SerializedFile 的对象构成 |
| `list_bank.py` | 列出 Mesh 名单与顶点数（可按名字过滤） |
| `scan_clips.py` | 统计 rebuild 里哪些 AnimationClip 能按未压缩解析 |
| `scan_vcount.py` | 全库网格顶点数清单 + 名字命中扫描（可续跑） |
| `scan_unknown_pipeline.py` | 非标准命名包的批量解包驱动 |
| `find_asset.py` | 在原始 `.db` 里按字节搜资源名，定位它实际在哪个包 |
| `find_pid.py` | 按对象 PID 在全部 `.db` 中定位所属包 |
| `scan_name.py` | 全库字节级名字反查（不解 typetree） |
| `ingq.py` | INGQ 路由表解析：资源 ID → 包名 |
| `sf_only.py` | 只解出 `SF_*.bin`，不做 OBJ/TEX/GLB（大包快速扫描） |
| `export_bank_mesh.py` | 从 SerializedFile 导出指定网格为静态 GLB（bind 姿势，无蒙皮） |
| `spooky_hash.py` | Unity Hash128（SpookyHash V2）实现 + 骨骼哈希校验 |
| `fix_orphan_skin.py` | 把「没有动画的骨」的权重重定向到有动画的祖先 |

---

## 4. 关键技术点

### 4.1 容器层：`.db` 是 B+ 树，不是连续记录

旧扫法假设「记录一条挨着一条、每条 u32 自址、链断了就停」。这个前提不成立：
节点之间会掺填充数据、存在不与根直连也不对齐 4096 的节点、部分节点过不了「自址 == 偏移」校验。
后果是「文件大小与元数据不符」——**这不是跨包引用造成的**，而是漏扫节点或重复身份数据页选错。

```
卷头 magic 0x0403020102000001
@0x10 rootPage / @0x14 rootPageAlias（可能是 count=0 的空壳页，要换）
页 4096 字节，@0xFF0 trailer: self prev next count(2) flags(2)
  flags&1 = 叶子（槽里是记录偏移），flags&0 = 内部（倒序入栈）
  next 是兄弟链，数据卷只有叶子时靠它铺满全表
记录 0x1C 字节头: self@0 total@8 keyLen@0x14 valueLen@0x18
  载荷 value 在前 key 在后，各自 4 对齐
```

**文件级真值在元数据卷**的 FileNode 里：`hash / size / blocks[blockCount]`。
字段偏移 `obsolete@0 version@4 hash@8 size@16 checkA@24 checkB@32 blockCount@40`，
硬校验 `valueLen == 44 + 12*blockCount`。**blockCount 在 @40 不是 @32**，
读错会把 block 表切歪，症状是「页数对不上」。

`size` **不可信**（真实语料里见过声明 35 TB、声明 >64 KB 实际 76 字节），只用于矛盾计数。

### 4.2 垃圾数据页 = 同身份的多份历史页

数据页的 key 是 `hash(8) + block(4) + page(4)`，按 `(block, page)` 排序就能拼。
**但同一个三元组可能有多条记录**（历史上重写过），长度各不相同 —— 这就是「垃圾数据页」的实际形态。

定页规则：

```
非尾页期望 = blocks[block].blockSize
尾页期望   = FileNode.size - 已拼字节数
同组候选里挑 declaredSize == 期望 的那份
```

挑不到时退回第一份硬拼，垃圾页就会进正文。本实现改成记 `dup_no_expect` 并标 `asm_bad`，
**默认不导出**，要导得 `--force`。失败必须可见，不能解出一堆损坏网格。

### 4.3 method 分派

| method | 算法 | 接了吗 |
|---|---|---|
| 0 | 裸拷贝 | ✅ |
| 1 / 2 | LZ4 / LZ4-HC | ✅ |
| 3–6 | Oodle（Kraken/Mermaid/Leviathan） | ✅ `ooz.dll` |
| 7 / 8 | LZ3 | ❌ 不接（无样本） |
| 9 | ZSTD | ✅ |

### 4.4 不用 UnityPy 解包体

这批文件是 stripped TypeTree，UnityPy 直接读会报
`Expected to read N bytes, but only read M bytes`。
所以本体解析走 `t_sf.py`（自写的最小序列化读取器），
只有 Mesh 的顶点流解码借用了 UnityPy 的 `MeshHandler`。

### 4.5 PPtr 外部引用不可靠

`m_External.pathName` 从第二条起全是空串，`fileName` 也是空串 → 按 `m_FileID` 找文件找不到。
还有「`m_FileID` 记成 2 但实际引用本文件」的情况。

本实现不按 fileID 找文件，而是把所有 SF 的对象**合并成一张 pathID 大表**（`MergedScene`），
等于绕开这一步。代价是同 pathID 会撞车，所以 `MergedScene` **撞车必报告**
（`report_collisions()`，`make_hero.py` 启动时自动调）。

### 4.6 权重藏在顶点流里

`m_Skin` 常常是空的，真正的权重在 `m_VertexData` 的 **channel 12 / 13**
（`m_BoneWeights` / `m_BoneIndices`）。两种存储格式都要通吃：

- 裸 float 权重
- `m_CompressedMesh`（5-bit，weight/31），还有 `1-sum` 量化溢出产生的负权重，
  要 clip 到 0 再归一化

### 4.7 权重索引不是骨骼下标

`m_BoneWeights` 里的索引是 `m_BoneNameHashes` 的局部下标（骨骼路径的 CRC32），
和 `SMR.m_Bones` / `m_BindPose` **不是同一套下标**，不能按下标硬对。
`hash_to_key()` 遍历所有 Transform 拼出祖先链路径，对每个后缀算 CRC32，
把局部下标翻译成骨骼，再落到 skin 的 joints。

### 4.8 单一基准空间

v5 的做法：骨架节点直接用场景 Transform 的局部 TRS（和动画曲线同基准，零换算），
顶点先烘焙到场景静止姿势 `v' = Σ w·(W_scene[骨]·BP_part[骨])·v`，
`IBM = inv(镜像(W_scene[骨]))`。
这样只有一个空间，不存在「用哪套 bindpose」的问题，播放动画也不会散。

### 4.9 原生动画有两条完全不同的布局

`m_Legacy` 分叉：

- **legacy = true**：曲线在 `m_HokLegacyAnimation`，路径是字符串表 + `pathIndices` 链，
  attribute 是字符串 `"1".."4"`（不是 `m_LocalPosition.x` 这种标准名）
- **legacy = false**：走 Unity muscle 那一套，路径是 CRC32 哈希

两边最终都落到 dense 流，位打包规范：

```
wordsPerFrame = (bitsPerFrame + 15) // 16        # u16 字打包
value = minimum + bits * step                     # 逐位 LSB-first
```

四元数特殊：先读 3 个分量，再读 3 位 flags，`omitted = flags & 3`，
用 `sqrt(1 - Σ其余分量²)` 重建被省略的那个，`flags & 4` 决定符号。

### 4.10 展示动画的根平移是「飞入」

展示类动画把整个角色从画面外平移进来，根节点平移跨度能到 64 个单位（角色身高才 2.5）。
直接写进 GLB，播放时就飞出画面了。
判据：平移跨度 > 2.5 × 身高（约 4 米）即丢弃该通道，其余通道锚定到静止位。

### 4.11 新版 Unity 的 Mesh 索引不在 `m_Indices`

新版把索引放在 `m_IndexBuffer` 字节数组里，要按 `m_IndexFormat`（u16/u32）
和 `m_SubMeshes[].firstByte/indexCount` 自己切。`m_Indices` 为空时不能当成零个面。

### 4.12 静态件要自己做共轭变换

没有 SMR 的小件，世界矩阵 `W` 是在 Unity 的坐标系里给的，直接套会飞。
正确做法：`M·Wᵀ·M`（`M` 为坐标轴变换，两边的共轭）后作为节点矩阵。

### 4.13 血案清单（别再重推）

这些是花钱买来的结论，每条都有实测证据。改代码前先扫一眼，能省一整轮。

| 坑 | 真相 |
|---|---|
| 按 `m_CompleteImageSize` 配 `RS_*.bin` 导出贴图 | **必错**。同尺寸块有几十个候选，大面积错位，法线图被接到漫反射槽 → 粉红脸。**必须走 `worker_tex.py`** |
| 在 `OBJ/` 里找顶点组，得出「高模无 JOINTS」 | OBJ 格式不存权重。原始 SF 里权重和 `min=max=1.000`，一直在 channel 12/13 |
| 用 `n-40` 假设找 SMR 的 mesh PPtr | 实测偏移逐件不同，与 `n-40` 差 20~908 字节。要按「原始字节里扫已知 mesh pathID 集合」命中 |
| 给 MeshRenderer / SMR 读 typetree | 直接抛 `Expected to read 204 bytes, but only read 144`。稳妥做法：`m_GameObject` 恒在 +4 |
| 假设 `joints` 一定非空 | 展示型模型一个 SMR 都没有，`joints[0]` 直接 IndexError，整包 0 字节 |
| 只看 `m_Indices` 建三角面 | 索引在 `m_IndexBuffer`；UnityPy 的 `MeshHandler` 在部分包上也不填 → 索引全丢 |
| 静态件用单位矩阵挂根节点 | 部件全堆在原点揉成球。摆位在 `MeshRenderer.m_Mesh → m_GameObject → Transform` 链里，且网格常独占一个 SF → **必须全包范围**建映射 |
| 把动画 t=0 的值直接套到骨节点 | 旋转基本一致（中位误差 2e-5），但**根平移完全不同**：跨度可达 64 单位（角色才 2.5 高），是展示场景的整段飞入 |
| 用 `--filter` 按名字筛片段 | 包里没有该命名的片段时全被过滤，日志「可用 0 不可用 0」看着像解不出其实没去解。**先 `ls anims` 看真实片段名** |
| 认「压缩动画解不出来」 | 已破。规范在 `hok_anim.py`，见 §4.9 |
| 把「这个包不行」说成「这类不行」 | 过度概括。先查具体是哪一处偏移/布局不匹配 |
| 包名靠猜 | 去 `rebuild` 里看 Mesh 名，别从目录名推断内容 |
| 对齐基准用相对偏移算 | Unity 的 `align 4` 按**绝对流位置**同余。`hok_anim.Cur` 的 `base` 参数就是干这个的 |
| Em 纯白就挂 `emissiveFactor=1` | 部分包的 Em 是整张纯白占位图（均值 1.000），挂了整张脸变自发光白板。均值 > 0.95 按占位处理 |
| 叠加层抢主件 | 主件会被 `_Iris` 之类的图层抢走，只剩虹膜。`steals_layer()` 就是拦这个 |
| 整图算 alpha 定 `alphaMode` | 大图集被十几件共用，留白透明 → 整图覆盖率虚高 → 全判 BLEND，衣服身体一起发透。改成按本网格 UV 采样（`uv_alpha_cov`） |

---

## 5. 已知限制

1. **部件筛选靠骨架归属**，不靠名字白名单：以顶点最多的骨架为主骨架，
   只保留骨骼与之有交集的部件。同一个包里混了无关特效时会被自动剔掉。
2. **全局单 skin**：所有部件共用一套 joints/IBM，前提是所有部件骨骼世界矩阵在同一空间。
   带坐骑 / 独立武器根节点的包，两套 root 混在一起会把网格拉飞。
3. **muscle 分支的动画只有一部分能映射到骨架**：通用动作库绑的是另一套骨架，
   需要 `--donor` 重定向才完整。
4. **纯动作包出不了模型**：包里只有 `AnimationClip` 没有网格，只能当 `--donor` 用。
5. **个别包 `SkinnedMeshRenderer` 布局不匹配**：Unity 版本差异导致字段长度对不上，
   目前直接拦截、不硬解（打印 `SKIP_SMR_UNREADABLE`）。
6. **少量小配件没有独立贴图**：袜子 / 头饰 / 拖鞋这类共用 Body 图集，靠同形态兜底，
   未必全对，必要时手写 alias。
7. **坐标**：X 镜像；Y-up / Z-up 的差异由「烘焙到场景姿势」吸收，不需要判上下。
8. **LZ3（method 7/8）未实现**：无可用样本，遇到了会当场失败并计数，不会静默当空页。

---

## 6. 更新记录

### 2026-12-07

- **容器层重做**：新增 `kdb_scan.py` / `kdb_nodes.py` / `kdb_unpack.py`，用元数据卷的
  B+ 树与 FileNode 表重建 SerializedFile，取代「自址链 + 累加到 fileSize」的旧拼法。
  产物格式不变，下游 `extract_anims.py` / `make_hero.py` 零改动；已回归验证成品逐字节一致。
- **归因修正**：「文件大小与元数据不符」**不是跨包引用**，是漏扫节点或重复身份数据页选错。
  详见新增文档 [`docs/容器层真相.md`](docs/容器层真相.md)。
- **垃圾数据页**：定页挑不到期望长度时不再硬拼，标 `asm_bad` 并默认跳过（`--force` 才解）。
- **撞车可见化**：`MergedScene` 遇到跨 SF 同 pathID 不再静默，`make_hero.py` 启动时打印。
- **修取景**：`render_glb.py` 排除 60 顶点以下的骨骼显示球（原来撑大 bbox，取景偏远）。
- **修静默丢图**：`bind_tex.index_textures` 同名同通道被顶掉的贴图记进 `report.dup_dropped`。
- **清死代码**：删掉 `bind_tex.pick()`（引用不存在的全局变量，无人调用）。
- **参数化**：人物筛选策略暴露为 `make_hero.py --rig-filter / --no-rig-filter`，便于 A/B。
- **文档**：README 重写 §4（容器层 / 垃圾页 / method / 血案清单），并新增 §2.1 解包路径选择说明。

### 2026-12-03

- **原生动画补齐**：新增 `hok_anim.py`，解出之前判定「解不出来」的压缩型片段。
- **静态件摆位**：无蒙皮整件从 0 字节修成完整人形，
  靠 `--static-prefix` + 世界矩阵共轭校正。
- **根平移修正**：展示动画的整段飞入平移自动丢弃，播放不再飞出画面。
- **新增贴图链路**：`worker_tex.py` + `bind_tex.py`，匹配规则见 §2.4。
- **新增渲染验收**：`render_glb.py`，Blender 无头三视角。
- **新增批量与配置**：`scripts/` 下的 `batch_hero.py` / `batch_tex.py` / `paths.py`，路径全部走环境变量。
- **修 bug**：`load_scene` / `extract_anims` 只扫顶层目录 → 解包多套一层时整包丢失。
- **修 bug**：`m_IndexBuffer` 为空时误判零面 → 导出空 GLB。
- **修 bug**：Em 为整张纯白时仍挂 emissiveFactor=1 → 部件渲成自发光白板。
- **仓库整理**：删掉 13 个被取代或已走错的脚本与 24 个探索期 scratch 脚本，
  根目录从 51 个 `.py` 降到 38 个；有用的独立工具单列在 §3.1。删除只发生在 git 树里，历史可追。

---

## 7. 免责

仅用于个人学习与资源格式研究。资源版权归原厂商所有，请勿再分发导出的模型与贴图。
