# GridCrew M1 技术栈增量基线

状态：M1 第 0 轮冻结；第 2 轮真实运行验证通过
日期：2026-09-20  
继承：[M0 技术栈基线](TECH_STACK_BASELINE.md)

M1 不升级 M0 已有主版本。本文件只记录 M1 新增身份与上传依赖；`uv.lock` 是全部传递依赖、来源和 SHA-256 的机器权威。

## 1. Python 依赖

| 依赖 | 精确版本 | 用途 | 许可证 | Wheel SHA-256 |
|---|---:|---|---|---|
| Authlib | `1.8.0` | OIDC/OAuth 客户端协议与安全处理 | BSD-3-Clause | `88aebbd9af6757e14e912d5dc007ae1dc1f3e27e3b2152ce7c552ee2c3b3c121` |
| joserfc | `1.7.5` | JWT/JWK/JWS 验证；不使用已弃用的 `authlib.jose` | BSD-3-Clause | `add2c2c84e8373b084d526a8b53daba5d7a513a118cd2dcd9fc9f979d0922159` |
| httpx2 | `2.13.0` | Authlib 1.8 异步 OAuth/OIDC HTTP 传输 | BSD-3-Clause | `fc12720cedf72faa26cca6b4ca394e05c894e7d7933fc45cafe767960804e49a` |
| python-multipart | `0.0.32` | FastAPI 流式 multipart 解析 | Apache-2.0 | `ff6d3f776f16878c894e52e107296ffc890e913c611b1a4ec6c44e2821fe2e23` |

Authlib 1.8 明确改用 httpx2，并修复不安全 cleartext URI 识别；本项目因此显式锁定 httpx2，而不替换 M0 测试继续使用的 httpx 0.28。JWT 验证直接使用 Authlib 推荐迁移目标 joserfc，算法 allowlist 与 claim registry 由应用显式配置。来源：[Authlib 1.8 changelog](https://docs.authlib.org/en/stable/upgrades/changelog.html)、[Authlib PyPI](https://pypi.org/project/Authlib/)、[joserfc PyPI](https://pypi.org/project/joserfc/)、[httpx2 PyPI](https://pypi.org/project/httpx2/)、[python-multipart PyPI](https://pypi.org/project/python-multipart/)。

锁文件解析的关键传递依赖为 cryptography `50.0.1`（Apache-2.0 OR BSD-3-Clause）、cffi `2.1.1` 和 httpcore2 `2.13.0`。不得自行实现密码学或使用未锁定的 Token 库。

## 2. 开发身份提供者

| 组件 | Tag | OCI 索引 digest | linux/amd64 | linux/arm64 | 许可证 |
|---|---|---|---|---|---|
| Keycloak | `quay.io/keycloak/keycloak:26.7.4` | `sha256:82a77884f3af238beab1e7afd63b5f530e1b5c0590bd7aa60b40a40463e29b2c` | `sha256:3d911baa186f352563854039b95f21a7e2c01c76b527fdc64f24a0885b927bdf` | `sha256:1f91ac24e8d68b8189d5d53a8381464c1db0fcff479348d5de973a86b63d621c` | Apache-2.0 |

26.7.4 是 2026-09-16 发布的安全修复版本，官方 Docker 快速开始也使用该 tag。镜像摘要于 2026-09-20 直接读取 Quay OCI index，并复核 amd64/arm64。来源：[Keycloak 26.7.4 release](https://www.keycloak.org/2026/09/keycloak-2674-released)、[Keycloak Docker guide](https://www.keycloak.org/getting-started/getting-started-docker)。

Keycloak 只在开发和 CI 使用 `start-dev`；生产配置必须使用标准 OIDC 接口、HTTPS 和客户批准的 IdP。M1 不把 Keycloak 作为 GridCrew Tenant、AccessRole 或用户档案权威。

## 3. 运行与供应链规则

- Compose 使用 `tag@index-digest`，不得使用 `latest`；本地镜像代理仅在 index digest 等价时允许。
- realm 初始化模板不能含密码、client secret、Token 或私钥；敏感值从环境或受控密钥引用传入。
- `uv sync --frozen` 必须在 macOS arm64、Linux amd64 CI 和 Python 3.13.14 可解析；许可证门禁必须覆盖新增传递依赖。
- OIDC discovery/JWKS 端点是部署 allowlist；应用不跟随 Token 或请求中提供的任意 URL。
- 版本升级需要更新本文、锁文件、许可证报告、安全反例和真实 OIDC 验证，不以 tag 漂移自动更新。
