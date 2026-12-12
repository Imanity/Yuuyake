"""相机源适配器。每个源一个模块，负责：URL 规则、页面 / 接口解析、目录构建、使用条件与署名。

新增相机源时：
1. 在本包新建 ``<source>.py``，提供与 ``jma_volcam`` 相同形状的函数；
2. 在 ``docs/research/camera-sources.md`` 记录条款、规格、限速要求；
3. 生成 ``config/cameras/<source>.json``，人工核实信息写进 ``<source>_overrides.json``。
"""
