# 学习分析优化 Stage 1：学习状态统计完善

> 状态：**Stage 1 完成，等待批准 Stage 2**。
> 本轮只实现学习状态统计，未实现 AI 诊断、推荐融合、部署或数据库迁移。

## 1. 已确认规则

- 统计窗口：最近 **30 天**。
- 有效答题少于 **3 次**：`confidence=insufficient`（样本不足）。
- 连续答错达到 **2 次**：`risk=true`（风险信号）。
- 保留历史累计统计与现有部分正确权重；累计 `score/status` 算法不变。
- 推荐仍默认只使用 `published`；不自动发布 pending；不改变题目状态。

## 2. 实现内容

### 2.1 后端

文件：`backend/app/services/learning_analysis_service.py`

新增常量：
- `STATS_WINDOW_DAYS = 30`
- `MIN_VALID_ATTEMPTS = 3`
- `RISK_CONSECUTIVE_WRONG = 2`

`compute_mastery` 与 `compute_type_mastery` 在原有累计字段基础上新增：

| 字段 | 含义 |
|---|---|
| `recent_attempts` | 近 30 天答题数 |
| `recent_correct/wrong/partial` | 近 30 天结果分布 |
| `recent_score` | 近 30 天得分（部分正确按配置权重） |
| `previous_score` | 前一个 30 天窗口得分（30–60 天） |
| `trend` | `improving / stable / declining / unknown` |
| `consecutive_wrong` | 近 30 天末尾连续 `wrong` 次数（部分正确/正确会中断） |
| `risk` | 连续答错 ≥2 |
| `confidence` | `insufficient / low / medium / high` |
| `last_attempt_at` | 最近答题时间 |

规则：
- 累计 `attempts/score/status` 完全保留；
- 趋势要求近窗、前窗各有至少 3 次；差值 ≥ +0.10 为上升，≤ -0.10 为下降，否则稳定；不足为 `unknown`；
- 置信度按累计样本：<3 不足、<6 低、<10 中、≥10 高；
- 连续错误只统计近 30 天，且要求最新一次仍在窗口内；
- 知识点统计按题目-知识点关联展开；题型统计按题目 `q_type`。

### 2.2 前端

文件：`frontend/app/pages/learning-analysis/index.vue`

知识点/题型掌握表新增展示：
- 累计次数、近 30 天次数与得分；
- 趋势（上升/稳定/下降/数据不足）；
- 置信度（样本不足/低/中/高）；
- 连续答错风险 Badge。

## 3. 测试结果

- 后端全量（含独立 MySQL）：**826 passed, 0 skipped**
- 学习分析服务测试：17 项
- 学习分析 API 测试：4 项
- 前端：**21 files / 248 tests passed**
- 前端构建：`pnpm generate` 成功

新增测试覆盖：
- 30 天窗口与前窗趋势（3 次前窗错误 + 3 次近窗正确 → improving）；
- 样本 <3 → `insufficient`、趋势 `unknown`；
- 连续两次错误 → `consecutive_wrong=2`、`risk=true`；
- 累计统计、部分正确权重、题型统计保持。

## 4. 数据与生产状态

- 生产 DB head：`9e634e4c3b9a`（无迁移变更）
- 当前数据：知识点 315、活跃题 82、题目关联 140、学生 1、答题 20
- 本轮未部署生产；生产仍运行 `20261122-8dd3d2a-formula-fix`
- 未修改题目、知识点、题目关联、ChromaDB；未调用 AI
- 本轮修改未提交 Git（等待整体阶段完成/授权）

## 5. 已知限制

1. 趋势没有考虑题目难度变化，只是近/前窗口得分对比；
2. 连续答错只按 `wrong`，部分正确会中断连续；
3. 置信度阈值为固定规则，未做统计显著性检验；
4. 未处理时区差异（按服务端 UTC 时间计算）；
5. 前端仅展示统计，不展示 AI 诊断（Stage 2）；
6. 推荐算法未改变（Stage 3）。

## 6. 下一步

等待用户批准 **Stage 2：DeepSeek AI 学习诊断**。批准后计划：
- 用户主动触发诊断；
- 复用现有 DeepSeek `deepseek-flash`；
- 结构化输出薄弱知识点/错误原因/先修漏洞/建议阶段/证据/置信度；
- 不落库、不保存历史；
- AI 不可用或非法 JSON 时明确失败，不影响规则推荐。
