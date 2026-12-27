# PR #7 整改复测与验收记录

2026-12-27 · 校内网球赛事管理平台 · 本地复测

**结论**　[PR #7](https://github.com/charchar2333/tennis_match_platform/pull/7) 的五项整改全部通过。两个追加边界也已验证，分别为服务层拒绝旧场次对象，以及已批准请假的待调赛场次不可认领。建议通过本地演示验收。

| 核对项 | 结果 |
| --- | --- |
| 代码 | [main@4bd6792](https://github.com/charchar2333/tennis_match_platform/commit/4bd6792ce5d15878933a46003a1004e2a0222020)，包含 PR #7 合并提交 `1b8a7fd`。未包含 PR #8 |
| 环境 | Windows，Python 3.13.11，Django 5.2.20，SQLite 3.51.0。在线问答关闭 |
| 专项复测 | 在部署仓库单独选跑 5 项，5/5 通过，耗时 15.640 秒 |
| 全量回归 | 同一提交的独立副本运行 152 项，152/152 通过，0 失败、0 错误、0 跳过，耗时 131.755 秒。专项 5 项已包含在内 |
| HTTP 联调 | `scripts/smoke_matches.py` 通过。使用临时库、7 个虚构账号和本机独立端口。未向演示库写入测试数据 |
| 部署检查 | `check` 通过，模型无迁移差异。原演示库 `migrate --check` 通过，待迁移数 0。部署配置自检仅提示 W005、W021 |

## 1　整改项与需求追踪

下表沿用[需求追踪清单](需求追踪与执行清单.md)中的业务编号。序号仅用于本次复测，不增加 FT、ST 或历史 BUG 的统计数量。

| 序号与整改项 | 对应需求及用例 | 操作与实际结果 | 判定 |
| --- | --- | --- | --- |
| 1　赛果登记和发布时机 | UC-13、UC-14，SEC-REQ-08，FT-25、FT-26、ST-07 | 未来场次不显示登记入口，登记和发布均返回 400。未写入成功审计，未计入积分榜。缺开赛时间被拒，恰好到开赛时刻可处理 | 通过 |
| 2　旧页面发布和认领 | UC-11、UC-12，SEC-REQ-12，FT-21、FT-23 | 修改场地后，旧版本或缺少版本号的发布请求返回 400，认领请求返回 409。场次未被发布或占用，无成功审计。刷新后发布和认领均返回 200。服务层直接接收旧场次对象也拒绝发布 | 通过 |
| 3　可认领场次与请假联动 | UC-12、UC-16、UC-18，SEC-REQ-12，FT-23、FT-31、FT-42 | 开赛前和开赛时刻可认领，开赛后或已认领时不再显示空缺。选手请假获批且仍待调赛时，列表空缺为 0，详情提示待调赛，助手不推荐，直接认领返回 409 | 通过 |
| 4　赛果审计 | UC-14，SEC-REQ-07，FT-11、ST-11 | 同一人发布两场赛果，各有独立审计。逐条核对场次、原状态、胜方和比分。第三场无比分时不写空的 `score=` 字段 | 通过 |
| 5　单轮排赛 | UC-19，FT-35 | 四人中仅一对已有交手记录，生成 2 场，无重复对阵、无人轮空。六人奇环样例生成 3 场，6 人各出场一次 | 通过 |

### 可复查的自动化用例

前四项见 [MatchFlowTests](../../src/matches/tests.py)，第五项见 [TennisAssistantDeveloperTests](../../src/assistant/tests.py)。从仓库根目录运行以下 PowerShell 命令。先激活项目虚拟环境，使用未占用的本机端口。数据库路径只用于本次测试进程。

```powershell
$env:AI_ONLINE_ENABLED = "false"
$prefix = Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N'))
$env:DJANGO_DB_PATH = "$prefix-check.sqlite3"
$env:DJANGO_TEST_DB_PATH = "$prefix-test.sqlite3"
$cases = @(
    "matches.tests.MatchFlowTests.test_unstarted_fixture_blocks_result_record_and_publish"
    "matches.tests.MatchFlowTests.test_stale_page_cannot_publish_or_claim_modified_fixture"
    "matches.tests.MatchFlowTests.test_claimable_consistency_across_catalog_detail_assistant_and_claim"
    "matches.tests.MatchFlowTests.test_result_publish_audit_records_target_winner_and_score_across_matches"
    "assistant.tests.TennisAssistantDeveloperTests.test_single_round_matching_avoids_unnecessary_byes_uc19"
)
Push-Location src
try {
    python manage.py check
    python manage.py makemigrations --check --dry-run
    python manage.py test @cases --noinput -v 2
    python manage.py test --noinput
    python ../scripts/smoke_matches.py . 18847
} finally {
    Pop-Location
}
```

## 2　补充核验

**HTTP 联调。** [联调脚本](../../scripts/smoke_matches.py)通过真实回环 HTTP 请求验证报名、排赛、认领、赛果发布、请假及人工调赛。两名裁判同时认领，一方返回 200，另一方返回 409。未来场次登记返回 400，已开赛场次登记、发布均返回 302。请假提交、审批和改场均返回 302，改场后新安排可见，原场次的待调赛提示消失。

**单轮匹配对照。** 对固定 6 人的 15 个潜在对阵逐一标记是否已交手，共 2¹⁵ = 32,768 种组合。对照算法选取首位选手，分别枚举轮空或与每个可用对手配对，再递归求剩余人数的最大可排场数。逐一比对 [排赛函数](../../src/assistant/workflows.py)的场数、人员范围、出场唯一性与历史对阵排除条件。

| 可排场数 | 0 场 | 1 场 | 2 场 | 3 场 |
| --- | ---: | ---: | ---: | ---: |
| 历史组合数 | 1 | 191 | 7,753 | 24,823 |

全部组合均与对照结果一致。此项仅验证六人条件下的单轮配对，不覆盖场地、时间或裁判分配，也不计入 152 项 Django 测试。

## 3　验收范围与后续事项

- [本地部署检查](../submit/部署手册.md)沿用原 7 个账号。登录、注册和两份样式表可访问，匿名访问请假页跳转登录。认证后的业务流程由独立联调库验证。
- 后续确认本期仅使用公网 IP，BUG-001、BUG-002 按[缺陷跟踪表](缺陷跟踪表.md)列为不适用。ST-26 仍需复核实际传输保护与 90 天运维留存。
- 本轮没有重新执行华为云联调、真实在线问答、浏览器双端走查、Bandit 或 pip-audit。相关历史结果和时间见[测试报告](../submit/测试计划与测试报告.md)。
- 本次只更新本地部署与验收记录。PR #8 合入后的复测结果见[PR #8 本地验收记录](PR8本地验收记录.md)。
