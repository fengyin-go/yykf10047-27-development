# 实验记录协作台

实验室人员协同管理实验方案、试剂配制批次和观测记录，按项目归属核对实验结论。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 实验项目 | `project` | 实验项目 | 项目名称、立项日期、研究目标 |
| 实验方案 | `protocol` | 实验方案 | 方案编号、方案版本、适用范围 |
| 试剂配制 | `reagent` | 试剂配制 | 试剂名称、配制日期、批次编号 |
| 样本登记 | `sample` | 样本 | 样本编号、样本类型、采集日期 |
| 观测记录 | `observation` | 观测记录 | 观测时间、观测指标、测量数值 |
| 仪器校准 | `instrument` | 仪器校准 | 仪器名称、校准日期、校准结果 |
| 实验结论 | `conclusion` | 实验结论 | 结论编号、关联方案、结论摘要 |
| 偏差记录 | `deviation` | 偏差记录 | 偏差描述、发现时间、影响评估 |
| 温控日志 | `temperature` | 温控日志 | 记录时间、设定温度、实际温度 |
| 耗材领用 | `consumable` | 耗材领用 | 耗材名称、领用数量、领用日期 |
| 标本制作 | `specimen` | 标本制作 | 标本编号、来源样本、制作方法 |
| 培养监测 | `culture` | 培养监测 | 培养基批号、接种日期、生长状态 |
| 灭菌记录 | `sterilization` | 灭菌记录 | 灭菌方法、灭菌温度、持续时间 |
| 溶液标定 | `solution` | 溶液标定 | 溶液名称、标定日期、标定浓度 |
| 检测方法 | `method` | 检测方法 | 方法编号、方法来源、适用范围 |
| 方法验证 | `validation` | 方法验证 | 验证方法、验证参数、回收率值 |
| 废液处理 | `waste` | 废液处理 | 废液类型、产生日期、处理方式 |
| 安全巡检 | `safety` | 安全巡检 | 巡检日期、巡检区域、隐患描述 |
| 标准物质 | `reference` | 标准物质 | 物质名称、证书编号、定值日期 |
| 同行评审 | `review` | 同行评审 | 评审编号、评审意见、评审日期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 交接补录（标本保存位置缺失，S14 / S15 场景）

标本制作新增「交接补录凭证」流程，入口为前端导航 **样本交接清单**（`/handover`），
标本制作页（`/specimen`）内嵌同一办理台，样本登记页（`/sample`）每行提供「查看交接」。

领域逻辑全部在 `backend/app/services/handover.py`，专用路由在 `backend/app/routers/handover.py`；
服务启动（lifespan）与 `POST /api/handover/scenario/load` 幂等载入初始场景：

- `S14`：保存位置为「待补」，原经办人凭原交接单申请 A 位，接班人凭**更正交接单**申请 B 位；
- `S15`：同样待补，但**只能接收 A 位**；A 位若被 S14 占用，S15 当班须等待。

核心约定：

- 登记凭证必须留存**原标本号**与**来源样本**；可用样本号经 `GET /api/specimen?来源样本=...`
  或 `GET /api/handover/by-sample/{样本号}` 查到待补标本；无有效位置时交接为空且不能出具回执，
  响应/页面会给出原因（含据原单判断 S15 当班能否办理）。
- `POST /api/handover/requests` 提交补录申请，在单个 `BEGIN IMMEDIATE` 事务内判定：
  同一标本同时只有一个在用位置（更正交接单可取代同标本旧申请并释放旧位），
  同一位置不能重分给另一件标本；冲突申请落库为「冲突/已拒绝」失败项，
  可经 `POST /api/handover/requests/{id}/continue` 凭**原单**继续（申请编号不变）。
- 幂等：请求体 `幂等键/idempotency_key/request_id` 或 `Idempotency-Key` 头优先；
  缺键时按业务内容指纹去重。丢失补录回包后原样重试返回第一次处理结果（`replayed: true`），
  不重复建申请、不重复占位置。
- 分配成功的补录结果同步到样本交接清单（`GET /api/handover/list`）；
  交接员经 `POST /api/handover/list/{id}/receive` 按**实际接收位置**办理，生成不可变交接回执
  （`GET /api/handover/receipts`）。回执快照当时实际接收地；
  `POST /api/handover/specimens/{code}/relocate` 交接后调位只新增调位记录与新占用，不改旧回执。
- 通用资源契约同样可用：`GET/POST /api/handover`（凭证模块）、
  `POST /api/specimen/{id}/actions` 支持动作 `登记补录凭证 / 提交补录 / 办理交接 / 继续办理 / 调整位置`，
  业务参数放在 `ActionPayload.values`，幂等键放在 `idempotency_key`。
- 验收脚本：`scripts/verify_http.py`（真实 HTTP + 三线程并发，26 项断言）；
  领域与契约测试：`backend/tests/test_handover_s14.py`（`pytest tests/`）。

