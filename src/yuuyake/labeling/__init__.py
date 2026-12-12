"""标注（见 docs/PLAN.md 阶段 2、docs/DESIGN.md「标注」）。

已有：``vlm``——视觉大模型弱标签（经 Claude Code 逐个事件调用，永久存档到 ``labels/vlm/``）。

整体设计：以「相机 × 日期 × 日出/日落」为标注单元，0–4 级火烧云强度 + 覆盖率 + 峰值时刻；
人工金标准与视觉大模型弱标签分开存放，记录标注者、模型版本和提示词版本。
标注写到 ``labels/``，以 ``(camera_id, event_date, event)`` 关联索引里的 windows 表。
"""
