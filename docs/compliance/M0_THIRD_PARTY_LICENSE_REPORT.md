# GridCrew M0 第三方许可证报告

> 生成日期：2026-09-20  
> 适用范围：M0 锁文件在 macOS arm64 开发基线上的完整安装集合

## 结论

- Node 第三方包：380 个；
- Python 第三方包：60 个；
- 未发现 GPL、AGPL、未知许可证或无声明的外部依赖；
- SeaweedFS 使用 Apache-2.0，满足 M0 默认可分发依赖约束；
- GridCrew 自有 workspace 包已从第三方统计中排除。

## 准入许可证

当前门禁允许以下 SPDX 表达式或等价声明：MIT、MIT-0、Apache-2.0、BSD-2-Clause、BSD-3-Clause、ISC、MPL-2.0、PSF-2.0、Python-2.0、BlueOak-1.0.0、CC0-1.0，以及任务依赖中实际出现的上述许可证组合表达式。

## 可重复验证

```bash
uv run python scripts/license_gate.py
```

命令会重新检查当前安装集合并生成 `artifacts/licenses/license-report.json`。该机器报告属于构建产物，不入 Git；CI 的 `security-and-license` 门禁会重新生成并保存为流水线 Artifact。
