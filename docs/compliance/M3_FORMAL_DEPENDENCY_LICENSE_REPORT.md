# GridCrew M3 正式依赖许可证核对

日期：2026-10-09。范围：本次用户批准采用的正式 `uv.lock` 及 macOS ARM64 独立新克隆安装；不是客户分发验收。

正式锁包含 91 个第三方包版本；平台条件使本机安装 89 个，Windows 的 `colorama` 和 Emscripten 的 `httpx2-jsfetch` 不在本机安装。新增 20 个包版本与既有隔离候选一致，原 71 个中 70 个不变，仅 `websockets` 17.1 调整为 16.1.1。前端锁不变。

原获批门禁在独立新克隆中通过，覆盖 380 个 Node 和 89 个已安装 Python 包。以下是 20 个新增版本的实际安装元数据，不按更宽泛的 License Classifier 覆盖组合表达式。

| 包                   | 版本   | 实际许可声明                      |
| -------------------- | ------ | --------------------------------- |
| charset-normalizer   | 3.5.2  | `MIT`                             |
| distro               | 1.9.0  | `Apache-2.0`                      |
| jsonpatch            | 1.33   | `BSD-3-Clause`                    |
| jsonpointer          | 3.1.1  | `BSD-3-Clause`                    |
| langchain-core       | 1.6.6  | `MIT`                             |
| langchain-protocol   | 0.0.19 | `MIT`                             |
| langgraph            | 1.2.12 | `MIT`                             |
| langgraph-checkpoint | 4.2.0  | `MIT`                             |
| langgraph-prebuilt   | 1.1.0  | `MIT`                             |
| langgraph-sdk        | 0.4.5  | `MIT`                             |
| langsmith            | 0.14.4 | `MIT`                             |
| orjson               | 3.12.0 | `MPL-2.0 AND (Apache-2.0 OR MIT)` |
| ormsgpack            | 1.12.2 | `Apache-2.0 OR MIT`               |
| requests             | 2.34.2 | `Apache-2.0`                      |
| requests-toolbelt    | 1.0.0  | `Apache-2.0`                      |
| sniffio              | 1.3.1  | `MIT OR Apache-2.0`               |
| tenacity             | 9.1.4  | `Apache-2.0`                      |
| uuid_utils           | 0.17.1 | `BSD-3-Clause`                    |
| xxhash               | 4.0.1  | `BSD-2-Clause`                    |
| zstandard            | 0.25.0 | `BSD-3-Clause`                    |

`ormsgpack` 的 `Apache-2.0 OR MIT` 与 `orjson` 的 `MPL-2.0 AND (Apache-2.0 OR MIT)` 均沿用[已批准的准入条件](M3_S0_D02_LICENSE_ADMISSION.md)。保留完整表达式和 MPL 源码/分发要求，不改旧失败记录，也不为其他包或组合放宽门禁。`python-dotenv==1.2.3` 为现有锁中已审查版本，本次因配置解析直接使用而在 config 包显式声明，没有增加新版本。

门禁仅判断声明准入；向客户分发镜像、wheel 或离线安装包前仍须核对完整许可/版权材料、MPL 覆盖源码及获取说明。本次未制作客户交付包。真实命令/报告 SHA 和正式锁核对见[采用记录](../tasks/GridCrew_M3_S0_正式依赖采用与模型配置记录.md)及[机器回执](../tasks/evidence/m3_formal_adoption_20261009_references.json)。M0 原许可证报告保留其历史范围。
