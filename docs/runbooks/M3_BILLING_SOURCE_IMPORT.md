# M3 原始账单来源导入

日期：2026-10-21。面向实施人员；当前不要求账号持有人操作。

## 先调用，再对账

用户已在本地提供两家推理 Key；无需再次填写，也无需先创建费用中心权限。真实生成尚未执行，没有本项目生成调用的账单可供导出。先完成完整消息计量、目标/报价依据和并发预算预留，经 Model Gateway 进行有界调用；账单到达前，实际费用保持 `unknown`，发送对应的预留继续占用。

产生真实记录后，优先带账号持有人按当时的官方控制台页面导出账单，再核对实际字段和粒度。推理 Key 与费用中心授权分别管理；不从个人目录寻找凭据，也不要求把任何密钥发到聊天中。当前 CLI 仅支持以下原生 API JSON，不接受尚未核实字段的控制台 CSV/Excel，不自动申请云权限或访问账单接口。

## 已实现的来源边界

- 百炼：阿里云费用中心 `DescribeInstanceBill` 的成功响应，`Data.Items` 数组、`PretaxAmount`，按 `NextToken` 连续分页。核对账期、付款与归属账号、产品和 CNY；不静默过滤外部行。
- 方舟：火山费用中心 `ListBillDetail`（`2022-01-01`）响应，`Result.List`、`PayableAmount`，按 `Offset/Limit/Total` 连续分页。核对账期、付款与归属账号、产品和 CNY；错误或部分结果警告拒绝导入。
- 单页最多 1 MiB，最多 64 页、合计 16 MiB。金额保留原十进制精度；退款及零金额仅作为来源报告值。重页、漏页、乱序、重复明细、混合账号/账期/产品、无效 JSON 均拒绝。

账单查询的 `RequestId` 是查询请求标识，不是推理请求标识。导入只证明本地文件已按支持的结构完整归档，不证明供应商真实性、最终出账、当前 IAM 授权或逐推理请求归属。`summary.json` 固定为 `unverified_uploaded_source`，不创建 `model_account_charge_v1` Evidence，不释放预算。它不能通过 `ModelChargeStatement` 校验。

## 实施入口

只有取得受控原件并核实其实际响应格式后，实施人员才准备清单。清单使用 `gridcrew.model.private-billing-import.v1` profile，包含 `provider`（`bailian`/`ark`）、字符串形式的 `account_id`、`product_code`、`billing_cycle`（`YYYY-MM`）、非空 UUID 的 `tenant_id`/`organization_id`/`workspace_id`，以及按顺序排列的 `pages`。每页包含同目录 JSON 文件名 `file` 和实际查询游标 `request_cursor`；第一页游标为空，方舟后续页为十进制 Offset。

清单范围是上传者声明，不能代替 IAM 授权。输入必须为当前 OS 用户所有的 `0600` 普通 JSON 文件；拒绝符号链接、硬链接、FIFO、隐藏配置文件及路径穿越。不要使用 `.env.m3` 作为清单。

```bash
.venv/bin/python -m scripts.import_m3_billing_source \
  --manifest /受控目录/manifest.json \
  --output-dir .tools/m3-billing-source-独立批次
```

输出目录必须是本 checkout `.tools/` 下尚不存在的目录，其父目录已经存在。目录 `0700`，文件 `0600`；保存原清单 `manifest.bin`、逐页原始字节 `page-0001.bin` 等、摘要 `summary.json`，完成标记暂存并成功刷新后，最后原子改名为 `complete.json`。输入不被改写，既有输出拒绝覆盖。写入中断时保留私有部分归档，缺少完成标记；复验必须使用新目录并保留旧失败。

退出 0 仅表示来源归档完成；退出 2 表示导入拒绝。终端仅输出固定状态、摘要路径和 `billing_verified=false`，不输出账号、原查询标识、账单行或金额。原件与私有日志不能提交 Git。

## 后续费用核验

受控账单生产者还需验证真实来源、出账状态及原请求归属，与 ModelCallSendBinding/StoredReceipt 和全部已发送尝试交叉核对，使用已有 M1 受保护 Artifact/Evidence 和收集者权限发布规范化费用证明。缺少细粒度来源时保持待对账，不能按 Token 单价、汇总均摊或上传者声明填成实际费用。

本入口不改变 500/100/30/1 元上限、8000/2000 Token 上限、主备目标或 S0 冻结文件。软件验证使用合成原生结构与真实本机文件/CLI，不构成供应商账单或真实费用验收；验证记录见[本轮执行记录](../tasks/GridCrew_M3_S3_原始账单来源导入执行记录.md)。

依据：[阿里云 DescribeInstanceBill](https://help.aliyun.com/zh/user-center/developer-reference/api-bssopenapi-2017-12-14-describeinstancebill)、[百炼账单说明](https://help.aliyun.com/zh/model-studio/bill-query-and-cost-management)、[火山费用中心接口概览](https://docs.volcengine.com/docs/BillingCenter/APIOverview-10?lang=en)、火山官方 SDK 的[分页返回结构](https://github.com/volcengine/volcengine-python-sdk/blob/master/volcenginesdkbilling/models/list_bill_detail_response.py)与[原始明细字段](https://github.com/volcengine/volcengine-python-sdk/blob/master/volcenginesdkbilling/models/list_for_list_bill_detail_output.py)。百炼[监控数据](https://help.aliyun.com/zh/model-studio/model-telemetry)不能代替账单金额。
