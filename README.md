# 校内网球赛事管理平台（Campus Tennis Club）

> **NIS3368《安全开发模型及安全编程》小组作业**  
> 面向校网球社单打赛事的全流程管理与安全开发实践平台，基于 **Python 3 + Django 5.2.20** 构建，覆盖认证与口令安全、工作组与角色权限、单打赛事排赛与积分、公告与核实指南、请假快照与本组审批、安全护栏赛事助手及只追加审计日志。

---

## 核心交付文档（`docs/submit/`）

所有课程考核要求提交的定稿文档均整理于 `docs/submit/`，配套 UML 图位于 `docs/img/` 与 `docs/puml/`，过程验收详档归档于 `docs/archive/`：

| 交付物 | 文档路径 | 说明 |
| --- | --- | --- |
| 需求规格说明书（SRS） | [docs/submit/需求规格说明书.md](docs/submit/需求规格说明书.md) | 21 功能用例、16 安全需求、7 滥用用例及四级追踪表 |
| 设计说明书（SDD） | [docs/submit/设计说明书.md](docs/submit/设计说明书.md) | 8 模块架构、数据字典、关键时序、安全设计与部署拓扑 |
| 威胁建模报告 | [docs/submit/威胁建模报告.md](docs/submit/威胁建模报告.md) | DFD + 17 条 STRIDE 威胁工作表（状态列全部更新完毕） |
| 测试计划与测试报告 | [docs/submit/测试计划与测试报告.md](docs/submit/测试计划与测试报告.md) | 50 条功能、25 条有效安全用例。[PR #8 验收](docs/archive/PR8本地验收记录.md)原版 165/165、本地 170/170，ST-25 本机依赖一致性通过，ST-26 见部署自检记录 |
| 部署手册 | [docs/submit/部署手册.md](docs/submit/部署手册.md) | 部署图定稿、华为云环境/步骤/配置清单、检查单与分级回滚方案 |
| AI 工具使用说明 | [docs/submit/AI工具使用说明.md](docs/submit/AI工具使用说明.md) | 对照课程四阶段规范的工具清单、边界说明与标注方式 |
| 作业提交检查表参考 | [docs/submit/小组作业提交清单说明.md](docs/submit/小组作业提交清单说明.md) | 对应《小组作业-第x组》填写说明 |

---

## 项目结构与八大模块

```text
tennis_match_platform/
├── src/
│   ├── accounts/    # 登录/锁定(5次10分钟)/防计时侧信道、选手自主注册、原子改密
│   ├── org/         # 工作组与人员档案增改删、停用即踢会话、角色分配与转组通知
│   ├── matches/     # 单打赛事、服务端报名窗、排赛冲突复核、并发认领、版本锁赛果与积分榜
│   ├── notice/      # 关联赛事公告发布、编辑与撤回（撤回 404 + XSS/CSP 防护）
│   ├── guide/       # 已核实网球社指南（双层核实门控，兼作助手本地知识库）
│   ├── leave/       # 请假原时段/身份快照、同组管理人员审批、并发去重与站内通知
│   ├── assistant/   # 安全护栏问答（可选在线公开解答/离线回退）、最大匹配排赛草案与调赛建议
│   ├── audit/       # 只追加不可篡改审计日志与管理人员多条件筛选查询
│   └── config/      # 安全配置、CSP 中间件与 HTTPS 生产部署配置
├── scripts/         # 端到端 HTTP 冒烟验收脚本（smoke_matches.py）
└── docs/
    ├── submit/      # 课程提交定稿文档
    ├── archive/     # 过程测试记录、缺陷跟踪表与立项交接详档
    ├── puml/        # 10 份 PlantUML 源码
    └── img/         # 10 张渲染后的 UML/DFD/部署图
```

---

## 本地快速运行与验证

> 环境要求：Python 3.10+（推荐在仓库根目录创建虚拟环境）。

```bash
# 1. 安装依赖（Django>=5.2.20,<5.3）
python -m venv .venv
.venv/bin/pip install -r src/requirements-demo.txt   # Windows 使用 .venv\Scripts\pip.exe

# 2. 初始化隔离演示库与双工作组样本（需位于 src/ 目录）
cd src
export DJANGO_DEBUG=true
export DJANGO_DB_PATH=/tmp/tennis-demo.sqlite3
python manage.py migrate --noinput
printf 'TennisDemo2026' > /tmp/demo.pw
python manage.py seed_tennis_club --password-file /tmp/demo.pw && rm -f /tmp/demo.pw

# 3. 启动本机演示服务（默认离线可用，打开 http://127.0.0.1:8000/）
python manage.py runserver 127.0.0.1:8000
```

演示账号（统一演示口令 `TennisDemo2026`）：管理人员 `club_manager_a` / `club_manager_b`、工作人员 `club_staff`、选手 `tennis_player_1`～`4`（亦支持 `/accounts/register/` 自主注册）、裁判 `tennis_ref_1`～`2`。

### 自动化测试与安全扫描

```bash
cd src
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --noinput
python -m bandit -r . -x .venv
```

---

## 小组分工

- **荣欣欣**（项目经理）：项目协调、审计日志与全局安全配置、选手注册与审计扩展、部署手册与汇报
- **李哲**（需求与设计工程师）：需求分析与 SRS、登录认证与口令修改安全实现
- **曾子恒**（需求与设计工程师）：系统设计与 SDD、STRIDE 威胁建模、组织与人员权限管理
- **周启泰**（开发工程师）：工程集成、单打赛事/公告/指南/赛事助手开发与联调部署
- **卢杨鹏**（测试与安全工程师）：请假模块与原时段快照、测试计划/安全报告与缺陷复测闭环
