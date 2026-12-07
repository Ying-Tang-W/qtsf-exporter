# -*- coding: utf-8 -*-
"""worker_tex.py —— 用 HOK BetaStudio 的 Hok.Worker 导出贴图（正确解析 resS 绑定）。

为什么不用自己按 size 配 RS_*.bin：
  同一个包里 1024x1024 的 ASTC 贴图有 17 张、118336 字节的有 19 张，
  按 size 配 resS 有 56/61 张会配错（实测 Face_N 拿到一张 "CAUTION KEEP OUT" 的贴图）。
  Worker 走的是原包资源表，path/offset 天然正确。

协议（references/pack-logic.md）：stdin/stdout 逐行 JSON
  {"id":"1","method":"load","payload":{"paths":["a.db"]}}
  {"id":"2","method":"list","payload":{"type":"Texture2D","page":0}}
  {"id":"3","method":"export","payload":{"assetIds":[...],"format":"png","output":"dir"}}

用法：python worker_tex.py <db1> [db2] --out <贴图目录> [--cache <缓存目录>]
"""
import os, sys, json, subprocess, time, shutil, threading, collections

# 外部依赖：仓库不带这个二进制，用环境变量指向自己的安装位置
WORKER = (os.environ.get('HOK_WORKER')
          or r'D:\HOK BetaStudio\worker\Hok.Worker.exe')


class Worker:
    """Hok.Worker.exe 的 JSON-RPC 客户端。

    ★ stderr 必须由独立线程持续读走（2026-12-08 修的真 bug）
    --------------------------------------------------------
    Worker 是个话痨：一次 load 能往 stderr 吐几千行 [Info]/[Warning]/[Error]。
    旧实现把 stderr 接到 PIPE 却**从不读**，管道缓冲区（Windows 默认约 4KB~64KB）
    写满后 Worker 就阻塞在 fwrite 上，永远回不到写 stdout 那一步，而我们在
    stdout.readline() 里死等 —— 双方互锁，表现为"worker 卡死"。

    实测证据：同一个 3200014110 包，直接 Popen 并起线程读 stderr 后，
    load 在 60s 内正常返回 {"ok":true,"count":3659}，stderr 里却有 6555 行日志。
    也就是说包没问题、Worker 没死，是客户端漏读把双方拖死了。

    之前 554MB 那个大包"卡 900 秒"，八成也是同一个原因：包越大日志越多，
    越早触发死锁。
    """

    def __init__(self, cache):
        if not os.path.exists(WORKER):
            raise SystemExit('Hok.Worker.exe 不存在：%s\n'
                             '用环境变量 HOK_WORKER 指向你自己的安装路径。' % WORKER)
        os.makedirs(cache, exist_ok=True)
        self.p = subprocess.Popen([WORKER, cache], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding='utf-8', errors='replace', bufsize=1)
        self.n = 0
        self.errbuf = collections.deque(maxlen=4000)   # 只留尾部，够诊断用
        self._err_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._err_thread.start()

    def _drain_stderr(self):
        try:
            for line in self.p.stderr:
                self.errbuf.append(line.rstrip('\n'))
        except Exception:
            pass

    def _errtail(self, n=12):
        return '\n'.join(list(self.errbuf)[-n:])

    def call(self, method, payload, timeout=300):
        self.n += 1
        rid = str(self.n)
        msg = json.dumps({'id': rid, 'method': method, 'payload': payload}, ensure_ascii=False)
        self.p.stdin.write(msg + '\n')
        self.p.stdin.flush()
        t0 = time.time()
        while True:
            if time.time() - t0 > timeout:
                raise RuntimeError('worker 超时 %ds；stderr 尾部:\n%s'
                                   % (timeout, self._errtail()))
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError('worker 退出: %s' % self._errtail())
            line = line.strip()
            if not line.startswith('{'):
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get('id') != rid:
                continue
            return d

    def close(self):
        try:
            self.p.stdin.close()
            self.p.terminate()
        except Exception:
            pass


def main():
    args = [a for a in sys.argv[1:]]
    out = None
    cache = os.path.join(os.path.expanduser('~'), '.hokworker_cache')
    dbs, i = [], 0
    while i < len(args):
        if args[i] == '--out':
            out = args[i + 1]; i += 2
        elif args[i] == '--cache':
            cache = args[i + 1]; i += 2
        else:
            dbs.append(args[i]); i += 1
    if not out:
        raise SystemExit('缺 --out')

    w = Worker(cache)
    r = w.call('load', {'paths': [os.path.abspath(d) for d in dbs]})
    print('load:', json.dumps(r.get('data', r))[:300])
    items, page = [], 0
    while True:
        r = w.call('list', {'type': 'Texture2D', 'page': page})
        d = r.get('data') or {}
        got = d.get('items') or []
        items += got
        total = d.get('total', len(items))
        if not got or len(items) >= total:
            break
        page += 1
    print('Texture2D 共 %d 个' % len(items))
    ids = [x.get('assetId') or x.get('id') for x in items]
    os.makedirs(out, exist_ok=True)
    ok = 0
    for k in range(0, len(ids), 60):
        batch = ids[k:k + 60]
        r = w.call('export', {'assetIds': batch, 'format': 'png', 'output': out})
        d = r.get('data') or {}
        ok += d.get('success', 0)
        if d.get('failed'):
            print('  批次 %d 失败 %d' % (k // 60, d['failed']))
    print('导出成功 %d / %d → %s' % (ok, len(ids), out))
    w.close()


if __name__ == '__main__':
    main()
