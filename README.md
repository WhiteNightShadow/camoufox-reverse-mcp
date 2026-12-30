# camoufox-reverse-mcp

[![Release](https://img.shields.io/github/v/release/WhiteNightShadow/camoufox-reverse-mcp)](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/releases/latest)
[![CI](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[中文](README.md) | [English](README_en.md)

基于 [Camoufox](https://github.com/daijro/camoufox) 反指纹浏览器的 MCP Server，专为 JavaScript 逆向工程设计。AI 编码助手（Claude Code、Cursor、Cline 等）可以用它分析接口参数和 JS 文件、Hook 函数、拦截网络流量、调查 JSVMP，并离线验证签名代码。

[工具参考](docs/TOOLS.md) | [JSVMP 实战](docs/JSVMP_PLAYBOOK.md) | [通用采集](docs/GENERAL_COLLECTION.md) | [更新记录](CHANGELOG.md)

## 特性

- **反指纹浏览器**：Camoufox 在 C++ 层修改指纹，不依赖页面 JS patch；BrowserForge 按真实流量的统计分布生成指纹。
- **运行时分析**：网络捕获、脚本搜索、函数 Hook 和 JS 执行；Hook 和 JS 执行可以指定主世界和 Frame。
- **JSVMP 调查**：运行时探针和源码插桩。配合[定制版浏览器](https://github.com/WhiteNightShadow/camoufox-reverse)，还能在 Gecko 原生层追踪属性访问，不改写页面 JS。
- **结果可验证**：用样本离线验证签名函数，定位首个偏差字符；抓到的请求可以对比和导出。

## 使用须知

- 只用于自有或已获授权的目标。
- MCP 客户端能读取和修改浏览器里的数据，包括 Cookie 和本地存储。不要在这个浏览器里登录不想让客户端接触的账号。
- 反指纹不等于不被识别。Hook、环境差异和时序仍可能被页面观察到，具体站点能否使用要用实际样本验证。
- 开启引擎追踪（`enable_trace=True`）时会临时关闭 Firefox content sandbox，普通启动不受影响。

## 环境要求

- Python 3.10 及以上，支持 macOS、Linux、Windows
- 支持 stdio 的 MCP 客户端；工具 schema 兼容 Moonshot/Kimi 等严格校验的服务
- Camoufox 浏览器，下载量约 1.3GB，macOS 上解压后约 2.5GB

## 快速开始

### 方式一：AI 对话框直接安装（推荐）

在你的 AI 编码工具（Cursor / Claude Code / Codex 等）的对话框中输入：

```
帮我安装下这个mcp工具：camoufox-reverse-mcp
项目地址：https://github.com/WhiteNightShadow/camoufox-reverse-mcp
```

AI 会自动完成克隆、安装依赖、配置 MCP Server 的全部流程。

### 方式二：手动安装

适合已有 Python 环境或需要改代码的情况。

```bash
git clone https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git
cd camoufox-reverse-mcp
pip install -e .
python -m camoufox fetch
```

最后一条下载浏览器。跳过的话，第一次 `launch_browser` 会自动下载，要等下载结束才返回，实测约 4 分钟，客户端可能先超时。

写入客户端的 MCP 配置，例如 Cursor 的 `.cursor/mcp.json`、Claude Code 项目里的 `.mcp.json`：

```json
{
  "mcpServers": {
    "camoufox-reverse": {
      "command": "python",
      "args": ["-m", "camoufox_reverse_mcp"]
    }
  }
}
```

这里的 `python` 要用安装时的同一个解释器。

### 方式三：uvx（无需克隆，可指定版本）

先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 和 git，再在终端各运行一次：

```bash
uvx --from "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3" camoufox-reverse-mcp --version
uvx --from "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3" camoufox fetch
```

第一条下载依赖并确认版本，可以避免客户端首次启动时等待超时。第二条下载浏览器，保存在用户缓存目录，不随 uvx 环境清理。

写入客户端的 MCP 配置：

```json
{
  "mcpServers": {
    "camoufox-reverse": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3",
        "camoufox-reverse-mcp"
      ]
    }
  }
}
```

Claude Code 也可以用一条命令添加：

```bash
claude mcp add --scope user camoufox-reverse -- uvx --from "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3" camoufox-reverse-mcp
```

<details>
<summary>更新版本与常驻安装</summary>

**更新版本**：在 [Releases](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/releases) 查看最新标签，把配置里的 `@v1.14.3` 改成新标签，再重启客户端。标签是固定的，不改就不会变。去掉 `@v1.14.3` 会在每次启动时跟随 main 的最新提交，不建议在日常使用时这样配置。如果 `check_environment` 提示缺少浏览器，用新标签再运行一次 `camoufox fetch`。

**常驻安装**：配置里的 `command` 写 `camoufox-reverse-mcp`，不需要 `args`。浏览器仍用上面的 `uvx ... camoufox fetch` 下载，两种方式共用同一份浏览器。

```bash
uv tool install "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3"
uv tool install --force "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@<新标签>"
```

第二条用于更新。`uv tool upgrade` 不会移动已固定的标签，要用 `--force` 重新安装。

</details>

### 验证安装

重启客户端，然后输入：

```
用 camoufox-reverse 打开 https://example.com，抓取网络请求，告诉我页面标题和请求数量
```

正常情况下客户端会启动浏览器，并返回标题 `Example Domain`。出问题时让 AI 调用 `check_environment`，它会列出依赖和浏览器的状态。

## 工具

共 44 个工具，分 10 类。参数说明和使用场景见[工具参考](docs/TOOLS.md)。

| 类别 | 数量 | 用途 |
|---|---:|---|
| [浏览器控制](docs/TOOLS.md#浏览器控制) | 10 | 启动、导航、截图、快照、点击、输入 |
| [JS 执行与调试](docs/TOOLS.md#js-执行与调试) | 2 | 在隔离上下文或页面主世界执行 JS，录制可回放的会话 |
| [脚本分析](docs/TOOLS.md#脚本分析) | 2 | 列出、读取、保存脚本，搜索代码 |
| [Hook 与追踪](docs/TOOLS.md#hook-与追踪) | 5 | 函数 Hook 和 Trace、预置 Hook、控制台日志 |
| [网络分析](docs/TOOLS.md#网络分析) | 10 | 抓包、拦截、发起调用栈、请求对比、重放、导出 |
| [JSVMP 逆向分析](docs/TOOLS.md#jsvmp-逆向分析) | 4 | 运行时探针、源码插桩、状态级深挖、环境指纹采集与导出 |
| [Firefox RDP 断点调试](docs/TOOLS.md#firefox-rdp-断点调试) | 1 | 真断点、单步、调用栈、作用域、暂停中求值、请求断点（走 Firefox 原生 RDP，不需要 CDP） |
| [Cookie 与存储](docs/TOOLS.md#cookie-与存储) | 4 | Cookie、Storage、浏览器状态导入导出 |
| [验证与环境](docs/TOOLS.md#验证与环境) | 3 | 离线验签、环境自检、残留清理 |
| [引擎层属性追踪](docs/TOOLS.md#引擎层属性追踪) | 3 | Gecko 原生属性追踪，需要定制版浏览器 |

## 启动参数

写在启动命令后面，uvx 方式写在 `camoufox-reverse-mcp` 后面：

```json
"args": ["-m", "camoufox_reverse_mcp", "--headless", "--proxy", "http://127.0.0.1:7890"]
```

| 参数 | 说明 |
|---|---|
| `--headless` | 无头模式 |
| `--proxy <url>` | 代理地址，例如 `http://127.0.0.1:7890` |
| `--geoip` | 根据代理推断地理信息 |
| `--humanize` | 模拟人类的鼠标移动 |
| `--os <系统>` | 模拟的系统指纹：`auto`、`windows`、`macos`、`linux`，默认 `auto` |
| `--locale <语言>` | 浏览器语言，例如 `zh-CN`，默认 `auto` |
| `--block-images` | 不加载图片 |
| `--block-webrtc` | 禁用 WebRTC |
| `--output-dir <目录>` | 额外允许的文件读写根目录（可重复指定；默认仅允许当前工作目录，也可设 `CAMOUFOX_MCP_OUTPUT_DIR`） |
| `--allow-any-path` | 关闭文件读写目录边界限制（仍拒绝符号链接，默认不建议开启） |
| `--version` | 输出版本后退出 |

> **注意**：调用 `launch_browser` 时传了的参数优先，没传的沿用这里的启动参数。

## 文档

| 文档 | 内容 |
|---|---|
| [工具参考](docs/TOOLS.md) | 全部工具、使用场景、技术架构 |
| [JSVMP 实战](docs/JSVMP_PLAYBOOK.md) | 反爬类型识别与工作流 |
| [通用采集](docs/GENERAL_COLLECTION.md) | 采集行为、限制与示例 |
| [真实源码与验证](docs/REAL_SOURCE_VALIDATION.md) | 真实上游源码的实操记录 |
| [公开研究与实操记录](docs/RESEARCH_AND_VALIDATION.md) | 公开方案取舍与 Agent 验证方法 |

## 更新记录

- **v1.14.3**（2026-12-30）：深度安全加固（跟进 #36 与 #37，CWE-22 / CWE-59 / CWE-73）——补齐全深度词法祖先反符号链接/Junction 遍历（阻断二阶反弹软链与指向根目录软链）、拦截工作区内 `.git`（大小写不敏感及 Windows 尾点变体）元目录写入、移除越界报错中的 `realpath` 目标与宿主机文件存在性探测泄露；`import_state` 改为在拉起浏览器前经 `O_NOFOLLOW` 内存预读校验，`query_trace_file` 严格锁定 `CACHE_DIR` 私有缓存目录并接入 `O_NOFOLLOW` 读取，`debugger_rdp_tools` 移除 `expandvars` 展开，`trace_session` 兼容严格 Schema 客户端 `path=""` 默认落盘，通用原子覆盖写线程安全遵循 `umask` 与既有严格权限。[详情](docs/releases/v1.14.3.md)
- **v1.14.2**（2026-12-30）：安全加固（修复 #36，CWE-22 / CWE-59）——全量文件读写工具统一接入 `utils/evidence.py` 目录边界与符号链接防护，默认将本地读写严格限制在服务工作目录（可通过 `--output-dir <目录>` 扩充，`query_trace_file` 限定在私有 `CACHE_DIR` 缓存），在创建任何父目录之前拦截 `../` 目录穿越、外部绝对路径、符号链接文件及符号链接父目录，默认禁止静默覆盖已有文件（`overwrite=False`），并将 `export_state`、含敏感数据的 `export_network_capture` 与 `trace_session` 落盘权限收紧为 `0600`。[详情](docs/releases/v1.14.2.md)
- **v1.14.1**（2026-12-17）：修复 `launch_browser` 在「浏览器仍连通但所有标签页均已崩溃/关闭」时的死循环与调用顺序依赖——现在统一优先在活跃上下文原地补建标签页并迁移监听与路由（返回 `already_running` + `healed_page=True`，完整保留 Cookie、抓包缓冲与 `session_epoch`），新增页面 `"crash"` 事件即时标记与僵尸标签页清理，并保证 `_session_is_usable()` 纯只读幂等；仅当传输断开或无法建页时才回退完整重建（`recovered_stale_session=True`）。[详情](docs/releases/v1.14.1.md)
- **v1.14.0**（2026-12-07）：新增第 44 个工具 `replay_request`（重放已捕获请求并支持编辑 query / 头 / Cookie / body 及可选 `impersonate` 命名 TLS/HTTP2 指纹通道，默认禁用自动 30x 跟随并限制响应体内存）；`cookies` 新增零值泄漏的 `action="summary"`；`list_network_requests` 新增 `query_params`、`query_param_multi` 与 `full_url`；`launch_browser` / `navigate` 实时报告抓包缓冲与 `session_epoch`；`evaluate_js` 新增 `realm` 诊断与 `measure_realm` 静默开关；`trace_property_access` 新增 `script_url_pattern` 预留过滤。[详情](docs/releases/v1.14.0.md)
- **v1.13.1**（2026-11-25）：`list_network_requests`（及 `wait_for` 请求摘要）的 `url` 预览不再静默截断——超长 URL 补 `…` 并新增 `url_truncated` / `url_length`，避免把被截掉的查询参数误判成「请求里没有这个参数」；docstring 要求读参数、签名、token 前先用 `get_network_request` 取完整 URL。[详情](docs/releases/v1.13.1.md)
- **v1.13.0**（2026-11-24）：新增 `extract_script`（从 `fetch`+`eval` 响应 JSON 中按路径提取脚本并落盘，工具扩充为 43 个）；`evaluate_js` 新增 `output_file`（UTF-8 / Base64 安全落盘）；`cookies(action="header")` 支持按 URL/域名拼装 RFC 6265 `Cookie` 头并以 `0600` 权限落盘；`wait_for` 新增 `mode="request"` 等待已捕获请求收尾；修复死浏览器句柄误报 `already_running` 与 `rdp_debugger` 首标签页竞态。[详情](docs/releases/v1.13.0.md)
- **v1.12.0**（2026-11-20）：`instrumentation` 新增 `inject` 源码级正则插桩（跨构建打点，支持现代语法校验、模板/字面量跳过与 `case` 标签偏移）；`intercept_request` 支持 `mock_response.body_file` 按请求重读大体积脚本；`rdp_debugger` 支持 `url_pattern` + `find` 正则断点跨刷新自动重算重下。[详情](docs/releases/v1.12.0.md)
- **v1.11.1**（2026-11-15）：修复 Windows CI 下两条 POSIX Unix socket 路径测试未跳过的问题，并对齐自动发布流水线校验。[详情](docs/releases/v1.11.1.md)
- **v1.11.0**（2026-11-15）：新增 `rdp_debugger`，走 Firefox 原生 RDP 补齐真断点、单步、调用栈、作用域、暂停帧求值与请求前断点；与 `launch_browser` 共用指纹/代理/激活版本配置，支持 macOS/Linux 0700 Unix socket，工具扩充为 42 个。[详情](docs/releases/v1.11.0.md)

全部版本见 [CHANGELOG.md](CHANGELOG.md)。

## 社区贡献者

- [@tuntun1337](https://github.com/tuntun1337) — 严格 JSON Schema 兼容性
- [@Code-xy](https://github.com/Code-xy) — Windows 引擎追踪问题定位与验证
- [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) — JSVMP 执行点关联需求与分析材料，`instrumentation` 的 `tap_stage_calls` 阶段插桩与 `inject` 源码级正则插桩，`stage_break` 与 `trace_session`，`intercept_request` 的 `body_file` 磁盘替换，`extract_script` 载荷脚本提取与通用证据落盘（`evaluate_js` / `cookies` / `wait_for`），`replay_request` 双传输通道重放、Cookie 摘要、结构化查询参数、`session_epoch` 与 `evaluate_js` Realm 诊断，`list_network_requests` 超长 URL 预览截断标记，死会话自愈与 `rdp_debugger` Firefox RDP 断点调试，以及 v1.10.0 处理的 #19–#25 问题报告
- [@dsaw1111](https://github.com/dsaw1111) — Camoufox 152 版本差距与 PropertyTracer 升级需求
- [@chung1912](https://github.com/chung1912) — `uvx` 安装建议与 `uv tool install` 配置
- [@tunguyen1993](https://github.com/tunguyen1993) — `hook_jsvmp_interpreter` 的 `script_url` 转义问题与修复建议
- [@yeanhoo](https://github.com/yeanhoo)（`petuniayan`）— `save_path` 路径穿越与自动建目录风险报告（#36）
- [@TianYu-0829](https://github.com/TianYu-0829) — `compare_env` 文件写入边界安全报告（#37）

## 反馈 / 交流

使用过程中遇到 bug、想要新的 Hook 预设、或者想交流 JS 逆向思路，欢迎加微信：

- **微信号**：`han8888v8888`

> 加好友时烦请备注「camoufox-reverse」，方便快速通过。

## 许可证

[MIT](LICENSE)
