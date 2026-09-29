# GridCrew 工程与运维脚本

```bash
python scripts/verify_project_baseline.py --strict --check-git --check-docx --check-prototype --check-archive
python scripts/package_project_baseline.py
python scripts/verify_portable_archive.py
```

验证脚本只读。打包脚本在 `artifacts/` 生成不含 `.git`、密钥、缓存、日志、Docker 数据和 Office 临时文件的 ZIP；可移植性验证会在临时目录解压并更新其验证报告。

M1 受控运维命令：

```bash
uv run gridcrew-event-replay --help
uv run python scripts/reconcile_artifact_upload.py --help
uv run python scripts/m1_backup_restore.py --help
python scripts/generate_m1_verification_env.py --help
python scripts/gridcrew.py verify-m1
```

备份恢复命令只从环境读取凭据，要求显式停写确认，并拒绝非空或与源相同的恢复目标。`verify-m1` 只接受专属 `gridcrew-m1-*` 项目，禁止跳过必需测试，自动清理隔离恢复目标但保留源卷。完整步骤见 `docs/runbooks/BACKUP_RESTORE.md` 与 `docs/development/TESTING.md`。

S6 专项接续：`verify_m2_s6_owned_waiting_resume.py` 只面向实施计划明确列出的五个失败测试 Task/原 first Run，限定唯一保留隔离库；通过真实 OIDC 补参/审批恢复原任务并核验实际成果/History，不直接改状态、删除事实或重建同名任务。不是生产恢复命令或最终 `verify-m2`。

`verify_m2_s6_owned_trace_resume.py` 另只处理两个静态限定的追踪门禁原等待 Task/Run/namespace/专属测试库；同样保留原历史、走真实 OIDC 和正常审批并验证原成果。没有发现式批量变更或通用恢复授权。失败、修复及边界见 M2 实施计划和追踪手册。

`verify_m2_s6_owned_schedule_close.py` 仅处理实施计划固定列出的两个原测试包装 Run：正常 Worker 让 `ScheduledEmployeeWorkflow` 观察已经失败的原 Task 后结束，canonical reconciler 只镜像真实关闭事实。原 Task 保持 Failed、原 Run 和零 Evidence 不变、计划保持 paused；不 reset/start/cancel/approve Task，也不是生产恢复工具。

`m2_backup_restore.py` 添加自有 S6/S7 本地项目的四库（含 Temporal 主/Visibility）/S3 协调切点与空目标恢复，保留原 ACL，不改变 M1 命令。`verify_m2_persistence_restore.py` 仅验证真实持久层及原生技术探针恢复，不替代四状态正式 Task 灾备或最终 `verify-m2`；私有介质和全部新资源保留。边界、停写和防双跑见 [M2 协调恢复手册](../docs/runbooks/M2_COORDINATED_RESTORE.md)。

`verify_m2_business_restore.py` 是自有四状态正式业务恢复夹具，已在第九原前置环境真实通过，不是最终 `verify-m2`。实际人类OIDC/ASGI路由、三类host SDK Worker和正式命令，核验原Task/Run/成果/Evidence/Audit、权限拒绝、补偿、暂停Schedule及9个严格Replay；不占用用户API端口，不声称浏览器或三个Worker容器证据。`--prepared-workspace` 只允许七个精确健康/零重启前置源服务、成功初始化、源业务schema全空且无业务journal/cut、目标容器0的私有目录，拒绝重跑已有业务源初始化。专属灾备override限制新身份容器内存，发生重启拒绝。

仅得到明确网络授权的恢复目标可在其私有配置加入 `GRIDCREW_M2_DR_EXPLICIT_SUBNET`；入口检查小RFC1918子网、专属目标/网络所有权、Docker网段及macOS主机路由，并单独加载 `disaster-recovery-network.yaml`。源/普通环境和全局Docker配置不受影响；其它系统使用此opt-in会拒绝，须先实现与验证对应路由盘点。原失败介质仍保留；仅经核实的不需要测试容器可按用户批准范围清理，不对用户环境做全局prune。真实失败、时长、引用和剩余S6/S7门禁见实施计划/业务恢复接续引用。
