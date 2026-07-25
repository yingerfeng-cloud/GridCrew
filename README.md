# GridCrew

GridCrew 电力行业数字员工平台是面向电力行业的数字员工协作、装配、运行与治理平台。

当前阶段：M-1C 编码前收口整改与 M0 基线冻结已完成。用户提供的 M0 正式任务书已原样归档，M0 终局架构冻结与工程骨架仍待独立执行。当前仓库没有正式应用代码，不能宣称产品已经可运行。

## 权威文档入口

- [项目文档索引](docs/index.md)
- [产品资料索引](docs/product/index.md)
- [架构索引](docs/architecture/index.md)
- [任务索引](docs/tasks/index.md)
- [基线索引](docs/baseline/index.md)

## 目录结构

```text
docs/product/       PRD、开发计划、命名基线和高保真原型源资料
docs/architecture/  架构基线、领域模型、事件、安全、术语和 ADR
docs/tasks/         任务历史、当前正式 M0 任务书和已废止摘要归档
docs/baseline/      源资料清单和需求追踪矩阵
scripts/            验证与可移植打包脚本
```

## 如何验证项目基线

```bash
python scripts/verify_project_baseline.py --strict --check-git --check-docx --check-prototype --check-archive
```

## 下一步

M-1C 独立验收通过后，可单独下发并执行用户提供的 GridCrew M0 正式任务书。
