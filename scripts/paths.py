# -*- coding: utf-8 -*-
"""paths.py —— 所有批量脚本的统一路径解析，避免把本机绝对路径写死在代码里。

环境变量优先，缺省回落到仓库内的目录结构：

    HOK_EXPORTER   通用导出器目录         默认 <repo>/exporter（扁平布局则 <repo>）
    HOK_UNPACKER   解包工具目录           默认 <repo>/unpacker（扁平布局则 <repo>）
    HOK_DB         原包 .db 根目录        默认 <repo>/data/db
                   （约定 <HOK_DB>/<包号>/<包号>.db 与 <包号>_0.db）
    HOK_OUT        产物根目录             默认 <repo>/data/out
                   （约定 <HOK_OUT>/<包号>/V5_<包号>.glb）
    HOK_CACHE      Worker 工作缓存        默认 <repo>/data/.worker_cache
    HOK_WORKER     Hok.Worker.exe 路径    默认 D:\\HOK BetaStudio\\worker\\Hok.Worker.exe
    HOK_BLENDER    blender.exe 路径       默认 D:\\Blender Foundation\\Blender 5.3\\blender.exe

用法：
    from paths import GEN, TOOL, DB, OUT, CACHE
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')


def _env(name, default):
    v = os.environ.get(name)
    return os.path.abspath(os.path.expanduser(v)) if v else default


def _dir(name, default):
    """布局自适应：分组布局用 <repo>/<name>，扁平布局（脚本全在根）直接用 <repo>。"""
    p = os.path.join(REPO, name)
    return p if os.path.isdir(p) else default


GEN = _env('HOK_EXPORTER', _dir('exporter', REPO))
TOOL = _env('HOK_UNPACKER', _dir('unpacker', REPO))
DB = _env('HOK_DB', os.path.join(DATA, 'db'))
OUT = _env('HOK_OUT', os.path.join(DATA, 'out'))
CACHE = _env('HOK_CACHE', os.path.join(DATA, '.worker_cache'))

WORKER = _env('HOK_WORKER',
              r'D:\HOK BetaStudio\worker\Hok.Worker.exe')
BLENDER = _env('HOK_BLENDER',
               r'D:\Blender Foundation\Blender 5.3\blender.exe')


def bootstrap():
    """把 exporter / unpacker 塞进 sys.path，批量脚本开头调一次即可。"""
    for p in (GEN, TOOL):
        if p not in sys.path:
            sys.path.insert(0, p)


def need(path, what):
    """外部依赖（Worker / Blender）缺失时给出可操作的报错，而不是抛 FileNotFoundError。"""
    if not os.path.exists(path):
        raise SystemExit(
            '%s 不存在：%s\n用环境变量指定：%s'
            % (what, path, {'Hok.Worker.exe': 'HOK_WORKER',
                            'blender.exe': 'HOK_BLENDER'}.get(os.path.basename(path), '见 paths.py 文档')))
    return path


if __name__ == '__main__':
    for k in ('GEN', 'TOOL', 'DB', 'OUT', 'CACHE', 'WORKER', 'BLENDER'):
        v = globals()[k]
        print('%-8s %-8s %s' % (k, 'OK' if os.path.exists(v) else 'MISS', v))
