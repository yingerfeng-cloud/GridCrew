# Windows 与 WSL2 开发

推荐使用 Docker Desktop 的 WSL2 后端，并将仓库克隆到 WSL2 Linux 文件系统（例如 `~/src/GridCrew`），避免跨 `/mnt/c` 的文件监听和权限开销。

## 建议配置

1. 安装并启用 Docker Desktop WSL2 integration；
2. 在同一个 WSL2 发行版中安装 Git、Node.js 24.18.0、Corepack/pnpm 11.17.0、Python 3.13.14 和 uv 0.12.16；
3. 使用 LF 行尾，保留 Shell 脚本可执行位；
4. 从 WSL2 终端运行所有 `python scripts/gridcrew.py ...` 命令；
5. 浏览器仍可从 Windows 打开 `127.0.0.1:5173` 等回环端口。

不要把 Docker 数据目录、`.venv` 或 `node_modules` 在 Windows 与 WSL2 之间共享。若端口不可达，先检查 Docker Desktop 的 WSL integration、Windows 防火墙和是否已有同端口进程；不要将 Compose 端口改绑到 `0.0.0.0` 规避问题。
