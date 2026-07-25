# GridCrew M-1C：编码前收口整改与M0基线冻结任务书

> 适用对象：Codex  
> 当前产品版本：GridCrew R1  
> 当前研发阶段：M-1已执行，进入M0前收口  
> 本任务性质：文档、架构语义、验证与Git基线整改  
> 明确禁止：提前执行M0、开发正式应用代码、由Codex自行重写M0正式任务书

---

## 0. 任务定位

你正在处理的项目是 **GridCrew 电力行业数字员工平台**。

此前已完成M-1“编码前启动准备与治理基线建立”，已形成：

- 根目录`AGENTS.md`；
- 产品资料归档；
- 架构基线；
- 10份初始ADR；
- 领域模型、统一事件、安全基线和术语表；
- R1需求追踪矩阵；
- R1开发任务总纲；
- 一份简略的M0范围摘要；
- 基线验证脚本。

经独立检查，M-1主体方向正确，但尚存在若干编码前必须收口的问题。本任务的唯一目标是：

> **修正M-1遗留问题，冻结可直接进入M0的文档、语义、验证和Git基线。**

本任务完成后必须停止，等待用户独立验收。不得自动执行M0。

---

## 1. 本任务的权威输入

开始前必须依次读取：

1. 根目录`AGENTS.md`；
2. `docs/index.md`；
3. `docs/architecture/index.md`；
4. `docs/tasks/index.md`；
5. `docs/baseline/index.md`；
6. `docs/architecture/ARCHITECTURE_BASELINE.md`；
7. `docs/architecture/DOMAIN_MODEL.md`；
8. `docs/architecture/EVENT_CATALOG.md`；
9. `docs/architecture/SECURITY_BASELINE.md`；
10. `docs/architecture/GLOSSARY.md`；
11. `docs/architecture/OPEN_QUESTIONS.md`；
12. `docs/tasks/GridCrew_R1开发任务总纲.md`；
13. 当前简略版M0任务书；
14. PRD V2.2、完整开发计划V2.2和高保真原型说明；
15. 用户同时提供的：
    - 原M-1任务书；
    - 本轮M-1C收口任务书；
    - **由用户提供的《GridCrew M0：终局架构冻结与工程骨架正式任务书》**。

### 1.1 文档权威要求

用户提供的M0正式任务书是M0唯一权威任务书。

Codex在本轮只能：

- 验证该文件完整可读；
- 将其按指定路径归档；
- 更新索引和引用；
- 计算并记录SHA-256。

Codex不得：

- 改写M0正式任务书；
- “优化”M0范围；
- 替换其中技术路线；
- 将当前简略M0摘要继续作为权威文件；
- 提前执行M0内容。

如用户未提供M0正式任务书文件，立即停止并报告。

---

## 2. 开工前强制检查

修改任何文件前，必须输出：

1. 当前文件树；
2. 当前工作目录完整路径；
3. 路径是否包含空格、中文或特殊字符；
4. Git仓库状态：
   - 当前分支；
   - 是否有提交；
   - 工作区状态；
   - 本地`user.name`和`user.email`是否配置；
   - 是否存在远程仓库；
5. 当前所有任务书列表；
6. 原M-1任务书是否已归档；
7. M0正式任务书是否已由用户提供；
8. 现有源资料文件名是否为正常中文，是否出现`#Uxxxx`编码；
9. 运行当前基线验证脚本的原始结果；
10. 本任务执行计划。

不得跳过检查直接修改。

---

## 3. 本轮必须解决的问题

本轮必须完整解决以下问题。

### P0-1：M-1任务和结果未进入工程审计链

必须归档：

```text
docs/tasks/
├─ GridCrew_M-1_编码前启动准备与治理基线建立任务书.md
├─ GridCrew_M-1_执行与验收报告.md
└─ GridCrew_M-1C_编码前收口整改与M0基线冻结任务书.md
```

要求：

- 原M-1任务书使用用户提供的原文件，不得根据记忆重写；
- M-1执行报告依据Codex已返回的正式结果整理；
- 报告必须明确：
  - Git未提交原因；
  - 验证命令和结果；
  - 已冻结决策；
  - 待确认问题；
  - 当前独立检查发现的整改项；
- 更新`docs/tasks/index.md`；
- 文档状态明确标记：
  - M-1：已执行，待收口后正式封板；
  - M-1C：执行中/完成；
  - M0：未开始。

### P0-2：当前简略M0文件不再作为正式任务书

现有简略M0文件只是范围摘要，不足以直接执行。

处理方式：

1. 创建目录：

```text
docs/tasks/archive/
```

2. 将当前简略M0文件移动并重命名为：

```text
docs/tasks/archive/GridCrew_M0_范围摘要_V0.1_已废止.md
```

3. 在文件首部增加醒目标记：

```text
状态：Superseded
替代文件：../GridCrew_M0_终局架构冻结与工程骨架正式任务书.md
说明：本文件仅保留历史，不得作为Codex执行依据。
```

4. 将用户提供的M0正式任务书原样归档为：

```text
docs/tasks/GridCrew_M0_终局架构冻结与工程骨架正式任务书.md
```

5. 记录其SHA-256；
6. 更新所有索引、README、PROJECT_STATUS和R1总纲中的M0引用；
7. 全局搜索确认没有任何文档把旧摘要称为正式任务书。

不得对用户提供的M0正式任务书正文做任何修改。

### P0-3：修复领域模型语义冲突

更新`DOMAIN_MODEL.md`、`GLOSSARY.md`、相关ADR和需求追踪矩阵。

#### 3.3.1 岗位与权限角色必须分离

当前`Role`语义混合，必须调整为：

- `PositionTemplate`：平台或租户可复用的岗位模板；
- `Position`：租户组织内实际岗位；
- `AccessRole`：RBAC权限角色；
- `PermissionPolicy`：ABAC及风险条件策略；
- `DigitalEmployee`：稳定员工身份；
- `EmployeeRelease`：不可变员工发布版本。

禁止继续使用一个`Role`同时表示岗位和RBAC权限。

#### 3.3.2 数字员工身份与发布版本必须分离

明确：

- `DigitalEmployee.employee_id`是稳定身份；
- `DigitalEmployee`本身不携带可变版本号作为主身份；
- 岗位、Skill、模型、知识、工具、记忆和权限的可执行快照固化在`EmployeeRelease`；
- 正式Task必须锁定`employee_release_id`；
- 员工升级不得静默改变运行中任务；
- `EmployeeRelease`为不可变版本资产。

#### 3.3.3 Task与Temporal权威边界必须明确

明确：

- PostgreSQL保存Task业务事实：
  - 标题；
  - 目标；
  - 发起人；
  - 参与者；
  - 交付物引用；
  - 业务状态投影；
- Temporal保存正式执行事实：
  - Workflow生命周期；
  - 等待；
  - 重试；
  - 恢复；
  - 取消；
  - 补偿；
- PostgreSQL中的执行状态只是Temporal投影；
- `WorkflowExecutionReference`保存：
  - `workflow_id`；
  - `run_id`；
  - Namespace；
  - Workflow Type；
  - Task Queue；
- 禁止Task表形成可独立推进的第二状态机。

#### 3.3.4 Artifact与Evidence关系

补充：

- Artifact是交付成果或大型中间产物；
- Evidence是支撑事实、来源和执行真实性的证据；
- 一个Artifact可关联多个Evidence；
- Evidence不得被大模型生成文本替代；
- Evidence需记录checksum、source、request_id、service/model version和data_time。

### P0-4：统一事件Envelope和幂等语义

更新`EVENT_CATALOG.md`。

#### 3.4.1 定义统一Event Envelope

所有内部事件至少包含：

```text
event_id
event_type
schema_version
tenant_id
organization_id
workspace_id
actor_id
actor_type
occurred_at
correlation_id
causation_id
trace_id
idempotency_key
payload
```

说明：

- `event_id`：消息级唯一标识；
- `schema_version`：事件契约版本；
- `correlation_id`：同一业务链路；
- `causation_id`：直接触发本事件的上一事件或命令；
- `trace_id`：可观测链路；
- `idempotency_key`：业务操作幂等，不等同于事件ID。

#### 3.4.2 修复有碰撞风险的幂等键

不得继续使用以下容易碰撞的方式作为唯一业务幂等依据：

```text
tenant_id:task_id:step:status
tenant_id:approval_id:decision
tenant_id:task_id:failed
```

改为原则：

- 事件投递去重使用`event_id`；
- 有序状态变更使用对象`version`或`sequence`；
- 外部副作用使用稳定`operation_id`；
- 审批轮次使用`approval_round`；
- Workflow命令使用`command_id`；
- Tool调用使用`tool_call_id`和外部幂等键；
- 同一状态允许在不同轮次重复发生。

#### 3.4.3 Workflow不得直接访问消息总线

明确发布链路：

```text
Temporal Workflow
→ 调用确定用途的Activity
→ 写业务投影或Outbox
→ Event Publisher发布
→ 消费者处理
```

事件目录中区分：

- 业务语义生产者；
- 技术发布者。

Workflow代码不得直接访问数据库、HTTP或消息总线。

### P0-5：扩充安全基线

更新`SECURITY_BASELINE.md`，至少增加以下内容：

1. 身份认证与授权执行点；
2. 人类、数字员工、服务身份和外部系统身份映射；
3. Temporal Client、Worker和Namespace权限；
4. API、Workflow和Tool Gateway三层权限校验；
5. PostgreSQL租户隔离策略；
6. 对象存储Bucket/Key前缀隔离；
7. TLS和静态加密原则；
8. Secret Manager边界；
9. 日志、Trace和Evidence脱敏；
10. Connector网络出口、域名和IP白名单；
11. Tool调用白名单和参数Schema校验；
12. Prompt Injection、工具注入和回执伪造；
13. 审计日志追加写、保留和导出；
14. 软件供应链、依赖许可证和SBOM原则；
15. 非生产环境数据要求；
16. 高风险动作和生产控制永久边界；
17. M0、M1、M6分别需要落地的安全事项。

不得把尚未实现的安全功能宣称为已完成。

### P0-6：增强基线验证脚本

增强：

```text
scripts/verify_project_baseline.py
```

至少支持以下检查：

- 必需文件和目录；
- 源资料SHA-256；
- Markdown相对链接；
- DOCX能否作为有效ZIP打开；
- 原型入口HTML是否存在；
- 原型主要相对资源是否存在；
- 文件名是否包含`#Uxxxx`；
- 文件名是否出现Unicode替换字符；
- 任务书权威关系；
- 正式M0任务书存在且旧摘要标记Superseded；
- M-1任务、报告和M-1C任务均已归档；
- 领域术语不再使用混合`Role`；
- Event Envelope字段完整；
- 需求追踪CSV字段和唯一ID；
- `.env`、密钥、证书、Token常见文件未入仓；
- 临时Office文件未入仓；
- 产品名统一为GridCrew；
- Git分支和工作区状态（存在Git时）；
- Markdown中不存在指向旧M0摘要的权威链接。

建议增加参数：

```text
--strict
--check-git
--check-prototype
--check-docx
--check-archive
```

脚本只能检查，不得自动删除或修改文件。

### P0-7：建立跨平台、中文文件名安全的打包验证

创建：

```text
scripts/package_project_baseline.py
scripts/verify_portable_archive.py
```

要求：

#### 打包脚本

- 使用Python标准库`zipfile`；
- 保留UTF-8中文文件名；
- 不把正常中文转为`#Uxxxx`；
- 默认排除：
  - `.git/`；
  - 缓存；
  - 日志；
  - `.env`；
  - Docker数据；
  - 临时Office文件；
- 生成ZIP后输出SHA-256；
- 不修改源文件；
- 不覆盖已有包，除非显式指定`--force`。

#### 可移植性验证

必须：

1. 在临时空目录解压新ZIP；
2. 检查中文文件名；
3. 运行解压目录中的：

```bash
python scripts/verify_project_baseline.py --strict --check-docx --check-prototype
```

4. 确认无需重命名即可通过；
5. 删除临时验证目录；
6. 生成验证报告。

本轮不得把含`.git`的ZIP作为默认交付包。

### P0-8：更新源资料和任务清单

更新：

- `docs/baseline/SOURCE_MANIFEST.md`；
- `docs/index.md`；
- `docs/tasks/index.md`；
- `docs/architecture/index.md`；
- `docs/baseline/index.md`；
- 根目录`README.md`；
- `PROJECT_STATUS.md`。

要求区分：

- 产品权威源；
- 架构基线；
- 任务历史；
- 当前正式任务书；
- 已废止文件；
- 验证脚本；
- 当前阶段。

`PROJECT_STATUS.md`完成后应显示：

```text
Current Release: R1
Current Milestone: M-1C
M-1: Completed
M-1C: Completed
M0: Ready, Not Started
Git Baseline: Committed / Waiting for local identity
```

### P0-9：处理开放问题

更新`OPEN_QUESTIONS.md`。

由用户提供的M0正式任务书已经冻结的内容，应从“开放”调整为：

- Resolved by M0 formal task；
- 记录决定；
- 记录生效里程碑；
- 记录关联文档。

仍未由M0解决的问题继续保持开放，例如：

- R1首批真实Skill；
- R1首批真实Connector；
- Dify是否作为R1能力开发平台；
- 记忆和向量检索的最终实现；
- 客户身份系统适配优先级。

不得擅自替用户决定首批真实业务场景。

---

## 4. Git收口要求

### 4.1 分支

如果仓库仍无提交且分支为`master`：

```bash
git branch -m main
```

如果已有提交或远程分支，先检查影响，不得擅自改写。

### 4.2 Git身份

只检查本仓库本地配置：

```bash
git config --local user.name
git config --local user.email
```

如未配置：

- 不得伪造；
- 不得修改全局配置；
- 完成全部文件整改与验证；
- 在最终报告中给出用户需执行的命令；
- 不创建提交。

### 4.3 基线提交

只有在以下条件全部满足且本地身份已配置时才能提交：

- 严格验证通过；
- 新ZIP可移植性验证通过；
- M0正式任务书已归档且未被修改；
- 旧M0摘要已标记Superseded；
- Git分支为`main`；
- 无密钥或临时文件。

推荐提交信息：

```text
chore: close GridCrew pre-development baseline
```

不得自动推送远程仓库。

---

## 5. 本轮禁止事项

禁止：

- 执行M0；
- 初始化React、FastAPI或Temporal工程；
- 创建Docker Compose正式基础设施；
- 安装大量应用依赖；
- 编写业务代码；
- 创建ORM或迁移；
- 修改PRD、开发计划和原型业务内容；
- 修改用户提供的M0正式任务书正文；
- 让Codex自行选择并替换M0技术路线；
- 删除历史文件而不归档；
- 用打包工具再次生成`#Uxxxx`文件名；
- 使用假Git身份；
- 自动推送远程仓库；
- 因方便而弱化Temporal、Gateway、多租户、Evidence或安全边界。

---

## 6. 验收命令

至少执行并记录：

```bash
python scripts/verify_project_baseline.py --strict --check-git --check-docx --check-prototype --check-archive
python scripts/package_project_baseline.py
python scripts/verify_portable_archive.py
git status
git branch --show-current
git diff --check
```

如环境不支持某项参数，必须先实现后再执行，不得省略。

还必须全局搜索：

```text
#U
GridCrew_M0_终局架构冻结与工程骨架任务书.md
Role
PostgreSQL/Temporal 引用
Temporal Workflow | 直接生产事件
task_id:step:status
approval_id:decision
```

逐项确认不存在未整改的错误语义。

---

## 7. 完成标准

只有全部满足才可标记M-1C完成：

- M-1任务和执行报告已归档；
- M-1C任务书已归档；
- 用户提供的M0正式任务书原样归档；
- 旧M0摘要已归档并明确Superseded；
- 岗位与权限角色已分离；
- 数字员工稳定身份与EmployeeRelease已分离；
- Task和Temporal权威边界明确；
- 统一Event Envelope完成；
- 幂等语义修正；
- Workflow事件发布边界明确；
- 安全基线扩充；
- 验证脚本增强；
- 中文文件名打包和解压验证通过；
- 索引、Manifest、状态和追踪矩阵同步；
- 严格验证全部通过；
- Git状态清晰；
- 如身份已配置，基线提交创建成功；
- 未提前执行M0；
- 未修改M0正式任务书正文。

---

## 8. 停止条件

遇到以下情况立即停止并报告：

- 用户未提供M0正式任务书；
- 原M-1任务书无法获得；
- 权威Word或原型文件损坏；
- 正常中文文件名在本地也已损坏；
- 修复需要修改权威产品源内容；
- Git已有未说明历史或远程冲突；
- SHA-256与Manifest不一致；
- 需要决定首批真实Skill、Connector或客户业务场景；
- 需要执行M0才能完成本轮；
- 需要删除用户文件；
- 需要使用虚假身份提交。

---

## 9. 最终汇报格式

### 9.1 总体结论

- M-1C是否完成；
- 是否具备进入M0条件；
- Git基线是否提交；
- 是否存在阻断项。

### 9.2 整改结果

逐项对应P0-1至P0-9说明。

### 9.3 文件变更

分类列出：

- 新增；
- 移动；
- 修改；
- 归档；
- 未修改的权威文件。

### 9.4 M0正式任务书完整性

必须报告：

- 路径；
- 文件大小；
- SHA-256；
- 是否逐字未修改；
- 旧摘要归档路径。

### 9.5 验证结果

列出所有命令、返回状态和关键输出。

### 9.6 可移植ZIP结果

列出：

- ZIP路径；
- SHA-256；
- 解压目录；
- 中文文件名检查；
- 解压后严格验证结果。

### 9.7 架构语义修正

说明：

- Position/AccessRole；
- DigitalEmployee/EmployeeRelease；
- Task/Temporal；
- Event Envelope；
- 幂等；
- Workflow/Outbox；
- 安全基线。

### 9.8 Git状态

列出：

- 分支；
- 提交哈希或未提交原因；
- 工作区状态；
- 未配置身份时的用户命令。

### 9.9 待确认问题

只列真正仍需用户决策的问题。

### 9.10 下一步

仅允许说明：

> M-1C独立验收通过后，可单独下发并执行用户提供的GridCrew M0正式任务书。

不得自动开始M0。

---

## 10. 执行指令

现在开始执行本任务。

先完成第2章“开工前强制检查”，展示检查结果和执行计划；确认输入齐全后再修改。

完成后必须停止，不得执行M0。
