# 第三方对抗性 QA 记录（S3-SALES-008）

审查对象：本仓库全部代码、迁移、测试与 README；基准为工单范围说明与 4 条验收标准。
所有「修复」均已落到代码/迁移/测试中，`sh scripts/test.sh` 在 PostgreSQL 16.4 上全绿。

| # | 级别 | 发现 | 影响 | 修复 / 证据 |
|---|---|---|---|---|
| 1 | 高 | 有效跟进规则（电话/微信/上门拜访/到访参观、≥10 字、不早于提交 48 小时）完全未实现，只信任表里的 `last_follow_up_at` | 一条 2 字微信或 3 天前的补录就能把回收计时器推后，7 天回收形同虚设 | 新增 `app/follow_up.py`（`FOLLOW_UP_CHANNELS`、`MIN_CONTENT_LENGTH=10`、`MAX_BACKDATE=48h`），`tests/test_follow_up.py` 17 例（含 9/10 字、48h 整点、未来时间、naive 时间） |
| 2 | 高 | 回收/预警天数只存在于函数默认参数，没有读取公海参数配置 | 客户改了公海设置不生效，违反工单范围 | `app/pool_config.py` 读 `sales_pool_config`（默认 7/5/15），`tests/test_pool_config.py` 10 例；每个 org 独立配置有集成测试 |
| 3 | 高 | 没有 Alembic：只有一段裸 SQL，且模型与迁移是两套真相 | 上线时字段缺失/类型漂移，`reclaim_blocked_until` 可能不存在 | 0001 基线 + 0002 增量；`tests/test_migrations.py` 用 `compare_metadata` 断言无漂移；CI 跑 `upgrade → downgrade base → upgrade`，本地亦验证通过、`alembic check` 无待生成操作 |
| 4 | 高 | 通知在事务提交前发送：提交失败或进程回滚后重试会重复发送 | 违反「连续运行 2 次不重复」 | 通知先写台账、随批次提交，提交成功后才发送；`test_notification_failure_does_not_roll_back_the_recycle` |
| 5 | 高 | 「先查是否发过、再插入」存在竞态，两个进程可同时判定未发送 | 并发下重复提醒 | `sales_notify_log` 唯一键 + `INSERT … ON CONFLICT DO NOTHING RETURNING` 原子占位 |
| 6 | 高 | 两次运行重叠时都会把同一条 owned 线索回收（`recycle_count` 双增、两条归属日志） | 幂等失效 | 批次查询 `FOR UPDATE SKIP LOCKED`；`test_concurrent_run_skips_rows_locked_by_another_run` 用第二个连接持锁验证扫描为 0 |
| 7 | 中 | 一次 `SELECT` 把全部 owned 线索读进内存再逐条处理 | 10 万级线索时内存与延迟失控 | 改为按 `id` 键集分页，每批 500 条提交；500/501/自定义 batch 三组测试 |
| 8 | 中 | `lead.recycle_count += 1` 在历史 NULL 上会抛 `TypeError`，而迁移未处理该列 | 回收批次中途失败 | 0002 回填 NULL、设 NOT NULL + DEFAULT 0；代码用 `(recycle_count or 0) + 1` |
| 9 | 中 | `assigned_at`、`last_follow_up_at` 都为空时静默跳过；起点在未来时也没有告警 | 脏数据不可观测，可能永久滞留 | 打 WARNING 并计入 `skipped`；`test_future_dated_lead_is_skipped_not_recycled` |
| 10 | 中 | `run(now=naive datetime)` 会被当成服务器本地时区，截止时间偏移最多一天 | 测试/补跑结果不可信 | `_as_utc` 拒绝 naive 时间并抛 `ValueError`；有测试 |
| 11 | 中 | 通知接口一抛异常整轮任务中断，已处理批次与后续批次状态不一致 | 单点失败扩大 | 捕获并计 `notify_failed`，记录堆栈后继续 |
| 12 | 中 | 逐条查询主管（N+1），且 `sales_team_member` 只按 `owner_id` 主键，跨 org 可能取到别家的主管 | 性能与越权通知 | 每 org 批量预取；主键改为 `(org_id, owner_id)`；主管等于本人时只发一条 |
| 13 | 中 | 原迁移索引以 `org_id` 打头，而任务是跨 org 扫描，索引用不上 | 全表扫描 | 改为 `(pool_status, stage, assigned_at) WHERE deleted_at IS NULL`；`test_recycle_scan_index_is_partial` |
| 14 | 中 | `run_job` 启动时 `Base.metadata.create_all()`，且异常也返回 0 | 生产上绕过迁移、cron 永远认为成功 | 移除 DDL；异常记录并以退出码 1 结束；`tests/test_run_job.py` 端到端验证成功/失败两种路径 |
| 15 | 低 | `sales_notify_log`、`sales_ownership_log` 缺 `org_id`；台账无外键/级联；`created_at` 无服务端默认 | 审计与清理困难 | 增加 `org_id`、外键 `ON DELETE CASCADE`、`created_at DEFAULT now()`、`(org_id, created_at)` 索引 |
| 16 | 低 | 公海配置若 `warn_days >= recycle_days`，提醒永远不会触发且无任何日志 | 静默失去 5 天预警 | 逐项校验并回退默认，打 ERROR；`test_invalid_config_falls_back_to_defaults` |
| 17 | 低 | 通知文案未包含验收要求的「2 天后将回收」原文 | 语义不符 | 固定文案并断言（`WARN_BODY`） |
| 18 | 低 | README 缺运行方式、调度配置、日志样例、对接点与限制 | 审核无法复现 | README 重写；`deploy/crontab`；`docs/run-log-sample.txt` 由真实运行生成 |

## 仍然存在的边界（已在 README 声明）

- 通知为「至多一次」：提交成功后进程崩溃会导致该次通知丢失，需按台账重放（这是为了满足「不重复」而选择的取舍）。
- 未做分区/归档；跨 org 大表按主键分页。
- 上游表以虚构基线重建；接入真实上游时只应用 0002 的增量。
