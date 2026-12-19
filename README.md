# SAI Assign-Suggestion（建议分配：推荐理由提示词、接口与主管审批写回）

「会员空间平台」招商 AI 的 lead_assign 任务：程序排序桩先定前 3 名候选，AI 只为每位候选写一句推荐理由；后置校验保证顺序与集合不被 AI 改动，建议经招商主管 L2 复核后才写回 CRM 并通知被分配人。全虚构测试数据，无客户名称。

## 运行与测试

环境：Python 3.11+，PostgreSQL 16（统一技术约定）。配置只从环境变量读取：

| 环境变量 | 说明 | 默认（仅本地测试） |
|---|---|---|
| `SAI_DATABASE_URL` | SQLAlchemy 连接串 | `postgresql+psycopg2://postgres@127.0.0.1:5433/sai_2565` |
| `SAI_MAX_ATTEMPTS` | 模型调用重试上限（含首次） | `3` |
| `SAI_STUB_MODE` | `1`=依赖全部走桩（本单口径） | `1` |

```bash
pip install -r requirements.txt
# 测试会自动：确保库存在 → alembic upgrade head → 种子数据 → 跑用例
python -m pytest tests/test_acceptance.py -v
```

启动服务（可选）：

```bash
uvicorn app.main:app --port 8080
```

## 交付物与文件清单

| 文件 | 说明 |
|---|---|
| `prompt/prompt_v1.md` | 提示词 v1（脱敏输入、硬性约束、违规上下文插槽） |
| `prompt/meta.yaml` | 模型/限制/隐私/对接点元数据 |
| `prompt/output_schema.json` | 输出 Schema（additionalProperties=false；reason ≤40 字、caution ≤30 字可选） |
| `app/postval.py` | 后置校验函数（Schema + 顺序/集合一致性；不一致判失败并重试） |
| `app/main.py` | 接口：`POST /api/sai/leads/{lead_id}/assign-suggestion`（触发）、`GET` 同路径（返回候选/因子/理由）、`POST .../approval`（L2 复核回调） |
| `app/privacy.py` | [STAFF_n] 脱敏映射与出站快照断言助手 |
| `app/service.py` | 任务编排（重试循环、审批写回） |
| `stubs.py` | 接口桩：排序桩、模型网关桩、CRM 分配桩、消息中心桩、复核队列桩（S5-GW）、IAM 桩 |
| `alembic/` | 迁移（staff / leads / lead_assign_suggestions，统一七列约定） |
| `tests/` | pytest 用例（真实 PostgreSQL 16 上运行） |
| `evidence/verification.log` | 真实运行输出 |

## 接口行为

- `POST /api/sai/leads/{lead_id}/assign-suggestion`：触发任务。调用者经 `X-Staff-No` 头 + IAM 桩识别。线索已有负责人时返回 `409 ALREADY_ASSIGNED`，除非请求带 `reassign=true` 且调用者为主管（其余情况一律 409）。AI 输出违反 Schema 或顺序/集合与程序 top3 不一致 → 记录违规并带违规上下文重试，重试耗尽（`SAI_MAX_ATTEMPTS`）后建议置为 `failed`。建议通过后置校验时登记进招商主管复核队列（复核级别 L2，经 S5-GW 复核队列桩）；校验失败或重试耗尽不登记。
- `GET /api/sai/leads/{lead_id}/assign-suggestion`：返回最新建议（候选 staff_ref/姓名/因子原始值/理由/提醒、attempts、violations、status）。
- `POST .../approval`：L2 复核回调（主管 only）。`action=approve` + `selected_staff_id`（从候选选人）或 `manual_staff_id` + `manual_reason`（手动指定他人）；`action=reject`。审批通过后才调用 CRM 分配桩写回负责人，并经消息中心桩通知被分配人。

## 与其他工单的对接点（本单均为接口桩）

| 桩 | 上游工单 | 替换点 |
|---|---|---|
| `RankingStub.top3()` | S2 五因子排序 | 返回真实 top3（staff_no 顺序即排名） |
| `ModelGatewayStub.call_model()` | S5-GW 模型网关 | 真实模型调用 |
| `ReviewQueueStub.enqueue()` | S5-GW AI 复核队列 | 真实复核队列登记（建议通过后置校验时入队，复核级别 L2、指向招商主管） |
| `CrmAssignmentStub.assign_owner()` | S2-CRM | 真实 CRM 分配接口写回负责人 |
| `MessageCenterStub.notify_assignee()` | 平台消息中心 | 真实通知被分配人 |
| `IamStub` | S2-IAM | 身份/角色/数据范围 |

## 测试结果（真实运行，环境见 evidence/verification.log）

四条验收标准全部有对应测试：调换顺序判失败并重试（AC1）、审批前 CRM 桩零调用/审批后一条且负责人为主管选中的人（AC2）、409 ALREADY_ASSIGNED 与 reassign 权限矩阵（AC3）、模型请求体员工仅 [STAFF_n] 且无姓名（AC4）；另含 reason 41 字 / caution 31 字 / Schema 外字段 / 驳回不写回 / 非主管审批 403 / 手动指定须填原因等边界。L2 复核队列：建议通过后置校验时登记恰一条（复核级别 L2、指向招商主管、候选占位符与建议一致），校验失败或重试耗尽时队列为空。
