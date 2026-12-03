# QTSF 模型 / 骨骼 / 动画 导出器

从 Unity 打包的 QTSF 资源包（`.db` + `_0.db`）导出 **模型 + 真实蒙皮权重 + 骨架 + 原生动画** 为 glTF 2.0（GLB）的一套通用脚本。

不含任何英雄名、骨头名、部件名的硬编码；同一个包里的所有部件、骨骼、动画都在运行时自动发现。

---

## 1. 环境

```
Python 3.10+
pip install -r requirements.txt
```

Windows 需要 `ooz.dll`（已随仓库放在根目录，**必须和 `runme.py` 同目录**）。
`ooz.dll` 是 Oodle 解压库的封装，负责解压包内用 Kraken/Mermaid 压缩的记录。

---

## 2. 两段流水线

```
资源包目录（<id>.db + <id>_0.db）
        │
        │  runme.py        解包：还原 SF_*.bin / RS_*.bin、OBJ、TEX
        ▼
   <out>/rebuild/         一堆 SerializedFile
        │
        │  extract_anims.py   抽出 AnimationClip → *.anim.bin
        ▼
   <out>/anims/
        │
        │  make_hero.py       装部件 → 建骨架 → 解权重 → 写 glTF → 挂动画
        ▼
   成品.glb + 成品_manifest.json
```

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

### 2.2 抽动画

```bash
python extract_anims.py <输出目录>/rebuild <输出目录>/anims
```

把 `rebuild` 里所有 `AnimationClip` 原样写成 `<SF名>_<pid>.anim.bin`，附 `_index.json`。

### 2.3 出成品

```bash
python make_hero.py --pack <输出目录>/rebuild \
                    --anims <输出目录>/anims \
                    --out 成品.glb \
                    --filter Hero --skip-scene
```

参数：

| 参数 | 作用 |
|---|---|
| `--pack` | `rebuild` 目录（必填） |
| `--out` | 输出 GLB 路径（必填） |
| `--anims` | `anims` 目录；给了才会写动画 |
| `--filter 关键字` | 只收名字含该关键字的片段，如 `Hero` |
| `--skip-scene` | 跳过 `_Scene_` 过场片段 |
| `--all-parts` | 不筛人物，把特效 / 场景网格一起导 |
| `--include-static` | 带上没有 SMR 的静态网格 |
| `--limit N` | 最多写 N 段动画 |
| `--donor 别的.glb` | 借别人骨架的动画做重定向兜底（名字加 `RT_` 前缀） |
| `--engine v4\|v5` | 选导出引擎，默认 v5 |

产物：`成品.glb` + `成品_manifest.json`。清单把动画分成三类写清楚：

- `native_animations` —— 这个包自己的、真正写进 GLB 的
- `retargeted_animations` —— 从 `--donor` 借来的
- `failed_clips` —— 解析失败，附原因

---

## 3. 模块职责

| 文件 | 作用 |
|---|---|
| `runme.py` | 第一段：容器解包（记录链 → Oodle/zstd/lz4 解压 → 按索引切 SF/RS → 导 OBJ/TEX） |
| `qtsf_index.py` | 读包内 `.db` 索引，给出每个原始文件的尺寸 |
| `t_sf.py` | 读单个 SerializedFile，绕过 UnityPy 对这批 stripped TypeTree 的解析问题 |
| `g_glb.py` | `Scene` / `MergedScene`（多 SF 合并成一张对象图）、`mesh_data()` 取顶点/索引/UV/**真实权重**、`GlbBuilder` 写 glTF 二进制 |
| `qts_skin_weights.py` | 权重解码兜底：直接解析 `m_VertexData` channel 12/13 的裸字节 |
| `g_glb_v4.py` | `collect_parts()` 装部件、`build_bones()` 建骨骼表、`split_human()` 筛人物、v4 导出器 |
| `g_glb_v5.py` | **默认导出引擎**：场景 TRS 建骨架 + 顶点烘焙到静止姿势 + 动画曲线直通 |
| `g_anim_v4.py` | 把 AnimationClip 二进制转成 `{path, attr, times, values}` 轨道 |
| `anim_parser.py` | AnimationClip 布局解析（闭合到 EOF） |
| `anim_full.py` | 在 `anim_parser` 之上重建 binding ↔ curve 的对应关系 |
| `extract_anims.py` | 从 `rebuild` 抽出全部 AnimationClip |
| `build_glb.py` | 只导模型/动画的 CLI，不做兜底 |
| `make_hero.py` | 一条命令：模型 + 骨架 + 原生动画 + 重定向兜底 + 清单 |
| `retarget_anim.py` | 跨骨架动画重定向（按骨名，只搬旋转） |
| `ooz.dll` | Oodle 解压（Windows x64） |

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

- 王昭君这类：裸 float 权重
- 廉颇这类：`m_CompressedMesh`（5-bit，weight/31），还有 `1-sum` 量化溢出产生的负权重，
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

---

## 5. 已知限制

1. **部件筛选靠骨架归属**，不靠名字白名单：以顶点最多的骨架为主骨架，
   只保留骨骼与之有交集的部件。同一个包里混了别的英雄的特效时会被自动剔掉。
2. **全局单 skin**：所有部件共用一套 joints/IBM，前提是所有部件骨骼世界矩阵在同一空间。
   带坐骑 / 独立武器根节点的包，两套 root 混在一起会把网格拉飞。
3. **压缩型动画片段解不出来**：`Come` / `Idleshow` / `Global_*` / `Come_On_*`
   这类核心动作是另一种格式（无 bindings 表，路径字符串表 + 链式节点索引 + 位打包曲线）。
   名字带 `_Hero_` / `_Scene_` / `_Light_` 的展示分段是未压缩的，可以正常解析。
   所以 `--filter Hero` 拿到的就是能解的那批。
4. **坐标**：X 镜像；Y-up / Z-up 的差异由「烘焙到场景姿势」吸收，不需要判上下。

---

## 6. 免责

仅用于个人学习与资源格式研究。资源版权归原厂商所有，请勿再分发导出的模型与贴图。
