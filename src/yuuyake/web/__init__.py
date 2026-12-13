"""网页：推测、回顾、看板、说明（见 docs/DESIGN.md「网页」）。

- ``repo``：只读汇总索引、推测存档和标签；
- ``auth``：人工打分的登录（访问密钥 + 一年有效的 cookie）；
- ``app``：路由、静态文件（仓库的 ``web/``）、原图和写接口。

只用标准库；由 ``python -m yuuyake web serve`` 启动，前面由 nginx 做 TLS。
"""
