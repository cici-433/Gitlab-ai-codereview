# GitLab MR 自动 AI Code Review（GLM-4.7 / 火山方舟）实现说明

本文档说明如何在 GitLab 中实现：当 Merge Request（MR）创建/更新时，自动调用火山方舟 GLM-4.7 进行代码审查，并将审查结论回写到 MR 评论（Discussion）中。

---

## 1. 整体方案概述

- **触发方式**：GitLab CI（MR Pipeline）
- **审查数据来源**：GitLab API 获取 MR changes/diff
- **LLM**：火山方舟 `chat/completions` 接口（模型：`glm-4-7-251222`）
- **回写方式**：GitLab API 创建 MR discussion
- **去重策略**：在评论正文写入 commit 标识（marker），同一 commit 只发布一次
- **失败策略**：CI 任务允许失败（`allow_failure: true`），不阻断流水线和合并

---

## 2. 仓库文件与配置

### 2.1 CI 配置文件

- 文件路径：`.gitlab-ci.yml`
- 当前内容参考：[.gitlab-ci.yml](file:///Users/chenxunlin/GitlabWebhook/.gitlab-ci.yml)

关键点：

- 仅在 `CI_MERGE_REQUEST_IID` 存在时运行（MR pipeline）
- 使用 `python:3.11-slim` 镜像运行脚本
- 通过 CI Variables 控制模型与审查上限
- 运行命令：`python3 ai_review.py`

### 2.2 审查脚本

- 建议路径：仓库根目录 `ai_review.py`
- 你本地示例脚本可参考：[ai_review.py（示例）](file:///Users/chenxunlin/GitlabWebhook/scripts/ai_review.py)

脚本主要做四件事：

1. 读取 GitLab CI 环境变量，定位当前项目与 MR
2. 调用 GitLab API 拉取 MR diff
3. 调用火山方舟 GLM-4.7 输出审查结论（中文 Markdown）
4. 调用 GitLab API 将结果发布到 MR discussion

---

## 3. 必需的 CI/CD Variables

在 GitLab 项目中配置：Settings → CI/CD → Variables

### 3.1 必需变量

- `GITLAB_TOKEN`
  - 用途：调用 GitLab API（读取 MR changes、创建 MR discussion）
  - 建议：使用 Project Access Token 或 bot 用户 token
  - 权限建议：至少具备读 API 与创建评论能力（实际名称取决于你的 GitLab 配置）
- `ARK_API_KEY`
  - 用途：调用火山方舟接口
  - 建议：Masked（隐藏），不要写进仓库

### 3.2 推荐变量（已在 `.gitlab-ci.yml` 设置默认值，可按需覆盖）

- `ARK_CHAT_COMPLETIONS_URL`：默认 `https://ark.cn-beijing.volces.com/api/v3/chat/completions`
- `ARK_MODEL`：默认 `glm-4-7-251222`
- `AI_REVIEW_ENABLE`：默认 `true`（置为 `false` 可关闭）
- `AI_REVIEW_SKIP_MARKER`：默认 `[skip ai review]`（MR 标题/描述包含该字符串则跳过）
- `AI_REVIEW_MAX_FILES`：最大审查文件数（默认 30）
- `AI_REVIEW_MAX_TOTAL_CHARS`：所有 diff 总字符上限（默认 120000）
- `AI_REVIEW_MAX_FILE_CHARS`：单文件 diff 字符上限（默认 8000）

---

## 4. Runner（macOS）启动方式

你使用的是 GitLab CI，需要有可用 Runner 才能执行 job。

### 4.1 推荐：Docker executor（macOS + Docker Desktop）

前提：

- macOS 安装并启动 Docker Desktop
- 终端可用：`docker version` / `docker info`

Runner 配置建议（创建 Project Runner 时）：

- 勾选 **Run untagged jobs**（因为 CI job 未配置 tags）
- 不勾选 **Protected**（避免 MR 分支无法使用 runner）
- 不要设置 tags（或确保 CI job 的 tags 与 runner 一致）

常见现象与解释：

- MR Pipeline 显示 `pending/stuck`：没有 runner 接单（runner 未 online / 标签不匹配）
- Runner 日志显示 `Cannot connect to the Docker daemon`：Docker Desktop 未运行或 runner 进程无法访问 docker.sock

---

## 5. 工作流程（端到端）

1. 开发者创建/更新 MR（push 提交）
2. GitLab 触发 MR pipeline，运行 `ai_code_review` job
3. `ai_review.py` 执行：
   - 读取 `CI_PROJECT_ID` / `CI_MERGE_REQUEST_IID` / `CI_API_V4_URL`
   - 调 GitLab API 拉取 MR changes/diff
   - 根据 `AI_REVIEW_*` 限制进行过滤与截断
   - 调火山方舟 `chat/completions`（`Authorization: Bearer $ARK_API_KEY`）
   - 生成中文 Markdown 结果
   - 调 GitLab API 创建 MR discussion 评论
4. MR Discussions 中出现 “AI Code Review” 评论（同一 commit 只发一次）

---

## 6. 输出格式（中文 Markdown）

脚本会要求模型使用中文输出，并按以下结构组织：

1. 总体结论（简短）
2. 问题清单（按文件分组；每条包含严重级别：阻断/严重/一般）
3. 修复建议（可操作，尽量给出具体改法或示例）

---

## 7. 常见问题排查（FAQ）

### 7.1 Pipeline 一直 pending/stuck

- 原因：没有可用 runner
- 处理：
  - 确认 Runner online（Settings → CI/CD → Runners）
  - 勾选 Run untagged jobs 或调整 tags 匹配

### 7.2 Runner 报错：Cannot connect to the Docker daemon

- 原因：Docker Desktop 未运行，或 runner 无法访问 Docker daemon
- 处理：
  - 打开 Docker Desktop
  - 终端确认 `docker info` 正常
  - 重启 runner 后重试 job

### 7.3 Job 报错：ai_review.py 找不到

- 原因：CI 中执行路径与仓库文件不一致
- 处理：
  - 确认仓库根目录存在 `ai_review.py`
  - 或按实际路径修改 `.gitlab-ci.yml` 的 `script`

### 7.4 方舟接口 401/403

- 原因：`ARK_API_KEY` 无效/不可见，或权限/配额问题
- 处理：
  - 确认变量已配置且对当前 pipeline 可见
  - 轮换 key 后重新配置

### 7.5 GitLab API 403/404

- 原因：`GITLAB_TOKEN` 权限不足或 token 作用域不对
- 处理：
  - 提升 token 权限（至少能读取 MR changes 与创建 discussion）
  - 使用 Project Access Token 或 bot token

---

## 8. 安全建议

- 不要在聊天/issue/仓库里明文粘贴 `ARK_API_KEY` / `GITLAB_TOKEN`
- 变量使用 Masked（隐藏）并控制访问范围
- 一旦泄露，立即作废/轮换 key
- 脚本输出日志避免打印敏感变量值

