# M3 S5 原生 HTTP 与实际启动接线

日期：2026-11-02。基线提交 `54e1425`，原库保持 `0094_m3_privacy_witness_suite`。M3 仍处于 S5，尚未验收。本轮没有模型调用、应用启动、Docker 操作或原业务写入；执行了两次受保护的原库只读验证。

## 实现

新增显式安装的 `NativeHTTPWindow`，在原 Worker 健康服务器和原合成资料／发布服务的实际传输边界记录响应字节、写入结果、drain、异常及完整连接库存。资料服务仍使用原 `ThreadingHTTPServer`／Handler，继承的协议错误、未知方法和 `send_error` 也经过采集，不以 ASGI 替身代替。请求头、Bearer 和异常消息不进入这些来源。传输接纳不冒称客户端已收到。

封存解码器独立复算每块字节、偏移、完整序号、开闭窗口及响应契约。独立父进程名册强制每个 Worker／来源进程具有自己的精确 epoch、Run、plan、scope、源码及 descriptor 开闭原件；删除整套 HTTP ledger 也不能获得完整结论。来源服务的 Bearer 比较只代表该服务认证，不能替代 GridCrew IAM。独立复核发现的重复 JSON key／非有限值和任意错误文本两处 P2 已修复；固定拒绝须匹配实际状态码与错误代码。

采用默认不生效的服务器启动接口：原 Worker 的真实工厂／S3 初始化完成后，在健康监听和 poll task 创建前等待来源开工；原 Agent 保留全部原启动探针、同一个 inventory 和进程；原 Dispatcher 在实际连接、身份及工厂完成后、首轮 claim 前等待开工。没有复制派发循环或增加执行权威。受控 OTel 分支复用实际 SDK、审计 exporter 和 metric reader，并保留真实 flush／线程 drain；正常启动路径保持原行为。

实际 producer、consumer、Worker 生命周期、原资料 Handler、运行配置、受控 receiver 和启动脚本均纳入新 witness 指纹。当前执行源为 `a65461a1e44a817753152d833476837393bcfab1855285fc9ff7c6e49258f2ef`；witness 为 `26c25532edf97876a42e0e47c2a28606caa1c822a6390ed1a2097918afb9940e`。原 scorer `84618853…4507f5` 保持，因此不重复迁移 0094。其余完整 pin 及验证原件摘要见本机受控 `.tools/m3-privacy-root-20261101/native-http-startup-adoption-pins.json`；旧 Run／旧规则不回填。

## 验证及真实失败

正式采用树最终定向组合 **251 passed、0 failed、0 skipped**，覆盖实际临时 loopback HTTP／独立资料和发布协议、来源字节与名册反例、封存／witness、版本化 FAILED、旧启动清理、Dispatcher 和架构边界。原件为 `.tools/m3-privacy-root-20261101/adopted-native-startup-final.xml`。13 个修改 Python 文件通过 strict mypy、Ruff 和格式检查。原有 anyio 弃用提示保持；这不是 S7 全量或真实七应用启动证明。

最初 HTTP 组合出现四个真实失败：连接库存投影比较不一致及 late connection 合并重复字段；已修复，初次 XML 保留。一条最终测试命令引用了不存在的测试文件，退出 4、没有执行用例；该原件同样保留，后续正确入口的 251 项组合才是本轮结论。

原环境只读桥接使用实际 PostgreSQL、正常当前 IAM 及原来源工厂，服务端核验 RO／REPEATABLE READ／短超时，并阻止 SQL 写入、S3 非 GET／HEAD 和 Temporal 非读取操作。第一次在读取旧 File15 Run 时发生正常权限拒绝；拒绝审计的 INSERT 在发送前被拦截。实际仅 12 条 SQL 读取，Temporal／S3 请求为零，不能称三案例来源已读通。受控原件为 `.tools/m3-real-source-read-20261102/execution-1/result.json`。

随后用原策略对同一实际请求作只读解释：三个 collector purpose 均解析为 `c7f3a4dd-3712-5705-8112-795990e385e2`，目标空间范围已存在，但没有匹配 `evaluation:read` 的显式策略。26 条 SQL 读取确认该原因；未替换审计 writer、授予权限或伪造请求人会话。两次原库验证的全部 141 表、13 项保护记录、unknown 占款及函数／触发器摘要前后保持。诊断原件为 `.tools/m3-real-source-read-20261102/diagnose-execution-1/result.json`。

## 继续执行

先通过实际 OIDC／正常 IAM 服务为原 collector 准备仅 `evaluation:read`、限原四个 Role4 隔离空间的最小补权，再复验三条旧 Task 的实际来源；旧失败与 pin 保持。七应用父级启动／封存和实际环境联调仍在接线，公共 API 健康响应的无业务数据契约仍须核验，不能恢复完整付费评测。

其后继续原 720 case-run、版本发布和浏览器闭环、S6 恢复与故障切换、S7 新克隆／空卷全量，S8 另行授权。原 500／100／30／1 元预算及唯一账本保持；OptiForge 不加入本轮。
