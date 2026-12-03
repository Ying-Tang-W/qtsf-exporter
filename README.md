# QTSF 模型 / 骨骼 / 动画 导出器

从 Unity 打包的 QTSF 资源包（`.db` + `_0.db`）导出 **模型 + 真实蒙皮权重 + 骨架 + 原生动画 + 贴图** 为 glTF 2.0（GLB）的一套通用脚本。

不含任何英雄名、骨头名、部件名的硬编码；同一个包里的所有部件、骨骼、动画都在运行时自动发现。

---

## 1. 环境

```
Python 3.10+
pip install -r requirements.txt
```

Windows 需要 `ooz.dll`（已随仓库放在根目录，**必须和 `runme.py` 同目录**）。
`ooz.dll` 是 Oodle 解压库的封装，负责解压包内用 Kraken/Mermaid 压缩的记录。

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
资源包目录（<id>.db + <id>_0.db）
        │
        │  runme.py            解包：还原 SF_*.bin / RS_*.bin、OBJ、TEX
        ▼
   <out>/rebuild/              一堆 SerializedFile
        │
        │  extract_anims.py    抽出 AnimationClip → *.anim.bin
        ▼
   <out>/anims/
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

批量化则由 `scripts/batch_hero.py`（前三步）和 `scripts/batch_tex.py`（后两步）串起来。

### 2.1 解包

```bash
python runme.py <包目录> <输出目录>
```

`<包目录>` 里要有 `<名>.db` 和 `<名>_0.db`（多卷包还会有 `_1.db`…，会自动拼）。

产物：

| 路径 | 内容 |
|---|---|
| `<输出目录>/rebuild/SF_*.bin` | 还原出的 SerializedFile（后续导出只读这里） |
| `<输出目录>/rebuild/RS_*.bin` | 裸数据块，非 SerializedFile，导出时忽略 |
| `<输出目录>/OBJ/` | 全部网格，obj + mtl |
| `<输出目录>/TEX/` | 全部贴图，转好的 PNG |
| `<输出目录>/manifest.csv` | 总清单（mesh / tex / SF / raw 各一行） |

只要 SerializedFile、不要 OBJ/TEX 的快路径，用 `batch_unpack.py`（支持断点续跑）：

```bash
python batch_unpack.py --src <包根目录> --out <输出目录> [--only 3200019907,...]
```

### 2.2 抽动画

```bash
python extract_anims.py <输出目录>/rebuild <输出目录>/anims
```

把 `rebuild` 里所有 `AnimationClip` 原样写成 `<SF名>_<pid>.anim.bin`，附 `_index.json`。
目录会递归扫描（解包常多套一层 `<包号>/rebuild/<包号>/`，只扫顶层会整包丢失）。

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
| `--filter 关键字` | 只收名字含该关键字的片段。**慎用**：按片段名过滤，包里没有该命名的英雄会被全部滤掉 |
| `--skip-scene` | 跳过 `_Scene_` 过场片段 |
| `--rig 根名` | 指定骨架根，默认取顶点最多的那套 |
| `--parts 子串` | 只保留名字含该子串的部件（剔掉混进来的场景件） |
| `--static-prefix 子串` | 把该前缀下的静态件（无 SMR）也带进来并摆到正确位置 |
| `--root-motion anchor\|drop\|raw` | 平移通道怎么处理，默认 `anchor`（保留走位，见 §4.6）；`drop` 出原地动画 |
| `--all-parts` | 不筛人物，把特效 / 场景网格一起导 |
| `--include-static` | 带上没有 SMR 的静态网格 |
| `--limit N` | 最多写 N 段动画 |
| `--donor 别的.glb` | 借别人骨架的动画做重定向兜底（名字加 `RT_` 前缀） |
| `--engine v4\|v5` | 选导出引擎，默认 v5 |

产物：`成品.glb` + `成品_manifest.json`。清单把动画分成三类写清楚：

- `native_animations` —— 这个包自己的、真正写进 GLB 的
- `retargeted_animations` —— 从 `--donor` 借来的
- `failed_clips` —— 解析失败，附原因

### 2.4 贴图

```bash
python worker_tex.py <包>.db <包>_0.db --out <贴图目录> [--cache <缓存目录>]
python bind_tex.py   --glb 成品.glb --tex <贴图目录> --out 成品贴图版.glb \
                     [--alias alias.json] [--report bind_report.json]
```

**贴图必须走 `Hok.Worker.exe`。** 自己按 `m_CompleteImageSize` 去配 `RS_*.bin` 一定错：实测同一个包里 1024×1024 的 ASTC 贴图有 17 张、118336 字节的有 19 张，按尺寸配对 56/61 张会错位——`Face_N` 会解出一张写着「止步 CAUTION KEEP OUT」的贴图，`Face_D` 拿到粉色法线图，渲出来就是粉红脸。Worker 走原包资源表，`path`/`offset` 天然正确。

绑定规则（`bind_tex.py`）：

1. 网格名 ↔ 贴图 stem 四级匹配：`exact → casefold → prefix → mesh_extends_stem`
2. **小配件兜底**：头饰 / 袜子 / 围巾 / 拖鞋常常共用 Body 图集，只在 `<资源号>_<英雄>_<形态>_` 同前缀内找 Body
3. **叠加层不许抢主件**：stem 里出现 `_Iris/_EyesLash/_EyesMask/_Highlight/_Decal/_EyeShadow` 而网格名里没有同一标记时，该候选作废。血案现成：`..._Eyes` 会被 `..._Eyes_Iris` 抢走，眼球只剩虹膜、眼白和睫毛全丢
4. `@` 后面的挂点/场景装饰先剥掉；大小写不一致容错
5. `Mask/M/RMA/Ramp/SSS/Diss` 只登记不接主链
6. `alphaMode` 按 D 通道 alpha 覆盖率决定（0 → OPAQUE，<40% → MASK，≥40% → BLEND）；名字带 `_Alpha` 的叠加层强制 BLEND
7. PNG 内嵌时上下翻转（Unity 的 UV 原点在左下，glTF 在左上）
8. **Em 近似纯白时丢弃**：部分包的 Em 是整张纯白的占位图，直接配 `emissiveFactor=1` 会把整个部件渲成自发光白板（实测 `1506_HanXin_Face_Em` 均值 1.000，整张脸五官全没；同包 `Body_Em` 反而是均值 0.002 的正常黑底遮罩）。平均亮度 > 0.95 即按占位处理，不接 emissive

匹配不上的网格，在 `<包目录>/alias.json` 里写一行即可，不用改代码：

```json
{ "19907_GongSunLi_San": "19907_GongSunLi_Weapon", "某网格#0": "某贴图stem" }
```

### 2.5 批量

```bash
python scripts/batch_hero.py 3200019907        # 解包 → 抽动画 → 裸 GLB
python scripts/batch_tex.py  3200019907        # 贴图 → 绑定 → V5W_*.glb
python scripts/batch_tex.py                    # 不给包号则扫 <HOK_OUT> 下全部
```

目录约定与路径覆盖见 `scripts/paths.py`（自检：`python scripts/paths.py`）：

| 变量 | 含义 | 默认 |
|---|---|---|
| `HOK_EXPORTER` / `HOK_UNPACKER` | 脚本目录 | 仓库根 |
| `HOK_DB` | 原包 `.db` 根（`<HOK_DB>/<包号>/<包号>.db`） | `<repo>/data/db` |
| `HOK_OUT` | 产物根（`<HOK_OUT>/<包号>/V5_<包号>.glb`） | `<repo>/data/out` |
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
| `runme.py` | 第一段：容器解包（记录链 → Oodle/zstd/lz4 解压 → 按索引切 SF/RS → 导 OBJ/TEX） |
| `batch_unpack.py` | 解包快路径：只落 SerializedFile，支持断点续跑与 `--only` |
| `qtsf_index.py` | 读包内 `.db` 索引，给出每个原始文件的尺寸 |
| `t_sf.py` | 读单个 SerializedFile，绕过 UnityPy 对这批 stripped TypeTree 的解析问题 |
| `qts_container.py` | 容器层解析（记录链、偏移、体积校验） |
| `g_glb.py` | `Scene` / `MergedScene`（多 SF 合并成一张对象图）、`mesh_data()` 取顶点/索引/UV/**真实权重**、`GlbBuilder` 写 glTF 二进制 |
| `qts_skin_weights.py` | 权重解码兜底：直接解析 `m_VertexData` channel 12/13 的裸字节 |
| `g_glb_v4.py` | `collect_parts()` 装部件、`build_bones()` 建骨骼表、`split_human()` 筛人物、v4 导出器 |
| `g_glb_v5.py` | **默认导出引擎**：场景 TRS 建骨架 + 顶点烘焙到静止姿势 + 动画曲线直通 + 静态件摆位 |
| `g_anim_v4.py` | 把 AnimationClip 二进制转成 `{path, attr, times, values}` 轨道；先走 HOK 私有格式再退回通用解析 |
| `hok_anim.py` | **HOK 私有 AnimationClip 解析**：legacy（路径串 + pathIndices 链）与 dense u16 位打包曲线 |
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
| `scan_db.py` | 皮肤包体检：一次列出某英雄每个包的网格/动画/贴图数量 |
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
| `ingq.py` | INGQ 路由表解析：QTS 资源 ID → 包名 |
| `sf_only.py` | 只解出 `SF_*.bin`，不做 OBJ/TEX/GLB（大包快速扫描） |
| `export_bank_mesh.py` | 从 SerializedFile 导出指定网格为静态 GLB（bind 姿势，无蒙皮） |
| `spooky_hash.py` | Unity Hash128（SpookyHash V2）实现 + 骨骼哈希校验 |
| `fix_orphan_skin.py` | 把「没有动画的骨」的权重重定向到有动画的祖先 |

---

## 4. 几个关键技术点

### 4.1 不用 UnityPy 解包体

这批文件是 stripped TypeTree，UnityPy 直接读会报
`Expected to read N bytes, but only read M bytes`。
所以本体解析走 `t_sf.py`（自写的最小序列化读取器），
只有 Mesh 的顶点流解码借用了 UnityPy 的 `MeshHandler`。

### 4.2 权重藏在顶点流里

`m_Skin` 常常是空的，真正的权重在 `m_VertexData` 的 **channel 12 / 13**
（`m_BoneWeights` / `m_BoneIndices`）。两种存储格式都要通吃：

- 裸 float 权重
- `m_CompressedMesh`（5-bit，weight/31），还有 `1-sum` 量化溢出产生的负权重，
  要 clip 到 0 再归一化

### 4.3 权重索引不是骨骼下标

`m_BoneWeights` 里的索引是 `m_BoneNameHashes` 的局部下标（骨骼路径的 CRC32），
和 `SMR.m_Bones` / `m_BindPose` **不是同一套下标**，不能按下标硬对。
`hash_to_key()` 遍历所有 Transform 拼出祖先链路径，对每个后缀算 CRC32，
把局部下标翻译成骨骼，再落到 skin 的 joints。

### 4.4 单一基准空间

v5 的做法：骨架节点直接用场景 Transform 的局部 TRS（和动画曲线同基准，零换算），
顶点先烘焙到场景静止姿势 `v' = Σ w·(W_scene[骨]·BP_part[骨])·v`，
`IBM = inv(镜像(W_scene[骨]))`。
这样只有一个空间，不存在「用哪套 bindpose」的问题，播放动画也不会散。

### 4.5 原生动画有两条完全不同的布局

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

### 4.6 展示动画的根平移：保留，但要「提升」到公共父节点

官方展示动画里整个角色是**真的会走位**的（入场、飞扑、跳到远处），根节点平移跨度
能到 10~50 个单位（角色身高才 2.5）。早期版本把它整段丢掉，等于把表演砍成原地摆姿势，
这是错的。

现在的做法（`--root-motion anchor`，默认）：

1. **锚定**：每条平移曲线整体挪一个常量，让它「离静止位最近的那一帧」正好落在静止位上。
   曲线形状一个点都不改，只吸收「片段作者空间」与「本场景摆位」的常量差。
2. **提升**：跨度最大、且层级最靠上（上方没有别的平移轨道）的那条曲线，是整段走位。
   把它从骨头挪到所有场景根节点共同的父节点 `CharacterRoot` 上，骨头本身回静止。
   否则非蒙皮的伞、披风、面饰是独立根节点，骨架一动它们留在原地——人和伞分家。
3. **抖动**：其余骨骼的小幅平移照旧写在骨头上。

需要原地动画（很多游戏引擎要求 in-place，位移由控制器给）时用 `--root-motion drop`；
排查时用 `--root-motion raw` 原样写入。

配套：`scripts/viewer.html` 有「相机跟随」开关，`render_glb.py` 逐帧取景，
所以位移再大也不会丢人。

### 4.7 新建 Unity 版本的 Mesh 索引不在 `m_Indices`

新版把索引放在 `m_IndexBuffer` 字节数组里，要按 `m_IndexFormat`（u16/u32）
和 `m_SubMeshes[].firstByte/indexCount` 自己切。`m_Indices` 为空时不能当成零个面。

### 4.8 静态件要自己做共轭变换

没有 SMR 的小件，世界矩阵 `W` 是在 Unity 的坐标系里给的，直接套会飞。
正确做法：`M·Wᵀ·M`（`M` 为坐标轴变换，两边的共轭）后作为节点矩阵。

---

## 5. 已知限制

1. **部件筛选靠骨架归属**，不靠名字白名单：以顶点最多的骨架为主骨架，
   只保留骨骼与之有交集的部件。同一个包里混了别的英雄的特效时会被自动剔掉。
2. **全局单 skin**：所有部件共用一套 joints/IBM，前提是所有部件骨骼世界矩阵在同一空间。
   带坐骑 / 独立武器根节点的包，两套 root 混在一起会把网格拉飞。
3. **muscle 分支的动画约四分之一能映射到骨架**：通用动作库绑的是另一套骨架，
   需要 `--donor` 重定向才完整。
4. **纯动作包出不了模型**：包里只有 `AnimationClip` 没有网格，只能当 `--donor` 用。
5. **个别包 `SkinnedMeshRenderer` 布局不匹配**：Unity 版本差异导致字段长度对不上
   （实测 308 vs 188 字节），目前直接拦截、不硬解。
6. **少量小配件没有独立贴图**：袜子 / 头饰 / 拖鞋这类共用 Body 图集，靠同形态兜底，
   未必全对，必要时手写 alias。
7. **坐标**：X 镜像；Y-up / Z-up 的差异由「烘焙到场景姿势」吸收，不需要判上下。

---

## 6. 更新记录

### 2026-12-03

- **原生动画补齐**：新增 `hok_anim.py`，解出之前判定「解不出来」的压缩型片段
  （`Come` / `Idleshow` / `Global_*`）。单个英雄包最多拿到 36 段，通道数最高 205。
- **静态件摆位**：无蒙皮整件（如西施那类纯静态人形）从 0 字节修成完整人形，
  靠 `--static-prefix` + 世界矩阵共轭校正。
- **根平移修正**：之前把展示动画的整段位移当垃圾丢掉，人物只会原地摆姿势。现在改为
  「锚定静止位 + 提升到 `CharacterRoot`」——走位/入场/跳跃全保留，非蒙皮部件也跟着走。
  需要原地动画时 `--root-motion drop`。
- **新增贴图链路**：`worker_tex.py` + `bind_tex.py`，29 项匹配规则见 §2.4。
- **新增渲染验收**：`render_glb.py`，Blender 无头三视角。
- **新增批量与配置**：`scripts/` 下的 `batch_hero.py` / `batch_tex.py` / `paths.py`，路径全部走环境变量。
- **修 bug**：`load_scene` / `extract_anims` 只扫顶层目录 → 6 个包整包丢失（解包会多套一层）。
- **修 bug**：`m_IndexBuffer` 为空时误判零面 → 导出空 GLB。
- **修 bug**：Em 为整张纯白时仍挂 emissiveFactor=1 → 脸/部件渲成自发光白板（随机抽包验收时发现）。
- **仓库整理**：删掉 13 个被取代或已走错的脚本（`build_glb` / `export_hero` / `build_anim_pack` /
  `decode_dense` / `decode_stream` / `decode_compressed` / `map_dense` / `bind_map` / `export_bind` /
  `legacy_export` / `legacy_world` / `extract_tex` / `diag_uv`）与 24 个探索期 scratch 脚本（`_probe/`），
  根目录从 51 个 `.py` 降到 38 个；有用的 20 个独立工具单列在 §3.1。删除只发生在 git 树里，历史可追。
- 实测：32 个包 → 54 个 GLB，209/247 个网格接上贴图（85%），13 个包 100% 匹配。

---

## 7. 免责

仅用于个人学习与资源格式研究。资源版权归原厂商所有，请勿再分发导出的模型与贴图。
