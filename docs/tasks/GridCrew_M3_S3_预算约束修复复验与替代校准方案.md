# M3 S3 预算约束修复复验与替代校准方案

状态：具体修复及运行准备已完成，数据库执行、原库迁移与替代校准待本次范围批准。前一次[获准运行](GridCrew_M3_S3_原预算登记与首次校准运行执行记录.md)已在数据库提交时失败，独立只读核对确认 0 Task／0 占款／0 发送、Temporal 原执行不存在；原 500／100／30／1 元资金登记保留。

## 本次动作

1. 使用独立 PostgreSQL 测试容器、专用网络与新测试卷，运行当前 **156 项**数据库用例，含新增 9 项校准登记／首次回执回归、空库／M2 升级和既有预算用例。测试完成清理本次测试资源。原七项基础服务、卷和默认 bridge 的既有标识必须保持；发现变化立即停。
2. 仅在全部通过、原资源／原库身份和首次失败零发送状态复核一致后，对原 `gridcrew`／OID `16388` 应用 **0052 → 0053**。使用原 migrator 连接及 Alembic `upgrade 0053_m3_calibration_budget`，只更新预算一致性函数和迁移版本；不改旧迁移、不重建库、不重置资金、身份或关联资产。核对迁移前后原业务事实及唯一资金来源一致。
3. 核验实际 schema、原 API／IAM／Release／私有桶和预算后，使用新的准备请求进行**一次替代校准**。仍只一个诊断 Worker、最多 2 Task／8 请求／2 元预留，计入原 CNY 500／100／30／1 元；固定合成文本、Flash／Lite 北京目标、512 字节／64 输出 Token 不变。正常回执仍可能因 `framing_unverified` 在第一条后停止。
4. 保存本次真实结果与原件，结束诊断 Worker。任何失败、未知、超时或来源变化立即停；不自动再次运行，不释放未知费用占用，不因测试通过签正式计量或 M3 验收。

## 固定来源

- 修复代码指纹：`415facaa660d4983449868184613f32d6da723b065f8bd976995a9a6731afc7f`。
- 迁移文件：`migrations/versions/0053_m3_calibration_budget.py`，SHA `b5ad2737c57f0b5034bc73e26cb183e6199e1369c04a8bc565317ce31ce8f77e`。
- 复验计划：`.tools/m3-calibration-package-20261022/budget-fix-final/database/plan.json`，SHA `8680fb33beaba26d05bb0c0ade5fef0bda3213fd01652f9f3f4255e047892e8f`，项目 `gridcrew-m3-db-89fd8cfefd3f`。
- 替代校准准备：`.tools/m3-calibration-package-20261022/budget-fix-final/calibration/plan.json`，SHA `cdd42328ea138b1f9c40247d6403be3e31169a2cb7139eff7d0761f9bf2cd2e7`；请求 `42491e6b-477b-40c9-8e71-d417b3aaf4aa`。
- 原失败请求 `3f3548c3-17e2-43e8-8af7-96b85d29b3d1`、严格 Plan 和启动标记保持原件；不会沿旧绑定重建快照。新严格 Plan／凭据内存快照仅在获准运行且前置全部通过时创建。
- 原预算来源 `.tools/m3-funding/m3-acceptance-v1.source.json` 已存在；本次只查询核验，**不再次登记资金**。

复验入口为 `.venv/bin/python -m scripts.verify_m3_database --plan <上述数据库计划> --execute`；替代校准入口为 `.venv/bin/python -m scripts.run_m3_calibration --plan <上述校准准备> --run`。两个包均已离线加载核对，尚未启动。软件验证结果和失败记录见[本次执行记录](GridCrew_M3_S3_原预算登记与首次校准运行执行记录.md)。若验证导致修复源码变化，先更新具体包与记录，再按本次同一修复范围继续；不得因此扩大模型或费用范围。

## 本次范围的理由

前次许可明确“不迁移原库”和“只运行一次”，已经以失败终止；其严格 Plan／启动标记禁止重建快照。因此需要批准这次包含修复验证、原库迁移与一次替代运行的完整范围，不重复申请已完成的依赖、外发、预算额度或身份登记。以前默认 bridge 标识变化的原因仍未查明，独立测试必须保留原资源盘点和停止条件。

原 API 继续复用。普通 Worker、前端、正式模型评测／发布保持关闭；不扩大账号权限，不连接客户系统，S8 仍另行授权。
