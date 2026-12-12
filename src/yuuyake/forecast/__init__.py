"""预测（见 docs/PLAN.md 阶段 4–5、docs/DESIGN.md「预报」）。

已有：
- ``models``：各数值模式的起报周期、发布延迟，以及「某个发布时刻能用上哪一次运行」的规则；
- ``openmeteo``：Open-Meteo Single Runs API 客户端（多坐标批量、按响应头节流）；
- ``geometry``：沿太阳方位角取样点；
- ``baseline``：基线火烧云指数 v0（分层云量的经验公式）和「只看云量」的朴素基线；
- ``issue``：一次预报发布的完整流程和永久存档（``derived/forecast/``）。

规划中：物理光线追踪核心、相机观测算子（把预测渲染到相机视场里与实况比较）、
卫星外推、统计标定层（GBDT / 有序 logistic）。
"""
