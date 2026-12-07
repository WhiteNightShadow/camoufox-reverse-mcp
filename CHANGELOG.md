# 更新记录

[中文](CHANGELOG.md) | [English](CHANGELOG_en.md)

v1.1.1 起每个版本的完整说明在 [docs/releases](docs/releases)，发布包在 [Releases](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/releases)。

## Unreleased

- `cookies` 新增 `action="summary"`：只返回 Cookie 的形状，不返回值本身（也不返回值的哈希）。每行字段为 `name`、`length`（值字符长度）、`domain`、`path`、`httpOnly`、`secure`、`expires_in`（距过期的秒数，会话 Cookie 为 `null`，已过期为负数），整体返回 `{"action": "summary", "count": N, "cookies": [...]}`。`domain` / `name` / `url` 过滤语义与 `get` 完全一致（共用同一段筛选逻辑），用于在决定是否调用 `header` 落盘之前先看清 jar 的规模与过期情况
- 新增 `replay_request`：重放一条已捕获请求，可改 query 参数、请求头与 Cookie；只负责发送与归类，不做「哪个参数必需」的判断。给 `request_id` 时从 `browser_manager._network_requests` 读取原始 URL / method / headers / Cookie（Cookie 仅用于本次发送，绝不回显），给 `url` 时按 GET 发送；`set_params` / `remove_params` 在原 query 串上做增删，未列出的参数保持原有顺序、重复与原始编码。返回 `http`、`bytes`、`content_type`、`business_code`（JSON 顶层 `status_code` / `code` / `err_no` 之一）、`class`、`response_head`（前 300 字符）、`request_url`、`method`、`session_epoch`；`class` 判据为站点无关的固定顺序：`not_sent` → `transport_error` → `empty_body`（`bytes == 0`）→ `biz_error`（`http >= 400` 或 `business_code != 0`）→ `accepted`（其余 2xx 且有 body）。docstring 明确 `empty_body` 在多数站点表示被门禁拒绝，但判据由使用方决定，工具不代为解释
- `list_network_requests` 新增结构化查询字段：`query_params`（`dict[str, str]`，键完整取自请求 URL 的 query，不再受 URL 预览长度影响；值超过 `URL_PREVIEW_CHARS`（200）时截断并以 `…` 结尾；无 query 时为 `{}` 而非 `None`）与 `query_param_multi`（`dict[str, int]`，只列出出现次数 >1 的键及其次数，如 `{"fp": 2}`；这类重复键在 `query_params` 里保留最后一个值）。同时新增可选参数 `full_url: bool = False`，为 True 时 `url` 返回完整 URL 且 `url_truncated` 为 False。目的是让参数排查不必先把整条签名 URL 拉进上下文
- `launch_browser` 与 `navigate` 的返回新增真实抓包状态三字段：`capture_active`（bool）、`capture_pattern`（str|None）、`buffer_size`（int）。取值直接来自 `BrowserManager.capture_status()`（与 `network_capture(action="status")` 同一份状态源），因此 relaunch 后「`capturing` 为 true 但缓冲为空」的情况不再被误读成「请求没有发生」；`navigate` 的结果反映 `clear_network_capture` 之后的缓冲
- 新增 `session_epoch`（`BrowserManager` 上计数，初值 0，每次成功启动或附加到浏览器时 +1）：`launch_browser`、`navigate`、`list_network_requests`（每条 summary 都带同一个值，不改变 list[dict] 形状）、`get_network_request` 均返回该字段。语义写在 docstring 里：跨 epoch 的证据不可混用（relaunch 会重置 id 与缓冲）
- `evaluate_js` 的返回新增 `realm`：`{"world": str, "global_count": int, "has_page_globals": bool}`。`global_count` 是在**执行上下文本身**（同一 world / frame）取到的 `Object.getOwnPropertyNames(window).length`，在调用方表达式之前测量，因此表达式自己新增的全局不会污染它；`has_page_globals` 用 `global_count >= 300` 作为启发式判据（隔离世界约 76，加载过站点脚本的真世界通常 1000+），docstring 明确写了这是启发式而非证明、且隔离世界看不到页面定义的全局。测量只读属性名、不触发 getter、不额外 await、不重放表达式：诊断随同一次求值一起返回。取不到时 `realm` 为 `None` 并附 `realm_error`，主结果照旧返回
- `trace_property_access` 新增可选参数 `script_url_pattern`（语义与 `instrumentation` 的 `url_pattern` 一致：含 `*` 按 glob，否则子串匹配），并新增返回字段 `script_filter`：`{"applied": bool, "pattern": str|None, "note": str|None}`。当前引擎事件里没有任何脚本来源字段（`s` 是原生注入点标识，如 `document.cookie.set@dom/base/Document.cpp`），所以本构建下 `applied` 恒为 `False`、`note` 说明「script attribution unavailable in this build; filter ignored」，**事件保持未过滤继续返回**——不把「引擎不提供归因」变成「一条都没匹配」。引擎一旦提供脚本来源（`script_url` / `sourceUrl` / `filename` 等），过滤自动生效、每条 sequence/search 事件带上 `script_url`，`coverage.script_attribution` 报告实际可用的键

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
