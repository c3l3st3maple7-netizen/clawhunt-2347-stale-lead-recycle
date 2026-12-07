# 【S3-SALES-008】7 天无跟进自动回收公海的定时任务与预警

每小时（Asia/Shanghai）执行的 `recycle_stale_leads`：对 `pool_status=owned` 且处于
`new / contacted / visit_scheduled / quoting` 的线索，按 `max(last_follow_up_at, assigned_at)` 计时，
满 5 天发一次「2 天后将回收」提醒，满 7 天回收至公海（`owner_id=NULL`、`pool_status=public`、
`recycle_count+1`、写归属日志、通知负责人与主管），并在线索上写入 `recycled_from_owner_id` 与
`reclaim_blocked_until`（默认回收后 15 天）。任务幂等、按 500 条分批提交、输出处理数量日志。
`contracting` / `signed` 永不回收。

- 技术栈：Python 3.11+ / SQLAlchemy 2 / Alembic / PostgreSQL 16（psycopg 3）
- 数据：全部为虚构测试数据，交付物中不含客户名称与真实个人信息。

## 目录

```
app/
  models.py        # sales_lead / ownership_log / notify_log / team_member / pool_config
  service.py       # run(): 扫描、5/7 天判定、回收、通知、分批提交
  follow_up.py     # 有效跟进判定（渠道、10 字、48 小时窗口）——唯一刷新计时器的入口
  pool_config.py   # 公海参数读取（默认 7 / 5 / 15，坏配置回退）
  db.py            # engine / session
migrations/versions/0001_baseline_crm.py        # 上游 CRM 表（读）
migrations/versions/0002_add_recycle_fields.py  # 本单新增字段、通知台账、扫描索引
scripts/run_job.py  # 生产入口（cron），无 DDL、失败返回非 0
scripts/demo.py     # 可复现场景，产出 docs/run-log-sample.txt
scripts/test.sh     # 真实 PG16 + ruff + mypy + pytest 一条命令
deploy/crontab      # 每小时第 5 分钟、TZ=Asia/Shanghai 的调度配置
tests/              # 70 个用例，全部注入冻结时间 NOW
```

## 快速开始

```bash
pip install -r requirements.txt

sh scripts/test.sh                      # 启动本地 PG16(TCP+SCRAM) → ruff → mypy → pytest
# 或使用已有数据库：
export DATABASE_URL='postgresql+psycopg://user:pass@host:5432/qa'
python -m alembic upgrade head
python -m pytest -v

python -m scripts.demo                  # 复现 5 天提醒 / 7 天回收 / 第二次运行不重复
python -m scripts.run_job               # 生产入口（每小时由 cron 调用）
```

`scripts/pg_start.sh` 优先使用 `pg_config` 找到的 PostgreSQL；没有时使用本工作区的
`PG_BIN`/`PG_LIB`（PG 16.4）。测试结束会停库，不残留 postgres 进程。

## 验收标准对照

| # | 验收标准 | 实现 | 测试 |
|---|---|---|---|
| 1 | 第 5 天发提醒、第 7 天回收的时间点测试（冻结时间） | `run(now)` 注入固定时刻；`elapsed >= warn_days` / `>= recycle_days` | `test_day5_sends_one_warning_and_second_run_does_not_repeat`、`test_exactly_five_days_warns`、`test_one_second_before_five_days_does_not_warn`、`test_day7_recycles_with_bookkeeping_notifications_and_log`、`test_exactly_seven_days_recycles`、`test_one_minute_before_seven_days_only_warns` |
| 2 | `contracting` 阶段满 7 天未跟进不被回收 | 只扫描 4 个可回收阶段（白名单，未知阶段默认不回收） | `test_contracting_and_signed_are_never_recycled`、`test_all_four_recyclable_stages_are_targeted`、`test_unknown_stage_is_not_recycled` |
| 3 | 连续运行 2 次，回收与提醒均不重复（幂等） | 行锁 `FOR UPDATE SKIP LOCKED` + `sales_notify_log` 唯一键 `ON CONFLICT DO NOTHING` + 提交后才发送通知 | `test_two_runs_are_idempotent`、`test_warning_then_recycle_never_duplicates_notifications`、`test_concurrent_run_skips_rows_locked_by_another_run`、`test_day5_sends_one_warning_and_second_run_does_not_repeat` |
| 4 | 回收后 `reclaim_blocked_until` = 回收时间 + 15 天 | `current + timedelta(days=cfg.reclaim_block_days)`，随回收同一事务写入 | `test_day7_recycles_with_bookkeeping_notifications_and_log`（断言到微秒差值）、`test_pool_config_row_drives_the_thresholds`（配置 20 天时 = +20 天）、`test_reclaim_block_survives_second_cycle` |

## 规则实现细节

**回收对象**：`deleted_at IS NULL AND pool_status='owned' AND stage IN ('new','contacted',
'visit_scheduled','quoting')`。`contracting`、`signed` 与任何未知阶段都不在集合内。

**计时起点**：`max(last_follow_up_at, assigned_at)`（`app/service.py::timer_start`）。两者皆空视为脏数据，
跳过并打 WARNING；起点晚于当前时间 5 分钟以上（时钟异常）也跳过，不回收。

**有效跟进**（`app/follow_up.py`）——只有有效跟进会刷新 `last_follow_up_at`：

| 规则 | 实现 |
|---|---|
| 类型为 电话 / 微信 / 上门拜访 / 到访参观 | `FOLLOW_UP_CHANNELS = {phone, wechat, onsite_visit, walk_in_visit}`，其余（如 email）拒绝 |
| 内容不少于 10 字 | 去掉首尾空白后按字符数计；`"  123456789  "` 也会被拒 |
| 发生时间不早于提交时间 48 小时 | `occurred_at >= submitted_at - 48h`，正好 48 小时通过、48 小时零 1 秒拒绝 |
| （防御）时间必须是带时区的时刻，且不能在未来 | 拒绝 naive datetime；未来超过 5 分钟（时钟偏差容差）拒绝 |

非法跟进抛 `InvalidFollowUp`，`last_follow_up_at` 不变；已回收（`pool_status != owned`）或软删除的线索也拒绝。
这样「一个 9 字微信」或「3 天前补录的跟进」不会悄悄把回收计时器推后。

**5 天提醒**：每个计时周期（`cycle_key = 起点按 Asia/Shanghai 格式化为 YYYYMMDDHHmm`）只发一次，
文案 `2 天后将回收，请尽快跟进：<公司名>`。已到 7 天的线索直接回收、不再补发提醒。

**7 天回收**（同一事务内完成）：

- `recycled_from_owner_id = 原 owner_id`（先取原值再置空）
- `owner_id = NULL`、`pool_status = 'public'`、`recycle_count = coalesce(recycle_count, 0) + 1`
- `sales_ownership_log` 追加 `action='recycle'`, `from_owner=<原负责人>`, `to_owner=NULL`
- 通知负责人（「线索已回收至公海：…」）与其主管（「<owner> 的线索被回收：…」）；主管缺失或等于本人时只发一条
- `reclaim_blocked_until = 回收时间 + reclaim_block_days`（默认 15 天，迁移 0002 新增该字段）

**公海参数**：`sales_pool_config`（公海设置工单维护，本单只读）按 `org_id` 读取，默认 7 / 5 / 15。
缺行用默认值；坏配置（`warn_days >= recycle_days`、非正数、超过 365）逐项回退并打 ERROR，
避免「提醒永远不触发」这类静默失效。`run(..., recycle_days=, warn_days=)` 仅用于运维补跑与测试。

## 幂等与并发

1. **行锁**：批次查询带 `FOR UPDATE SKIP LOCKED`。两个重叠运行不会同时处理同一条线索——后来的运行直接跳过
   被锁住的行（`test_concurrent_run_skips_rows_locked_by_another_run`）。
2. **唯一台账**：`sales_notify_log UNIQUE(lead_id, kind, cycle_key)`，用 `INSERT … ON CONFLICT DO NOTHING
   RETURNING id` 原子占位。即使两个进程都判定「该提醒」，也只有一条能插入成功并发送。
3. **提交后才发送**：通知先入台账、随批次提交，提交成功后才调用通知接口。进程崩溃时不会出现
   「已发送但事务回滚 → 下次再发」的重复；代价是极端情况下最多丢一次发送，台账保留 payload 可重放。
4. **回收态本身即幂等**：`pool_status` 变为 `public` 后不再进入扫描集合，`recycle_count` 不会重复自增。

通知失败（网关异常）不会回滚已提交的回收：记录 `notify_failed` 与堆栈，继续后续批次
（`test_notification_failure_does_not_roll_back_the_recycle`）。

## 批量提交

按 `id` 键集分页（每批 500 条），每批 `commit()` 一次并统计 `batches`；不把全表读进内存。
500 条 1 批、501 条 2 批、自定义 `batch_size=2` 时 5 条 3 批均有测试覆盖。
扫描索引 `ix_sales_lead_recycle_scan (pool_status, stage, assigned_at) WHERE deleted_at IS NULL`
以 `pool_status` 打头——任务是跨 org 扫描的，原来以 `org_id` 打头的索引在这里用不上。

## 迁移

- `0001_baseline`：上游 CRM 表（`sales_lead`、`sales_ownership_log`、`sales_team_member`、`sales_pool_config`）。
- `0002_recycle_fields`：`recycled_from_owner_id`、`reclaim_blocked_until`、`recycle_count` 的 NULL 回填与
  NOT NULL/DEFAULT、`sales_notify_log`（含唯一键与级联删除）、扫描索引。
- `alembic upgrade head` → `downgrade base` → `upgrade head` 往返通过；`alembic check` 输出
  「No new upgrade operations detected」；`tests/test_migrations.py` 用 `compare_metadata` 断言模型与迁移无漂移。
- 任务启动时不再执行任何 DDL（原 `create_all` 已移除），schema 只由 Alembic 管理。

## 调度与运行

`deploy/crontab`：`TZ=Asia/Shanghai`，`5 * * * *` 每小时第 5 分钟执行 `python -m scripts.run_job`。
任务内部只比较 UTC 时刻、按 Asia/Shanghai 生成周期键，因此换时区运行不会改变判定结果。
运行结束输出一行汇总：`scanned / warned / recycled / skipped / batches / notified / notify_failed / elapsed_ms`；
异常时记录堆栈并以退出码 1 结束，便于 cron 告警。

## 运行日志样例

`docs/run-log-sample.txt`（由 `python -m scripts.demo` 实际运行生成，冻结 now=2026-12-06T03:00Z）：

```
=== run #1 (hourly cron tick, 11:00 Asia/Shanghai)  now=2026-12-06T03:00:00+00:00 ===
INFO  app.service org=...0001 pool config recycle_days=7 warn_days=5 reclaim_block_days=15
stats={'scanned': 3, 'warned': 1, 'recycled': 1, 'batches': 1, 'skipped': 0, 'notified': 3, 'notify_failed': 0}

=== run #2 (next hourly cron tick, 12:00 Asia/Shanghai)  now=2026-12-06T04:00:00+00:00 ===
stats={'scanned': 2, 'warned': 0, 'recycled': 0, 'batches': 1, 'skipped': 0, 'notified': 0, 'notify_failed': 0}
```

两次运行对应相邻的两个整点（上海 11:00 → 12:00），即 cron 的每小时一次；第二次没有任何新增回收或提醒，
即幂等性的直观证据。`docs/run-log-sample.txt` 还包含通知清单、两次运行后的线索状态（含 contracting 未被回收、
`reclaim_blocked_until` 恰好为回收时刻 +15 天）与归属日志。

## 测试

`sh scripts/test.sh`，真实 PostgreSQL 16.4（TCP + SCRAM-SHA-256）：

```
postgres: PostgreSQL 16.4 on x86_64-pc-linux-gnu, ...
All checks passed!                      # ruff
Success: no issues found in 13 source files   # mypy
70 passed in 43.68s                     # pytest
```

`docs/test-results.txt` 为原始输出。全部时间用例注入冻结时间 `NOW = 2026-12-06T03:00Z`（上海 11:00），
不依赖机器时钟。

## 对接点（当前为桩）

| 依赖 | 本仓库实现 | 上线替换 |
|---|---|---|
| 平台通知接口 | `NotifyStub.send(user_id, body)`，记录到内存供断言 | 换成平台通知客户端（同签名），失败重试与告警沿用 `notify_failed` |
| 公海参数配置 | 只读 `sales_pool_config` 表 + 默认 7/5/15 | 由公海设置工单的表/接口提供，字段名保持不变 |
| 跟进录入 | `app/follow_up.py::record_follow_up` 提供统一校验并刷新计时器 | 跟进工单的接口在写入前调用同一函数 |
| 归属日志 | `sales_ownership_log` 追加 `action='recycle'` | 沿用归属工单的日志表，不做结构变更 |

## 边界与已知限制

- 单次运行只处理「运行时刻已满 5/7 天」的线索；补跑更早时刻需显式传入 `now`（`run` 参数，供运维/测试）。
- 通知为「至多一次」：提交后发送若进程恰好崩溃，该次通知丢失，需按 `sales_notify_log` 重放。
- 扫描按 `id` 键集分页，保证不重不漏；跨 org 大表的分页排序依赖主键索引，未额外做分区。
- 钉住上游表的基线迁移是为可独立部署而重建的虚构结构；接入真实上游时以本单 0002 的增量为准。
- 未包含微信/短信通道、权限校验与前端页面，均在本单范围之外。

## 数据保密

所有公司名、人员 ID 均为虚构；仓库不含客户名称、真实个人信息与任何密钥。数据库连接只从环境变量读取。
