# 学习分析优化 Stage 2：DeepSeek AI 学习诊断

> 状态：**Stage 2 完成，等待批准 Stage 3**。
> 只实现用户主动触发的诊断；不落库、不保存历史、不改变统计事实、不部署生产。

## 1. 实现内容

### 后端

文件：`backend/app/services/learning_analysis_service.py`、`backend/app/api/v1/endpoints/learning_analysis.py`

新增：
- `diagnose_student(db, subject_id, student_id)`：用户主动触发；
- `POST /api/v1/learning-analysis/students/{student_id}/diagnose?subject_id=...`；
- 复用现有 `resolve_active_provider` + `get_ai_provider` + `chat_stream`，不新增 AI 服务；
- 输入由程序统计生成：累计/近 30 天、趋势、置信度、薄弱知识点、先修关系、错题摘要、题型掌握；
- 只把“候选知识点”（薄弱点 + 未掌握先修）提供给 AI，并校验 AI 返回的 ID 必须在该候选集合内；
- 输出结构：诊断摘要、数据不足标记、置信度、薄弱知识点（含证据）、先修漏洞、错误模式、建议阶段/难度、训练目标、建议。

异常与安全：
- 无激活模型 → HTTP 503；
- AI 超时/失败 → HTTP 503，并提示“规则推荐仍可正常使用”；
- 非法 JSON/结构错误 → HTTP 502；
- 非法/越界知识点 ID 被过滤并写入 warnings；
- **不写数据库、不保存诊断历史、不修改掌握度/答题记录/题目**。

### 前端

文件：`frontend/app/pages/learning-analysis/index.vue`

- 「掌握度与报告」新增「AI 学习诊断（DeepSeek）」按钮；
- 展示 Provider/模型、数据不足提示、诊断摘要、薄弱知识点及证据、先修漏洞、错误模式、建议阶段/难度、训练目标与建议；
- 诊断失败显示错误提示，页面下方规则统计、推荐和报告继续可用；
- 切换学生/刷新时清空旧诊断结果，避免跨学生显示错误诊断。

## 2. 真实 DeepSeek 验证

- Provider：`DeepSeek`（id=2）
- 模型：`deepseek-flash`（id=4）
- 调用对象：生产库学生 id=4（只读上下文，不写诊断）
- 实际结果：
  - `available=true`
  - `provider=openai`（底层接口类型）、`model=deepseek-flash`
  - `insufficient=false`
  - 建议阶段：1（基础补弱）
  - 薄弱知识点：241 勾股定理逆定理的应用
  - 先修漏洞：240 勾股定理的逆定理
  - 错误模式：概念不清/知识点混淆、计算错误/粗心失误、思路错误/方法不会
- 本次诊断未产生任何数据库写入。

## 3. 测试结果

- 后端全量（含独立 MySQL）：**830 passed, 0 skipped**
- 学习分析服务测试：21 项
- 学习分析 API 测试：4 项
- 前端：**21 files / 248 tests passed**
- 前端构建：`pnpm generate` 成功

新增测试覆盖：
- 结构化诊断成功、Provider/模型记录、知识点 ID 校验；
- AI 返回越界知识点被过滤并告警；
- AI 超时/调用失败返回 503 且不影响规则推荐；
- 未配置激活模型返回 503；
- 诊断前后答题记录数量不变（不落库）。

## 4. 当前状态

- 生产仍运行 `20261122-8dd3d2a-formula-fix`；Stage 1/2 代码未部署；
- 数据库 head 仍为 `9e634e4c3b9a`（本阶段无迁移）；
- 当前数据：知识点 315、活跃题 82、题目关联 140、学生 1、答题 20；
- 未修改题目/知识点/ChromaDB；未调用除诊断外的 AI 业务写入；
- Stage 1/2 修改未提交 Git。

## 5. 已知限制

1. 诊断严格限定在“薄弱 + 未掌握先修”候选集内，若候选为空，AI 可能只返回数据不足/空结论；
2. 诊断不保存历史，刷新后需重新触发；
3. 每次点击都会真实调用 DeepSeek（尚未做缓存/频率限制）；
4. AI 诊断是建议，不修改程序掌握度；
5. 趋势/连续错误规则沿用 Stage 1，未做认知诊断模型；
6. 尚未把诊断结果接入推荐评分（Stage 3）。

## 6. 下一步

等待批准 **Stage 3：训练目标与推荐算法融合**：
- 保留现有 +10/+5/+3/+2 规则；
- 将诊断的薄弱知识点/建议阶段/难度作为加权与召回信号；
- 增加章节/领域召回、知识点多样性、近期推荐去重；
- 保持 published 默认、AI 失败回退规则推荐；
- 不逐题调用 AI。
