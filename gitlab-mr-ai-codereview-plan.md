# GitLab MR AI Code Review Bot（CI 路线）项目计划书

## 1. 整体项目概述

**项目名称**：GitLab MR AI Code Review Bot（CI 路线）  
**目标**：当 GitLab Merge Request（MR）创建/更新时，自动拉取 MR diff，调用免费（自托管）LLM 生成 Code Review 结论，并将问题与建议以 **MR Discussion 评论**形式写回 GitLab。  

### 1.1 范围（MVP）

- 覆盖 MR 自动 review（不做 Webhook 服务、不做审批/合并控制）
- 输出以“总评 + 按文件分组问题清单”为主（不做行内 position 评论）
- 支持自托管 Ollama（免费）作为默认 LLM 后端

### 1.2 不在 MVP 范围（后续迭代可做）

- 行内评论（需要 position/line mapping，复杂度高）
- 多模型路由、自动修复提交（auto-fix commit）
- 跨仓库统一配置中心/管理后台

---

## 2. 功能列表

### 2.1 核心功能（必须）

- **MR 触发**：MR 创建/更新触发 CI Job（仅在 MR pipeline 场景运行）
- **变更获取**：通过 GitLab API 获取 MR 变更文件与 diff
- **Diff 预处理**
  - 过滤无关文件（如 lockfile、生成物、二进制、超大文件）
  - 按文件/按块分割 diff，控制单次上下文长度
- **Prompt 组装**：注入仓库语言/目录结构/编码规范（可配置）
- **LLM 调用**：调用 Ollama HTTP API（默认），支持超时/重试
- **评论发布**：将 review 结果发布到 MR Discussion（Markdown）
- **幂等与去重**：同一 MR 同一 commit（或 pipeline）避免重复刷屏

### 2.2 配置与控制（建议做进 MVP）

- **开关**：可通过 CI 变量启停、通过 MR 标题/描述关键字跳过（如 `[skip ai review]`）
- **输出级别**：只输出高风险问题 / 全量问题（可配置）
- **Token/地址**：GitLab token、Ollama 地址、模型名都用 CI Variables 管理

### 2.3 非功能需求（建议明确为验收口径）

- **安全**：token 不落盘；日志不输出敏感信息；评论内容不包含 secret
- **稳定性**：API/LLM 异常时 CI 给出可读错误，且不会阻断主流程（可配置为 allow_failure）
- **性能**：对超大 MR 限流/截断/只 review 变更最多的 N 个文件
- **可观测**：输出基本指标（耗时、文件数、diff 行数、是否截断）

---

## 3. 技术栈选择（路线 1：GitLab CI）

- **触发与执行环境**：GitLab CI（MR Pipeline）
- **语言**：Python 3（脚本型适合做 API 调用与文本处理）
- **HTTP 客户端**
  - MVP：Python 标准库 `urllib`（零依赖）
  - 可选：`requests`（更易维护）
- **LLM 后端（免费优先）**：Ollama（自托管）
  - 模型建议：`qwen2.5-coder:7b`（起步）/ `qwen2.5-coder:14b`（更好）
- **GitLab 集成方式**：GitLab REST API v4
  - 获取 MR changes：`GET /projects/:id/merge_requests/:iid/changes`
  - 发 Discussion：`POST /projects/:id/merge_requests/:iid/discussions`
- **密钥与配置管理**：GitLab CI Variables（Masked + Protected）
- **可选增强**：静态分析（lint/test）→ AI 只总结与补充风险点

---

## 4. 功能模块和交互关系

### 4.1 模块划分

- **CI Orchestrator（.gitlab-ci.yml）**
  - 判断是否 MR pipeline
  - 拉起脚本并传入环境变量
- **GitLab API Client**
  - 读取 MR 元信息、changes、diff
  - 发布 discussion
- **Diff Processor**
  - 文件过滤（扩展名、路径、大小）
  - diff 分块（按文件、按 hunk、按 token/字符阈值）
  - 关键信息提取（语言、测试目录、风险文件）
- **Prompt Builder**
  - 系统指令：审查重点（安全、并发、性能、边界、错误处理）
  - 输出格式：可解析 Markdown（含严重级别与建议）
- **LLM Client（Ollama）**
  - chat 调用、超时、重试
  - 可选：并发请求 + 汇总（注意限流）
- **Comment Publisher**
  - 生成最终 Markdown
  - 幂等策略：查找已有“AI Review Bot”标识的 discussion（或以 commit SHA 作为 key）

### 4.2 交互流程（时序）

1. 开发者 push → MR 更新 → GitLab 触发 MR pipeline
2. CI job 运行脚本
   - 读取 `CI_PROJECT_ID`、`CI_MERGE_REQUEST_IID`、token 等
   - 调 GitLab API 拉 changes/diff
   - Diff Processor 分块 + Prompt Builder 组装上下文
   - 调 Ollama 生成审查结果
3. Comment Publisher 将结果发布为 MR discussion
4. 若同一 commit 反复触发：按幂等策略更新/跳过/追加

---

## 5. 详细分步实现计划（里程碑 + 交付物 + 验收标准）

### M0：项目初始化与运行条件（0.5–1 天）

**交付物**

- GitLab Runner 可用（docker 或 shell executor）
- CI Variables：`GITLAB_TOKEN`、`OLLAMA_HOST`、`OLLAMA_MODEL`、可选 `AI_REVIEW_ENABLE`

**验收标准**

- MR pipeline 能正常跑一个最简单 job（echo 环境变量，不打印敏感信息）

### M1：MVP（1–2 天）

**实现内容**

- `.gitlab-ci.yml` 增加 `ai_review` job（只在 MR pipeline 运行）
- Python 脚本
  - 拉取 MR changes（文件列表 + diff）
  - 生成基础 prompt（仓库信息 + 每个文件 diff）
  - 调用 Ollama 生成“总评 + 按文件问题”
  - 将 Markdown 以 discussion 发布到 MR
- 基础防护
  - diff 超长截断（如总字符 > 阈值则只取前 N 个文件/每文件前 N 行）
  - 失败处理（LLM 不可用时输出原因）

**验收标准**

- 任意 MR 更新后，MR 下出现一条 AI Review discussion
- 输出包含：总体风险、至少 3 类检查点（安全/边界/错误处理）
- 脚本不打印 token，不在仓库落地 secrets

### M2：稳定性与可控性增强（1–2 天）

**实现内容**

- 幂等去重：同一 MR 同一 commit SHA 不重复发（或更新同一 discussion）
- 文件过滤策略
  - 默认忽略：`*.lock`、`dist/`、`vendor/`、`package-lock.json` 等（可配置）
- 跳过开关
  - MR 描述/标题包含 `[skip ai review]` 跳过
  - CI 变量 `AI_REVIEW_ENABLE=false` 跳过
- 速率与超时
  - GitLab API/LLM 请求设置 timeout + 重试（指数退避）

**验收标准**

- 连续 push 3 次不会刷出 3 条重复评论（按规则只保留 1 条或只对应最新 commit）
- 大 MR 也能在可控时间内完成（例如 < 5 分钟，可配置）

### M3：质量提升（可选，1–3 天）

**实现内容**

- 多轮策略：先“逐文件审查”再“全局汇总”
- 引入静态分析结果（lint/test 报告）并让 AI 总结“最值得修”的点
- 输出结构标准化（便于后续做解析/统计）
  - 严重级别（Blocker/Major/Minor）
  - 影响范围（安全/性能/正确性/可维护性）
  - 建议修复步骤

**验收标准**

- 评论结构稳定、可读性强，并对常见问题（边界、错误处理、安全校验等）有较好命中

