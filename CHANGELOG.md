# 更新记录

[中文](CHANGELOG.md) | [English](CHANGELOG_en.md)

v1.1.1 起每个版本的完整说明在 [docs/releases](docs/releases)，发布包在 [Releases](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/releases)。

## v1.14.3（2026-12-30）— 纵深路径安全加固：全深度反符号链接、`.git` 写保护、零越界信息探测与 `O_NOFOLLOW` 预读

- 全深度词法祖先反符号链接/Junction 与 `.git` 元目录防护（跟进 #36 与 #37，CWE-22 / CWE-59 / CWE-73）：`utils/evidence.py` 改为按词法边界逐级回溯校验全部已存在祖先组件（阻断指向白名单根目录或上级目录再反弹回工作区的二阶符号链接及 Windows NTFS Junction，同时在 macOS 下正常兼容 `--output-dir /tmp`），禁止任何工具读写 `.git` 元数据目录（含大小写不敏感 `.GIT` 与 Windows 尾点/空格变体），并拦截尾随路径分隔符、`.`/`..` 伪文件名与 Windows NTFS 备用数据流（ADS）
- 消除越界探测侧信道与 `expandvars` 残留：越界路径在完成根目录包含判定前不再回显解析后的 `realpath` 目标或暴露宿主机文件存在性/权限差异；`debugger_rdp_tools._expand` 同步移除 `os.path.expandvars` 展开；CLI 启动时即时校验 `--output-dir` 与 `CAMOUFOX_MCP_OUTPUT_DIR` 合法性
- `import_state`、`query_trace_file`、`trace_session` 与原子覆盖写加固：
  - `import_state(state_path)` 改为在调用 `_ensure_browser()` 前经 `read_bytes_evidence`（`O_RDONLY | O_NOFOLLOW` + `fstat` 常规文件校验）将状态 JSON 读入内存并校验顶层 `dict` 后直接传入 `new_context(storage_state=state_dict)`，消除缺失文件误拉起浏览器与路径传递 TOCTOU
  - `query_trace_file` 限定在私有 `CACHE_DIR` 追踪缓存目录内，先做零磁盘探测的词法边界校验，再逐层拒绝符号链接并通过 `property_trace.load_events` 的 `O_NOFOLLOW` + `fstat` 安全读取
  - `trace_session(action="stop")` 兼容严格 Schema 客户端传入 `path=""` 回退默认私有缓存路径，预创建失败时保留活动录制状态；`write_bytes_evidence(..., overwrite=True)` 改用 `os.open(O_CREAT | O_EXCL | O_NOFOLLOW)` 创建同目录临时文件，线程安全地遵循进程 `umask` 并保留已有文件的严格权限；`extract_script` 与 `instrumentation(action="rewrite_source")` 补齐预校验无空目录残留与双文件大小前置校验
- 感谢 [@TianYu-0829](https://github.com/TianYu-0829) 报告 `compare_env` 文件写入边界问题（#37）

详情见 [v1.14.3](docs/releases/v1.14.3.md)。

## v1.14.2（2026-12-30）— 全量文件 I/O 目录边界约束与 CWE-22 / CWE-59 安全加固

- 统一修复 `save_path` / `output_path` / `output_file` / `state_path` / `body_file` 路径穿越与越界建目录问题（#36，CWE-22 / CWE-59）：`utils/evidence.py` 新增 `configure_allowed_roots`、`get_allowed_roots`、`_canonicalize_and_confine` 与 `resolve_input_path`，默认将所有工具级本地文件读写严格限制在服务启动工作目录内（支持启动参数 `--output-dir <目录>` 重复扩充白名单目录或环境变量 `CAMOUFOX_MCP_OUTPUT_DIR`，显式 `--allow-any-path` 才放开根目录边界），同时移除对工具入参的 `os.path.expandvars` 展开
- 先校验再建目录与全链路反符号链接：在调用任何 `mkdir(parents=True)` 或触发浏览器执行前，先行校验目标真实规范路径处于白名单根目录之内，并拒绝符号链接目标、悬空符号链接及白名单目录内的符号链接父目录穿越；拒绝路径绝不在磁盘创建任何目录残留
- 全量落盘与读取工具对齐安全原子 I/O：
  - `export_state(save_path, overwrite=False)` 改为内存提取 `ctx.storage_state()` 后经 `write_text_evidence(..., mode=0o600)` 原子写入并默认拒绝覆盖已有文件；`import_state(state_path)` 前置校验白名单边界与非符号链接
  - `scripts(action="save", overwrite=False)`（同步修复 `url` 参数化求值并支持 `inline:<idx>` 脚本保存）、`compare_env(output_path=..., overwrite=False)`、`instrumentation(action="rewrite_source", source_path=..., output_path=..., overwrite=False)`、`rdp_debugger(action="source", save_path=..., overwrite=False)`、`export_network_capture`（`include_sensitive=True` 时 `0600`）与 `save_response_body` 全部统一走 `utils/evidence.py` 原子写入
  - `trace_session(action="stop", path=..., overwrite=False)` 在缺省 `path` 时改存至 `0700` 私有缓存子目录并以 `0600` 落盘，指定 `path` 时在停止录制前完成边界校验并通过同目录临时文件原子替换；`intercept_request` 的 `mock_response.body_file` 与 `query_trace_file` 同步增加白名单边界与 `O_NOFOLLOW` / 非符号链接校验
- 感谢 [@yeanhoo](https://github.com/yeanhoo)（`petuniayan`）报告 `export_state` 的 `save_path` 路径穿越与自动建目录风险（#36）

详情见 [v1.14.2](docs/releases/v1.14.2.md)。

## v1.14.1（2026-12-17）— `launch_browser` 标签页缺失原地自愈（不与调用顺序耦合）

- 修复 `launch_browser` 与页面级工具之间的死循环，并消除调用顺序差异：当浏览器进程仍连通、但最后一个标签页已崩溃或关闭时（无论此前是否先调过一次失败页面工具触发 `self.pages` 弹出，还是崩溃后直接调用 `launch_browser`），`launch()` 均优先在当前活跃上下文中原地补建标签页（`_heal_missing_page()`），重新挂载控制台/网络/崩溃监听与 `intercept_request` 路由，并以 `already_running` + `healed_page=True` 返回（完整保留 Cookie、存储、抓包缓冲、持久脚本、插桩路由与 `session_epoch`），仅在浏览器传输断开或所有上下文均无法建页时才回退完整重建（`recovered_stale_session=True`）
- `_attach_listeners()` 改为按页面幂等挂载并新增 `"crash"` 事件监听：一旦标签页触发崩溃事件（即使 `is_closed()` 尚未翻转为 `True`），立即标记为不可用并后台尽力关闭僵尸标签页；`_session_is_usable()` 改为纯只读幂等检查，不再在 `check_environment()` 等只读探测中隐式修改 `self.pages`
- `launch_browser` 在 `already_running` 状态下收到显式传入的启动期覆盖参数时输出明确 `warnings` 提示
- 扩充 `tests/test_session_liveness.py` 回归测试覆盖：零页面自愈、崩溃后直接 `launch_browser` 原地自愈、`crash` 事件未关闭竞态自愈、多上下文优先活跃上下文自愈、`intercept_request` 路由迁移、`_session_is_usable()` 幂等性及工具层 `launch_browser()` 返回契约

详情见 [v1.14.1](docs/releases/v1.14.1.md)。

## v1.14.0（2026-12-07）— 请求双通道重放、Cookie 形状摘要、结构化查询参数、会话纪元与 Realm 诊断

- 新增 `replay_request`（第 44 个 MCP 工具）：重放已捕获（或显式 `url`）的请求，支持原位增删 query 参数（保留未改字段顺序、重复项与原始编码）、不区分大小写覆盖请求头（自动剔除 HTTP/2 `:authority` 等伪头与逐跳头）、替换或显式置空 Cookie（`cookie=""` 隔离浏览器上下文 Cookie jar，绝不回显 Cookie 明文）及回放/覆盖请求体；支持 `impersonate=<profile>`（可选依赖 `curl_cffi`）走命名 TLS/HTTP2 指纹通道并在 `transport` 区分 `"browser"` 与 `"curl_cffi:<profile>"`（依赖缺失或未知档位在发包前直接返回 `not_sent`，不静默回退）；默认 `allow_redirects=False` 直接观测 `30x` 门禁（显式开启重定向时自动校验 `http(s)` 目标并在跨域跳剥离 `Cookie`/`Authorization`），响应体保留上限 `2 MiB` 防内存耗尽
- `cookies` 新增 `action="summary"`：仅返回 Cookie 形状元数据（`name`、值字符长度 `length`、`domain`、`path`、`httpOnly`、`secure`、向下取整的 `expires_in`），绝不返回或哈希凭据值；`domain` / `name` / `url` 过滤语义与 `get` 一致
- `list_network_requests` 新增有界结构化查询摘要 `query_params`、`query_param_multi` 与可选 `full_url: bool = False`：仅对 `http(s)`/`ws(s)` 请求解析查询串（跳过 `data:`/`blob:` 并限制超长无值键与单条键总数上限），无需拉取整条签名 URL 即可确认参数存在性与重复键计数
- 会话纪元、实时捕获状态、Realm 诊断与脚本过滤：
  - 新增 `BrowserManager.session_epoch`（每次成功启动/附加/自愈 +1），由 `launch_browser`、`navigate`、`list_network_requests`、`get_network_request` 与 `replay_request` 统一返回，防止跨重启混淆捕获 ID；`launch_browser` 与 `navigate` 同步返回实时 `capture_active`、`capture_pattern`、`buffer_size`
  - `evaluate_js` 新增 `realm`（`{world, global_count, has_page_globals}`）随单次求值返回（注：Firefox 主世界 DOM `Window` 在空白页亦自带约 900+ WebIDL 构造器，阈值 `300` 用于区分主世界 DOM Window 与约 76 项的隔离沙箱）；新增 `measure_realm: bool = True`，在监控 `Object.getOwnPropertyNames` 的强反爬页面可传 `False` 跳过枚举
  - `trace_property_access` 新增预编译 `script_url_pattern` 过滤与 `script_filter` / `coverage.script_attribution` 报告（当前引擎构建未携带脚本来源字段时保持未过滤返回并附说明）
- 感谢 [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) 贡献本组可观测性与双通道重放能力（#33 #34）

详情见 [v1.14.0](docs/releases/v1.14.0.md)。

## v1.13.1（2026-11-25）— `list_network_requests` 的 URL 预览不再静默截断

- `list_network_requests`（及 `wait_for(mode="request"|"auto")` 的请求摘要）此前固定将 `url` 按 `[:200]` 截断且不带任何标记：超长 URL 的查询参数会整段消失，返回值看起来仍是完整 URL，极易误判成「请求未携带该参数」。现在截断处补 `…`，并新增 `url_truncated`（bool）与 `url_length`（真实字符长度）两个字段，语义与 `body_truncated` 一致，同时统一清洗孤立 UTF-16 代理项并兼容缺省 `url`
- `list_network_requests` 的 `url_filter` / `url_contains_domain` 仍对完整 URL 匹配；docstring 明确要求不要从截断预览中读取查询参数、签名或 token，先用 `get_network_request(request_id=...)` 取完整 URL
- 预览上限抽为模块常量 `URL_PREVIEW_CHARS`（默认值仍为 200），输出体积与旧版一致，只增加可观测性
- 感谢 [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) 定位并修复该问题（#31）

详情见 [v1.13.1](docs/releases/v1.13.1.md)。

## v1.13.0（2026-11-24）— 载荷脚本提取、通用证据落盘与死会话自愈

- 新增 `extract_script`（第 43 个 MCP 工具）：针对经 `fetch` + `eval` 下发而无独立 `<script src>` 资源的动态 SDK，支持从已捕获响应或原始文本按点分/下标 JSON 路径（如 `data.data`、`items[0].script`，传空串表示整份响应即脚本）提取源码并经 `utils/evidence.py` 安全落盘；默认拦截被 `max_body_size` 截断的半截响应体（`allow_partial=False`），配合 `instrumentation(action="rewrite_source")` + `intercept_request(mock_response={"body_file": ...})` 闭环离线打点与热替换
- 新增通用证据安全落盘模块 `utils/evidence.py` 及三项核心工具增强：
  - `evaluate_js(output_file, output_encoding="utf8"|"base64", overwrite=False)`：执行前预校验目标路径与编码，严格校验 JS 返回类型为 `string`，清洗孤立 UTF-16 代理项并拦截 `data:` URL / 非法 Base64，直接原子落盘大体积源码或字节码，仅向对话返回短预览与 `sha256`
  - `cookies(action="header", url=..., domain=..., name=..., output_file=..., overwrite=False)`：默认按当前 `http(s)` 页面 URL（或显式 `url`/`domain`）走 RFC 6265 路径长度排序与过期过滤生成标准 `Cookie` 请求头；指定 `output_file` 时以 `0600` 权限落盘且在工具返回中将 `header` 置为 `None`，防止会话凭据刷入上下文
  - `wait_for(mode="auto"|"request"|"navigation", after_id=...)`：支持按 URL glob 等待已捕获网络请求及其响应体收尾（`state` 与 `body_state` 非 `pending`），返回与 `list_network_requests` 一致的请求摘要
- 会话存活性与首标签页竞态修复：
  - `BrowserManager` 统一通过 `_select_usable_page()` 校验活跃标签页并自动从已打开的上下文标签页回退修复；浏览器断开或全部标签页关闭时，`launch_browser` 自动清理失效路由/状态并重建会话（返回 `recovered_stale_session=True`），消除 `already_running` 与死句柄之间的循环卡死；`check_environment` 同步报告 `usable` 与单页 `closed` 状态
  - `rdp_debugger`：`enable()` 改为调用支持取消信号的 `_wait_for_tabs()`（最多轮询 5s 等待刚启动浏览器的首个标签页注册），`_wait_first_page()` 在 `about:blank` 目标下见到可用标签页即返回并在最终无标签页时清理失败进程后报出明确诊断
- 感谢 [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) 贡献这两组通用证据闭环与会话健壮性改进（#29 #30）

详情见 [v1.13.0](docs/releases/v1.13.0.md)。

## v1.12.0（2026-11-20）— 跨 build 正则插桩、磁盘文件 Mock 与动态正则断点

- `instrumentation` 新增 `inject`（源码级正则插桩）：`[{find, before|after, group}]`，对每个匹配在起点前 / 结束点后插入语句，`$1..$99`/`$0` 引用捕获组，每组插入与原始匹配次数在 `inject.groups[]`、`status.inject_hits`、`log` 里可见，与 `tap_stage_calls`、`filter_*` 同时可用。四层语法保护：首尾 `;` 语句包裹（含 `}` 结尾与 `;\n…\n;` 行注释保护）；命中落在字符串/模板（含 `${...}` 嵌套）/注释/正则字面量（区分 `i++/2`、`obj.return / 2` 与 `if (...) /re/`）里时逐处跳过并报 `skipped_insertions`；`before` 落在 `switch` 的 `case`/`default` 标签前时词法跳过三元 `? :` 自动挪到冒号后（`label_shift`），排除 `{default: ...}` 对象属性；原脚本可解析（`esprima` + 本地随包 Acorn 支持现代 ES2025/ESM）时重解析校验并逐组回退
- `intercept_request` 的 `mock_response` 新增 `body_file`：校验 ≤10 MiB 常规 UTF-8 文件（相对路径按服务器工作目录解析），与 `body` 互斥，前置校验 `status`/`headers`，每次请求在工作线程重读（改完离线改写脚本直接 reload 即生效），`headers` 缺省按后缀推断 `content-type`
- `rdp_debugger` 新增 `url_pattern`（URL glob，如 `**/vm-bundle*.js*`）+ `find`（正则）+ `occurrence`（≥ 1）：单遍扫描并按 UTF-16 码元换算 `line/column`，`reload` / `enable` 重建 thread 后自动重新 `sources()` → 重算偏移 → 重下（支持中途取消立即退出），未命中写进 `reapply_failed`；`sources` / `source` / `breakable_*` / `remove_breakpoint` 同步支持 `url_pattern`
- 感谢 [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) 贡献这三个跨构建调试与插桩能力（#28）

详情见 [v1.12.0](docs/releases/v1.12.0.md)。

## v1.11.1（2026-11-15）— Windows 测试跳过与自动发版校验对齐

- 修复 `test_debugger_rdp.py` 中两条 POSIX Unix socket 路径测试在 Windows CI 未跳过的问题，并补充全平台验证 `make_unix_socket_path()` 在 Windows 下显式报错的单测
- 去重 `.github/workflows/ci.yml` 中重复列出的 `tests/test_debugger_rdp.py`，并对齐 Release Notes 章节格式以通过自动发布流水线

详情见 [v1.11.1](docs/releases/v1.11.1.md)。

## v1.11.0（2026-11-15）— Firefox RDP 断点调试

- 新增 `rdp_debugger(action=...)`：走 Firefox 原生 RDP（`-start-debugger-server`）补齐「真断点 / 单步 / 调用栈 / 作用域 / 暂停中求值 / 请求断点」。Firefox 没有 CDP，Playwright 侧只能事后回放，这个工具解决"停在某一行看局部变量"的需求；`action` 支持 `launch`、`attach`、`enable`、`sources`、`source`、`breakable_lines`、`breakable_positions`、`set_breakpoint`、`remove_breakpoint`、`wait_paused`、`frames`、`scopes`、`evaluate`、`step`、`resume`、`interrupt`、`reload`、`xhr_breakpoint`、`status`、`close`
- `evaluate` 可在不暂停的情况下驱动页面自身逻辑（点按钮、调用页面函数），不必再依赖 Playwright 交互；`xhr_breakpoint` 在请求发出前暂停，`fetch` 与 XHR 都命中，适合抓 `data` 这类被混淆代码构造的入参
- 工具为 `async def`，socket 收发与等待都在 `asyncio.to_thread` 里执行，不会阻塞 MCP 事件循环和 Playwright 那边的浏览器事件；同一会话的调用用一把锁串行化（并发调用不会再串结果），客户端取消请求后工作线程会退出
- 启动改为和 `launch_browser` 共用一套配置：可执行文件用 `camoufox.pkgman.launch_path()` 解析**当前激活**版本（macOS 落到 `Camoufox.app/Contents/MacOS/camoufox`，支持软链接解析，不再按 mtime 取最新），并继承 `CAMOU_CONFIG` 指纹、代理、`--headless`、`--os`、`--locale`、`browser_version`；临时 profile 写入 `user.js`（`devtools.debugger.remote-enabled`、`devtools.chrome.enabled`、`devtools.debugger.prompt-connection`），否则 `-start-debugger-server` 根本不开端口。默认端口改为随机空闲端口；重复 `launch`/`attach` 先关旧会话，MCP 退出时用 `atexit` + 信号处理快速打断阻塞等待并收尾；macOS/Linux 支持 0700 临时目录里的 Unix socket（Windows 显式拒绝 `unix_socket=true`）
- 消息分发修好：`resume`/`step`/`interrupt` 之后只接受新到的 `paused`（旧的不会被当成新的）；`call()` 按 actor 排队匹配回复，同一 actor 推来的事件不会再被当成回复，错误回复按 `message` 里的请求类型分辨是否迟到；`drain()` 有总预算、事件缓冲封顶，`newSource` 洪水不会再挡住请求
- 断点修好：改为 `location.sourceUrl` 定位（同一 HTML 的第二段及以后的内联脚本、导航后新建的 source 都能挂上），并支持直接传 source actor 断 `eval` / `new Function`；`remove_breakpoint` 按当初的 location 精确删除；`xhr_breakpoint` 用设置时的 path+method 移除（`"remove"` 不再被当 method 发出去）；新增 `breakable_positions` 列出可停列，列号按 1-based 收、内部转 0-based 并吸附，行上不可停时返回 `installed: false` 而不是 ok；`reload` 先 detach 旧 target，再在页面加载期间立即重下断点
- 工具层不再把错误变成成功：`frames` / `scopes` / `step` / `evaluate` 收到 `wrongState`、`noSuchActor` 等回复时返回 `{"error": ...}`；表达式命中断点时立刻返回 `paused-while-evaluating`，不会再等满超时给一堆 `null`；`source` 取长脚本按 UTF-16 码元分片（含 emoji 不会错位或半个字符），`max_chars` 截断显式标记；`step` 的 `direction` 写错报错而不是 `KeyError`
- `--self-test` 改为 `about:blank` + 注入脚本，不再访问第三方站点；冒烟测试与自测已在 Windows（camoufox 152 reverse.5）与 macOS（官方 Camoufox 158 `Camoufox.app`、原版 Firefox Nightly、`unix_socket=true`）实跑通过；探测路径与 `build_launch_plan` 禁止触发 Camoufox 自动下载；`attach` 断开不会误删外部 Unix socket；取消一次 `wait_paused` 后后续调用正常恢复；主线程入口确保信号清理可靠注册
- 感谢 [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) 贡献这个功能（#27）

详情见 [v1.11.0](docs/releases/v1.11.0.md)。

## v1.10.0（2026-11-12）— 插桩默认值、离线改写、iframe 日志与 preset 主世界

- `instrumentation`：`rewrite_calls` 默认改为关闭（调用改写会改变 `caller` 和递归深度），`max_file_size` 默认从 200KB 提到 2MB；原样放行和改写数到上限的文件逐个列出原因和建议值；新增 `action="rewrite_source"` 离线改写本地源码；每条事件带 `seq`、平坦化状态里的事件带 `stage`，`log` 支持 `after_seq`、`seq_window`、`stage` 切片并返回 `dropped`（#19 #20 #21 #25）
- 同源 iframe 里的探针和插桩事件写进顶层日志，带 `frame_url`、`frame_depth`；`hook_jsvmp_interpreter` 返回 `coverage`，写明能记录和记录不到的范围（#23 #24）
- `inject_hook_preset` 和 `pre_inject_hooks` 的 preset 改装到页面主世界，能记到页面自己的 XHR、fetch、cookie 读写；`remove_hooks` 能还原，`get_request_initiator` 改读主世界的日志
- `compare_env` 补齐 canvas、WebGL、audio，传 `output_path` 导出完整环境包（#22）；新增 `stage_break` 和 `trace_session`（#26），工具变为 41 个
- 感谢 [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) 的问题报告和贡献

详情见 [v1.10.0](docs/releases/v1.10.0.md)。

## v1.9.4（2026-11-10）— 平坦化 VMP 阶段插桩

- `instrumentation(action="install")` 新增 `tap_stage_calls`（默认关闭）：把控制流平坦化 JSVMP 的分发调用改写成逐状态的 `tap_stage` 事件，调用结果不变；`action="log"` 新增 `hot_stages` 统计，可以按状态号筛选
- 文件解析失败时阶段插桩照样生效，状态里的 `last_mode_used` 显示 `ast (stage taps only)`；文件能解析时只改写真正的 return 语句；开 `include_source_site` 时阶段事件和普通 tap 的位置都对应原始脚本
- 感谢 [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) 贡献这个功能（#18）

详情见 [v1.9.4](docs/releases/v1.9.4.md)。

## v1.9.3（2026-11-10）— JSVMP 探针修复

- `hook_jsvmp_interpreter` 和 `navigate(pre_inject_hooks=["jsvmp_probe"])` 的探针改装到页面主世界。以前装在隔离世界，页面脚本的读取和调用一条都记录不到；日志改用 `evaluate_js("window.__mcp_jsvmp_log || []", world="main")` 读取
- proxy 模式修复无限递归：包装 `Function.prototype.call/apply/bind` 后，探针内部改用保存好的 `Reflect.apply`。以前装上后同一环境里再执行 JS 就报 too much recursion，不带 `script_url` 时工具调用会卡到超时
- `remove_hooks` 能完整还原探针替换过的函数、getter 和全局对象；探针自己的全局变量改为不可枚举，安装提示只在文档开头打印或放进工具返回值，页面代码拦截 console 也看不到

详情见 [v1.9.3](docs/releases/v1.9.3.md)。

## v1.9.2（2026-11-10）— JSVMP 探针转义修复

- `hook_jsvmp_interpreter` 改用 `json.dumps` 把 `script_url` 写进 hook，引号、反斜杠和换行都只是字符串内容，不会再跳出字符串执行代码。以前含反斜杠或换行的值会被改坏或让 hook 装不上
- 模板开头的注释不再写入 `script_url`，值里带 `*/` 也不会再跳出注释
- `max_entries` 先转成整数再写入 hook
- 感谢 [@tunguyen1993](https://github.com/tunguyen1993) 报告问题并给出修复建议

详情见 [v1.9.2](docs/releases/v1.9.2.md)。

## v1.9.1（2026-11-06）— 启动参数修复

- 修复 `launch_browser` 覆盖启动参数的问题：`--headless`、`--os`、`--locale`、`--geoip`、`--humanize`、`--block-images`、`--block-webrtc` 现在调用它时也生效，传了的参数优先
- README 改版，版本记录移到 `CHANGELOG.md`，工具表和使用场景移到 `docs/TOOLS.md`
- 新增 MIT `LICENSE` 文件

详情见 [v1.9.1](docs/releases/v1.9.1.md)。

## v1.9.0（2026-11-05）— uvx 安装支持

- 支持用 `uvx` 按标签固定版本安装和启动，不需要克隆仓库；新增 `--version`
- 第三方库写到 `stdout` 的文本改走 `stderr`，缺少浏览器时的下载提示不再混进 MCP 协议流
- Playwright 启动补丁改为写临时文件后原子替换，不再改到 uv 全局缓存里其他环境共用的文件
- `check_environment` 在没有可用浏览器时给出 `camoufox fetch` 命令
- 感谢 [@chung1912](https://github.com/chung1912) 提出 `uvx` 安装建议，并给出 `uv tool install` 的可用配置

详情见 [v1.9.0](docs/releases/v1.9.0.md)。

## v1.8.0（2026-09-08）— 真实源码实操与观测语义修复

- 真实 KProtect VM、javascript-obfuscator CFF、CryptoJS/FingerprintJS 多轮本地实操；失败反馈进入修复与复验。
- 插桩保留异常、this 和求值顺序，主世界/Frame 日志可读；本地 Acorn 支持现代语法，保守跳过不安全改写。
- 精确字符串可选 `evaluate_js(result_format="json_ascii")`；低副作用函数日志可选 `hook_function(serialization="preview")`，同步异常有明确记录。
- 动态脚本按当前响应处理，不因改写失败重放请求；原生快照明确当前页面与世界。

详情见 [v1.8.0](docs/releases/v1.8.0.md)、[真实源码与验证](docs/REAL_SOURCE_VALIDATION.md)。

## v1.7.0（2026-09-08）— 经多轮 Agent 实操的证据与诊断

- 新增 `compare_network_requests`、`save_response_body`，保留原始请求语义并明确哈希/字节口径。
- 环境检查按任务范围提示复用与失效，不默认清理已有证据；导航保留原始失败，快照有界等待与输出。
- 三轮九个独立任务保留失败并反馈修正，最终一轮签名/WASM/分页全部通过独立验收。

详情见 [v1.7.0](docs/releases/v1.7.0.md)、[公开研究与实操记录](docs/RESEARCH_AND_VALIDATION.md)。

## v1.6.0（2026-09-07）— 通用采集与独立验签

- 同 URL 并发响应按 Request 对象关联，完整采集 Cookie/Set-Cookie，并明确失败、淘汰、未完成任务和截断状态。
- `list_network_requests(limit=100, after_id=0)` 增量读取；`export_network_capture` 导出有版本号的 JSON，默认掩码，保留旧调用方式。
- `verify_signer_offline(..., runtime="node")` 可不启动浏览器验证独立签名函数；默认 browser 路径不变，无有效期望值的样本不会再误通过。
- Cookie 组合过滤只删除同时匹配的条目，老运行库通过逐条过期兼容；导出不会覆盖旧文件，采集清理不会复用旧请求 ID。

详细行为、限制与示例见 [通用采集契约](docs/GENERAL_COLLECTION.md) 和 [v1.6.0 版本说明](docs/releases/v1.6.0.md)。

## v1.5.2（2026-09-07）— 旧主世界通道兼容性

- 使用与真实调用相同的 Promise 形式探测主世界通道，识别只能返回同步结果的旧构建
- 不支持时在执行用户代码前选择 `wrappedJSObject` 回退，继续避免失败后重复执行

## v1.5.1（2026-09-07）— Trace 清理与 Hook 生命周期修复

- 修复清空 Trace 后再次调用目标函数抛错，保留页面原函数的返回行为
- 主世界通道先做无副作用探测，执行失败后不再通过另一通道重复运行用户代码
- 持久 Hook 可预先注册尚未创建的目标 Frame，返回明确的 `pending` 状态
- 补齐当前 Frame 各执行世界的 Hook 卸载；不可恢复的锁定属性明确报告，无需重编浏览器

## v1.5.0（2026-09-04）— 主世界、Frame 与可靠持久 Hook

- `evaluate_js/hook_function` 新增显式 `world="main"`，默认隔离上下文保持不变；Camoufox 原生 `mw:` 优先，旧版可安全回退
- 增加 Frame 清单与 `frame_url/frame_name/frame_index`，多匹配和不稳定持久索引明确拒绝
- 持久 Hook 增加有界等待和通用赋值监听，可捕获动态函数首次调用；缺失目标返回 `pending/target_not_found`，不再假报成功
- 恢复 `get_trace_data`，Trace 缓存按 world/Frame 隔离且有界；修复 intercept 忽略 `persistent` 的问题
- Firefox 135、官方 152、reverse.5 及真实 FeiLin 页面验证通过，无需重新编译浏览器

## v1.4.1（2026-09-03）— Firefox 152 LocalStorage 追踪路径对齐

- 配套 `camoufox-reverse` reverse.5，将既有 `localStorage.getItem/setItem`
  两点迁移到 Firefox 152 默认 LSNG `LSObject` 路径
- PropertyTracer 扩为 77 点、protocol 1 不变，事件 object/property/kind 与
  MCP 聚合行为不变；LSObject 与 partitioned 路径由 native site 区分
- 实时事件解析与聚合无需行为改动；默认 Trace-off、135/reverse.3/reverse.4
  兼容路径不变。历史 JSONL 无构建 marker，查询时 `hook_count` 改为明确未知

## v1.4.0（2026-09-03）— PropertyTracer 正确性、隔离与交互追踪

- 配套正式版 `camoufox-reverse` reverse.4：75 个原路径不变，正确区分 get/set/call，并解析 native site、进程序列和微秒时间扩展字段
- `trace_property_access` 新增兼容的 `action=start/stop/query/capture/clear/status`；可在 start 后继续执行页面操作，再 stop 聚合
- 每次浏览器启动分配独立 trace run，控制、清理和历史查询不再影响并发 MCP 实例
- 修复无浏览器时旧 control 文件被误报为 `installed/trace_active`；`check_environment` 现在拆分 installed、trace_capable、trace_active
- 新窗口严格执行 off → drain → cleanup → on，避免 Windows 开放文件混入旧事件
- 新增 kind/site 过滤、跨进程确定性排序、cap 提示及 capability 协商
- `collect_values` 明确为追踪后的安全快照；Cookie 与可能产生副作用的 API 默认跳过
- 可由 Camoufox 0.5 元数据识别的官方浏览器请求 `enable_trace=True` 时，不再注入无效配置或关闭 sandbox；普通启动保持不变
- Camoufox 0.4 的官方 135 与早期无 marker 的定制 135 无法在启动前区分；为兼容旧定制版，显式请求 Trace 时仍尝试旧握手，默认 `enable_trace=False` 不受影响

## v1.3.0（2026-09-02）— Camoufox 152 与无侵入多版本选择

- `launch_browser` 新增可选 `browser_version`，单次选择 Camoufox 0.5+ 已安装版本且不修改 active 配置
- 选择器强制使用 repo 限定并拒绝歧义；active/selected version+build 不一致时明确拒绝
- `check_environment` 新增 Camoufox Python、active、installed selectors、能力标记及旧缓存迁移风险诊断
- 修复主机为 `C.UTF-8` 时生成无效 `locale="C"`、导致浏览器无法启动的问题
- 默认参数保持不变；Camoufox 0.4.x + Firefox 135 用户无需迁移，官方浏览器仍可使用全部非 PropertyTracer 工具
- 配套可选的 [Camoufox Reverse 152 beta.30](https://github.com/WhiteNightShadow/camoufox-reverse/releases) 预发布构建
- 感谢 [@dsaw1111](https://github.com/dsaw1111) 报告定制版与官方版本差距

## v1.2.0（2026-08-11）— 通用源码执行点映射

- `instrumentation(action="install")` 新增默认关闭的 `include_source_site`
- AST 与 regex 插桩事件可携带内容寻址的稳定 `site_id` 和单调 `seq`
- `instrumentation(action="log")` 返回原始脚本 SHA-256、URL、字符区间与 AST 行列 sidecar，并补齐 `hot_functions`
- 默认 tap 事件字段保持不变；不执行用户提供的任意 AST 脚本，也不把单个 VM 的变量名猜成通用 PC/opcode
- 感谢 [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) 提出执行点关联需求并提供分析材料

## v1.1.2（2026-08-11）— Windows 引擎追踪配置修复

- 修复 Windows 上 Camoufox 将配置拆为 `CAMOU_CONFIG_1..n` 后，`enable_trace=True` 无法注入 `propertyTrace`、持续返回 `engine_trace_not_available` 的问题
- 完整重组原始 JSON 后再合并追踪配置，并按平台限制重新生成任意数量的连续分块；同时清理旧分块，保留全部原始指纹配置
- 对数字顺序、十块以上配置、Unicode、分块扩缩容、无效配置及调用真实 `camoufox.utils.get_env_vars()` 模拟 Windows 分块增加回归测试
- 针对本问题，已安装支持属性追踪的 `camoufox-reverse` 用户只需升级 MCP，无需重新编译或替换浏览器
- 感谢 [@Code-xy](https://github.com/Code-xy) 报告问题、完成 Windows 实机定位并提供修复思路

## v1.1.1（2026-07-29）— AST 链式调用插桩修复

- 修复 `new X().m1().m2()`、`Array.prototype.slice.call(arguments)` 等嵌套调用因父子 AST 编辑区间重叠而生成损坏代码的问题
- 仅在编辑区间重叠时保留外层插桩；普通成员访问和函数调用的现有改写行为保持不变
- `instrumentation(action="status")` 新增 `last_mode_used`，可区分 AST、regex 回退和超大文件跳过路径

## v1.1.0（2026-07-29）— 引擎追踪、浏览器接管与 Schema 兼容

> 稳定版：新增引擎层属性追踪和已运行浏览器接管，并提升严格 JSON Schema
> 服务及跨平台运行的兼容性。

**新增工具**
- `trace_property_access` — Gecko 原生 DOM/Web API 定点追踪，不改写页面 JS 对象；支持 summary/timeline/sequence/search 四种视图
- `list_trace_files` — 列出本地 trace 文件
- `query_trace_file` — 查询历史 trace 文件

**变更**
- `launch_browser` 新增 `enable_trace` 参数，启用后自动注入 `CAMOU_CONFIG` 和 `MOZ_DISABLE_CONTENT_SANDBOX`
- `launch_browser` 新增 `ws_endpoint`，可接管已运行的 Camoufox 浏览器
- `check_environment` 新增 `camoufox_reverse` 字段，检测定制版浏览器安装状态
- 自动规范化顶层可选参数 schema，兼容 Moonshot/Kimi 等严格校验服务（感谢 [@tuntun1337](https://github.com/tuntun1337) 的贡献）

**稳定性修复**
- 修复 Windows 环境下 Camoufox/Playwright 导入死锁
- 修复 Playwright Firefox driver 的 `pageError` 崩溃
- 修复插桩改写响应后因 `Content-Encoding` 导致的内容丢失

**依赖**
- MCP Python SDK 固定为 `mcp>=1.29,<2`；v2 迁移将在后续版本单独进行

- 需要 [camoufox-reverse](https://github.com/WhiteNightShadow/camoufox-reverse) 定制版浏览器（可选，不装不影响其他工具）

## v1.0.0（2026-04-18）— 工具精简 + 回归纯 JS 逆向工具集

> **重大版本**：80 → 32 工具，schema tokens 减半。移除 Session 档案/断言系统，回归纯 JS 逆向工具定位。

**工具合并（v0.9.0）**
- `network_capture(action=start/stop/clear/status)` ← start/stop_network_capture
- `scripts(action=list/get/save)` ← list_scripts / get_script_source / save_script
- `search_code(keyword, script_url=None)` ← search_code / search_code_in_script
- `hook_function(path, mode=intercept/trace)` ← hook_function / trace_function
- `instrumentation(action=install/log/stop/reload/status)` ← instrument_jsvmp_source / get_instrumentation_log / stop_instrumentation / reload_with_hooks / get_instrumentation_status
- `cookies(action=get/set/delete)` ← get_cookies / set_cookies / delete_cookies

**移除的工具**
- Session 档案系统（7 个）：start/stop_reverse_session、list_sessions、get_session_snapshot、attach_domain_readonly、export/import_session
- 断言系统（4 个）：add/verify/list/remove_assertion
- 冷工具（37 个）：trace_property_access、freeze_prototype、find_dispatch_loops、get_page_content、bypass_debugger_trap、check_detection、get_fingerprint_info、dump_jsvmp_strings、evaluate_js_handle、add_init_script、set_breakpoint_via_hook、get_breakpoint_data 等

**新增**
- `verify_signer_offline` — 无状态签名函数验证（替代 verify_against_session）

**Bug 修复（v0.8.1）**
- `evaluate_js`：多策略 JSON 解析（控制字符清理、双重编码解包）
- `navigate`：默认清理网络缓存，防止跨导航请求污染
- `get_network_request`：`max_body_size` 参数控制 body 截断（默认 5000）
- `launch_browser`：already_running 时返回残留状态诊断

**移除的依赖**：`tldextract`（仅 Session 使用）

**设计理念**：MCP 是纯工具集（stateless），不做工作流管理。分析项目的记忆/累积属于 skill 层和用户工作区。

## v0.6.0 — 实战 Bug 修复

- `hook_jsvmp_interpreter(mode="proxy")`：修复 Proxy 递归导致 `too much recursion`
- `remove_hooks`：真正恢复 Proxy 对象
- `evaluate_js`：BOM / lone surrogate / whitespace 自动清理
- `instrument_jsvmp_source`：CSP 预检
- `navigate`：超时优雅降级

## v0.5.0 — 签名型反爬兼容

- `instrument_jsvmp_source` 默认 MCP 侧 AST 改写
- `hook_jsvmp_interpreter` 新增 `mode="transparent"`
- 反爬类型决策表 + JSVMP Playbook

## v0.4.0 — 通用 JSVMP 适配

- 源码级插桩、Cookie 归因、运行时探针
- hook_jsvmp_interpreter 多路径覆盖重写

## v0.3.0 — 稳定性修复

## v0.2.0 — Hook 持久化 + JSVMP 分析

## v0.1.0 — 初始版本（44 工具）
