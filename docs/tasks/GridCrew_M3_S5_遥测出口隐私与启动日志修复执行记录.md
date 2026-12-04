# M3 S5 遥测出口隐私与启动日志修复执行记录

日期：2026-10-23。基线：`9676f3b2d0e47f436da83e0af06a68266f7b4348`；分支：`codex/m3-limited-parallel-20261004`。

状态：本笔实现与定向软件验证完成，M3 尚未验收。当前整体实施阶段另见[阶段接续](GridCrew_M3_当前阶段与剩余门禁_20261023.md)。真实存储探针／新一次校准仍沿用原待确认请求，本轮不执行这些操作。

## 实际缺口与修复

原 `PrivacySpanExporter` 只过滤 Span 正文，原样保留 Resource 与 InstrumentationScope。已从本笔基线加载原代码，使用锁定 OpenTelemetry 1.44.0 的实际 OTLP 编码器复现：环境／探测器资源属性、资源 schema、scope 名称／版本／属性／schema 可进入实际 protobuf。原始载荷阳性及修复后的精确字段集合均独立检查，测试不只搜索合成标记，也不以 `to_json` 或 exporter SUCCESS 证明安全。

Trace 现在仅输出固定服务角色、环境值域和规范实例 UUID；未知服务明确归为未分类。scope 只保留注册标识，任意版本／schema／属性移除。使用 `Resource(...)` 构造出口视图，避免 `Resource.create(...)` 再次加入环境和探测器字段。固定 HTTP 路由目录由实际注册路由核对，Trace／指标共用，正文即使长得像路径也不能变成已注册路由。原 Span／业务异常及因果链不修改；ID、时间、状态、采样标志和 SDK 原有丢弃计数保留，包括 event／link 属性丢弃数。

原指标直接导出，Resource／scope、仪表名／描述／单位、点标签和 exemplar 标签均可携带任意文本。新增 `PrivacyMetricExporter` 接到默认实际 runtime，只允许已注册的 41 类仪表及其精确单位、数据类型和完整标签值域；描述由固定目录提供。非法仪表／点保持缺失，不改成零、不删标签后合并。原资源／scope／仪表经过投影若碰撞，全部相关组拒收，防止锁定编码器的字典覆盖。合法负增量、数值、时间、桶、temporality 和追踪关联保持，exporter 偏好、参数、结果及生命周期透传。

原 Uvicorn 自带不向 root 传播的 stderr handler，绕过 runtime 的 root formatter。正式 API 与 M3 CLI 现共用安装包内安全 JSON 配置；显式 bootstrap factory 在 ASGI 导入／factory 之前安装既有安全异常钩子。运行期也收紧已配置的 Uvicorn handler，保持访问日志关闭。真实临时进程验证配置先后／重配、lifespan 启停失败和 `Config.load` 致命 factory 异常：原异常与原因保持，致命进程仍非零退出，消息／参数／栈不输出。自定义日志级别名也不能作为任意文本出口。

运行关闭时，即使指标 shutdown 抛错，也必须执行 Trace shutdown；异常身份和双故障因果链保留。这是清理保证，不是全量导出回执。

## 验证与原件

最终可执行来源 SHA：`5c8bbb8beabd2d0810c337d67645012d0aecc111ee9c073f8169a7c26d098bbe`。本笔 **477 项唯一用例通过，0 失败、0 跳过**；覆盖 observability 全部软件测试、真实临时日志进程、API／M3 启动与恢复包、Model／预算／Activity 观测及架构回归。临时健康端点仅为测试自建回环服务；生产身份、数据库、对象存储、Temporal 和真实模型均不在本笔运行范围内。

全仓 mypy 1,397 个来源、Ruff、1,800 个文件格式、可重现 OpenAPI／TypeScript 契约、S0 的 20 份冻结来源、严格资料／归档／原型基线及密钥扫描通过。安装包的配置包含、已安装路径和真实安全 factory 加载单独验证。完整修改清单、检查命令、实际退出码、源码前后指纹和原件摘要见[证据清单](evidence/m3_s5_telemetry_exports_20261023.json)。Starlette 既有弃用提示保留。

开发失败保留：指标目录与 union dataclass 的初次类型推断错误已用精确类型修正；TraceFlags／空 scope 的测试构造和指标 exemplar 序列形状、Settings 必填字段已按实际 SDK 修正；日志扩展组合曾 81 通过／1 错误，因并行修改时来源指纹变化，最终同一冻结来源重新完整验证。根侧初次格式检查发现两处未格式化并已修正。

另一次资料核验发现根侧曾更新已冻结的阶段表，触发 S0／严格基线失败。已将该文件逐字节恢复到本轮原提交，冻结清单与标准均未改；当前进度改为独立阶段接续记录。恢复后两项检查通过，首次失败原件保留，不能被最后结果覆盖。

## 遗留与下一步

本笔证明这些实际软件出口的投影和接线，不证明完整进程日志／Trace 覆盖。原生 stdout／stderr、其他独立 handler、导入配置前输出、线程／unraisable／解释器出口、进程重启／子进程／截断／丢弃／采样／关闭及收集器持久化仍需完整窗口证据。SDK 丢弃数不代表策略过滤数量；被过滤的数据缺失不能成为零错误或完整采集证明，flush=True 和 OTLP SUCCESS 也不足以证明全部接收。

原 Temporal 标识仍沿既有形状校验，尚须与实际原生来源语义绑定；原始 History 的全部载荷、`content_summary`、Failure 及子链内容与独立业务原件对应仍未闭合。采集／归档本身、早先 M1 创建／上传、API 入队及下载／导出完整来源也待取证。不得把本笔接线或旧 pin／旧运行补签为完整 `privacy_and_scope` 或发布资格。

下一步优先接通原始 History 内容与独立来源绑定，再实现固定验收进程的 stdout／stderr 和实际 OTLP 完整窗口。真实模型／费用、三轮评测、业务浏览器和 S6—S7 仍待完成；S8 另行授权。
