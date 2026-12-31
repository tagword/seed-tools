# Changelog

## 1.0.20 (2026-12-31)

- **fix(todo)：未分类会话（project_id 为空）不再报「当前会话未关联项目」**
  - 项目/会话改从 chat ctx（`get_active_chat_ctx`）取，回退 episodic/llm session
  - 空 project_id 归到 `__unassigned__` 桶，与 state 工具口径一致
  - 依赖下限 `seed-kernel>=1.0.33`

## 1.0.19 (2026-12-31)

- **feat(state_tools)：三个工具加 `scope` 参数，补齐「项目内 agent 工作状态」写入**
  - `scope='project'`（默认）：原行为，项目共享会话分片
  - `scope='agent'`：`<project_root>/.codeagent/<agent_id>/state.md`，本 agent 在本项目的工作状态；
    `state_write` 覆写前把旧内容归档到 `state_history/`，`state_read`/`state_list` 可读任意 agent（`agent_id` 参数）
  - 依赖下限 `seed-kernel>=1.0.32`

## 1.0.18 (2026-12-31)

- **refactor(state_tools)：`_state_root` 委派给 `seed.core.project_state.state_root`**（路径公式单一来源）
- 依赖下限 `seed-kernel>=1.0.31`；`__version__` 与 pyproject 对齐

## 1.0.17 (2026-12-31)

- **feat(session-manage)：新增 `session_archive` 工具**（`session_manage_tools.py`）
  - 归档 / 取消归档会话（软删除）：`session_archive(session_id, project_id="", archived=True)`
- **feat(session-list)**：`session_list` 新增 `include_archived=false` 参数（默认隐藏已归档）
- **feat(session-obs)**：新增 `session_inbox` 工具 —— 读某会话的「调用完成通知」
  （每次 `session_message` 结束由宿主写一条：call_id / target / status / rounds / total_tokens / reply_preview）

## 1.0.16 (2026-12-31)

- **feat(session-obs)：新增 `session_usage` / `session_trace` 观测工具**（`session_obs_tools.py`）
  - `session_usage(session_id="", limit=20)`：按目标会话聚合 `session_calls/runs.jsonl`——
    调用次数 / 总 token / 总轮次 / 总耗时 / 状态分布 + 最近明细（新的在前）
  - `session_trace(call_id, limit=40)`：读 `session_calls/traces/<call_id>.jsonl` 的过程事件
  - call_id 做正则校验（`sc-<alnum>`），防止路径穿越；只读，agent 取自当前 chat ctx

## 1.0.15 (2026-12-31)

- **feat(state-tools)：新增 `state_write` / `state_read` / `state_list`（按项目共享 + 按会话分片）**
  - 存放 `agents/<id>/projects-data/<pid>/state/`：`sessions/<sid>.md` + `.json`、`history/<sid>/<ts>.md`、`index.md`
  - 分片归属由 chat ctx 的 session_id 决定（写不到别人的分片）；写盘 `tmp + os.replace` 原子替换
  - 旧内容自动归档（保留最近 20 份）；作用域是**项目**，不同项目互相隔离
- **feat(session_message)：新增 `idempotency_key` / `result_contract` 参数**（透传 session bus）
  - 依赖下限 `seed-kernel>=1.0.29`

## 1.0.14 (2026-12-31)

- **feat(session-tools)：新增 `project_create` / `session_create` 两个工具**
  - `project_create(name, path="")`：新建项目（非空、≤120 字），返回 project_id
  - `session_create(project_id="", title="")`：新建空会话，返回 session_id；
    不传 project_id 默认落调用方所在项目，`__unassigned__` 显式未分类，
    project_id 不存在 → `rejected / project_not_found`
  - 依赖下限 `seed-kernel>=1.0.28`（SessionBus Protocol 新增 create_project / create_session）

## 1.0.13 (2026-12-31)

- **feat(presets)：能力判定支持多能力 `capabilities` 列表 + 默认槽位兜底**
  - `resolve_capability_preset` 新增第 3 级兜底：`config/default_presets.json` 的对应能力槽位
    （配置页「默认模型」行写入）；优先级仍为 活动上下文 → 环境变量 → 默认槽位 → 唯一匹配 preset
  - 能力判定优先 `capabilities` 列表，回退 `supports_*` 布尔；调用方改传能力名（`image` / `vision` …）
  - 测试：`tests/test_preset_helpers.py`（5 例）

## 1.0.12 (2026-12-29)

- fix(deps): `seed-kernel>=1.0.26`（原 `>=1.0.25`）
  - 1.0.25 的 agent_tools 分层改动会让**没有 tools.json / 只有 acquired.allow 的 agent 丢失
    bash、file_write 等能力工具**；1.0.26 修复了该回归
  - 本包依赖下限提到 1.0.26，避免装上带回归的 1.0.25

## 1.0.11 (2026-12-29)

- fix(deps): 补上 `seed-kernel` 版本下限 `>=1.0.25`
  - `session_tools.py` 引用的 `seed.core.agent_context.get_active_chat_ctx` /
    `seed.integrations.session_bus.get_session_bus` 在 seed-kernel v1.0.25 才提供；
    此前 pyproject 里是裸 `seed-kernel`（无下限）

## 1.0.10 (2026-12-29)

- feat(session-tools): 新增 `session_list` / `session_message` / `session_status` / `session_cancel` 四个会话间消息工具
  - 工具只做参数透传 + `chat_ctx` / `session_bus` 检查，执行由宿主注册的 `SessionBus` 实现
  - `seed_tools/session_tools.py` + `_registration.py` 注册；README / ARCHITECTURE 工具表同步

## 1.0.9 (2026-10-22)

- fix(self_reflect): **单槽覆盖导致反思静默丢失**
  - `log_experience(task_id="self_reflect")` 恒定写同一文件名，任一 agent/session
    调用都会覆盖上一个写入者。实测：default agent 的全局反思被 agent0 的
    newshub 日报任务覆盖，且无备份
  - 现在写入前把上一份归档到 `memory/reflections/<时间戳>-<session>.md`，
    保留最近 30 份
  - `self_reflect.md` 本身仍是最新一份 —— **审计契约不变**
  - 归档目录在 `experiences/` 之外，不增加经验文件计数（避免被误判为污染）；
    内容相同则跳过（幂等）；归档失败不阻断反思写入

## 1.0.8 (2026-10-22)

- fix(patch): `apply_patch` 三个真实缺陷——此前会**静默损坏文件**
  - **上下文不匹配时静默写错位置**（最严重）：hunk 上下文行与目标文件不符时，
    原实现不做任何校验，直接把内容写到声明行号处并报 `APPLIED` 成功。
    实测：声称第 1 行是 `XXX`（实际 `AAA`），仍把第 3 行 `CCC` 改成 `DDD`。
    现在逐行严格校验上下文与删除行，不匹配即失败并报出**行号 + 期望/实际内容**，
    文件保持原样
  - **无法创建新文件**：`--- /dev/null` 被当作普通路径，报 `SKIP: file not found`。
    现在支持新建（含自动创建父目录），并拒绝覆盖已存在文件
  - **hunk 头行数不校验**：`@@ -1,99` 实际只有 3 行也照打。现在校验
    `old_count` 与实际内容行数一致
  - 附带：信封格式（`*** Begin Patch`）与缺行号 `@@` 给出**可诊断提示**
    而非笼统的 `No file hunks found`；路径越界明确报错
- test: 新增 `tests/test_patch_tools.py` 18 项契约测试；做反向验证
  （注入"关闭上下文校验"后精确挂掉 4 项），确认测试真的能抓住缺陷

## 1.0.7 (2026-10-22)

- feat(a2a): 新增 `a2a` 工具（分类 `agent`）——调用外部 A2A Agent
  - `action`: `send` / `stream` / `get` / `cancel` / `discover`
  - 协议实现由宿主提供，工具层延迟导入，`seed-toolbox` 保持零反向依赖
  - 流式按 A2A `append` 语义处理：增量片段拼接、全量快照覆盖
    （此前一律拼接会导致内容重复）
  - token 走 `CODEAGENT_A2A_TOKEN` 环境变量，不硬编码

## 1.0.6 (2026-08-27)

- fix(cron): apply/reload handler 返回真实 reload 结果（此前吞掉失败，UI 误判成功）+ 去掉重复 Tool import

## 1.0.5 (2026-08-06)

- fix(code_check): PyInstaller 打包环境下从 bundle 内 `tools/bin` 探测 ruff 二进制（修复 Windows exe 中 code_check 提示 ruff 缺失）；补齐缺失的 `Path` import

## 1.0.4 (2026-08-06)

- feat(vision): `_call_vision_llm` 返回 `(text, usage)` — vision_analyze 结果附带 usage 统计（token 用量），media.py 视频分析同步兼容
- chore: bump version to 1.0.3 for next development cycle

## 1.0.3 (2026-07-24)

- feat: MCP skill 工具 — mcp_list_skills/mcp_skill_handler + transport 感知展示
- fix: web_fetch 支持 SEED_WEB_FETCH_MAX_BYTES 截断 + duckduckgo search 结果上限保护
- fix(env): 替换 CODEAGENT_* 环境变量读取为 SEED_* 通过 env_access
- refactor(scaffold): 模板数据拆到 seed_tools/templates/ 目录
- refactor: 清除 seed-tools 对 codeagent 的逆向依赖

## 1.0.2 (2026-06-??)

- feat: team capability Phase 1 — call_agent/dispatch/parallel 工具
- feat: 新增视频生成工具（video_generate, Agnes agnes-video-v2.0）
- feat: 多模态工具 — vision_analyze, image_generate, music_generate
- feat: scaffold 新增 react-shadcn 模板
- feat: instruction_read 工具（锁定发布包读取）

## 1.0.1 (2026-05-??)

- feat: LSP/MCP/patch/symbol/test_run 等开发工具
- feat: 增强 file_write, scaffold, test_run 工具
- feat: cron 管理工具（seed_cron_path/reload/apply）
- fix: 重命名 browser_a→browser, git_a→git 统一导入名
- chore: 清理构建产物，添加 .gitignore

## 1.0.0 (2026-05-??)

- feat: 初始公开发布 — 30+ 内置工具
- 工具分类：文件、Shell、代码分析、Web 搜索、浏览器自动化、
  数据库、Git、部署、项目分析、记忆管理、待办管理等
- docs: README（工具清单 + MIT License）
