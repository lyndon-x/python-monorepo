# @lyndon/python-monorepo

提交一句目标后，Agent 询问模型、调用工具，并把步骤和结果写入 `data/runs.db`。

## 🚀 快速开始

需要已安装 [uv](https://docs.astral.sh/uv/) 和 Make。Python 版本由 `.python-version` 固定为 3.14，成员包要求 `>=3.13`。

```bash
cp .env.example .env
make sync
make serve
```

服务地址是 `http://127.0.0.1:8000`，接口文档在 `/docs`。

```bash
curl -sS -X POST http://127.0.0.1:8000/runs \
  -H 'Content-Type: application/json' \
  -d '{"goal":"计算 12 * 3"}'
```

返回里的 `status` 先是 `queued`。再用返回的 `id` 查询：

```bash
curl -sS http://127.0.0.1:8000/runs/<id>
```

完成后 `result` 为 `36`，`steps` 依次是模型选中的工具、工具输出和最终结果。空白或超过 2000 字的 `goal` 返回 422。

## 🛠️ 使用

| 方法 | 路径 | 作用 |
| ---- | ---- | ---- |
| `GET` | `/` | 返回服务名、文档地址和当前模型名 |
| `GET` | `/health` | 循环在跑时返回 200，停止后返回 503 |
| `GET` | `/tools` | 列出可用工具 |
| `POST` | `/runs` | 提交 `{ "goal": "..." }`，成功返回 202 |
| `GET` | `/runs` | 按提交顺序列出任务 |
| `GET` | `/runs/{id}` | 查看一条任务的步骤和结果 |

一次任务的顺序：

1. `POST /runs` 写入任务并发出 `run.submitted`
2. `AgentLoop` 询问模型：调用工具，或给出最终回答
3. 工具结果或失败写入步骤，再交回模型，直到结束或超过 8 步。规则模型无法从失败恢复时，任务记为 `failed`
4. 任务状态从 `queued` 到 `running`，再进入 `completed` 或 `failed`

服务重启后仍能查到已写入的任务；未完成的 queued 任务会继续跑。同一任务重复投递不会覆盖已有结果。

## ⚙️ 配置

配置写在 `.env`，字段与 `.env.example` 一致。`make serve` 和 `uv run --package web_service serve` 都会读取这份文件。已经设置的环境变量保持原值。

| 变量 | 作用 |
| ---- | ---- |
| `UV_PUBLISH_USERNAME` / `UV_PUBLISH_PASSWORD` | 发布 `shared`、`agents` 时使用 |
| `RUNS_DB_PATH` | 任务库路径，默认 `data/runs.db` |
| `OPENAI_API_KEY` | 为空时使用本地规则模型 `RuleModel` |
| `OPENAI_BASE_URL` | OpenAI 兼容接口地址，默认 `https://api.openai.com/v1` |
| `OPENAI_MODEL` | 对话模型名，默认 `gpt-4o-mini` |

`RuleModel` 按目标里的关键词选工具：

| 工具 | 何时选用 | 作用 |
| ---- | -------- | ---- |
| `current_time` | 目标含「几点」「时间」「now」「current time」 | 返回当前 UTC 时间 |
| `word_count` | 目标含「字数」「字符数」「word count」「统计」 | 有引号时统计引号内文本，否则统计整段目标；含空白按词数，否则按字数 |
| `calculate` | 目标含「计算」「calculate」，或本身是算式 | 计算 `+ - * / % **` 和括号 |
| `echo` | 以上都不命中 | 原样返回目标文本 |

「现在几点，并统计「hello world」的字数」会先取时间，再统计字数。填入 `OPENAI_API_KEY` 后改用 `ChatModel`，由兼容接口决定下一步。

## 🐞 调试

先执行 `make sync`，确认存在 `.venv/bin/python`。用 Cursor 或 VS Code 打开仓库根目录，安装 Python、Ruff 和 Prettier 扩展。工作区会使用 `.venv` 解释器。保存时自动格式化：Python 用 ruff，JSON、JSONC 和 Markdown 用 Prettier。在源码行号旁打断点，打开「运行和调试」，选择配置后启动：

| 配置 | 作用 |
| ---- | ---- |
| `web_service` | 以调试方式启动 HTTP 服务，监听 `http://127.0.0.1:8000` |
| `pytest: 当前文件` | 调试当前打开的测试文件 |
| `pytest: 全部` | 调试全部测试 |

调试 `web_service` 时，可在 `apps/web_service/src/web_service/app.py` 的请求处理函数，或 `packages/agents/src/agents/loop.py`、`packages/agents/src/agents/model.py` 里打断点，再向 `POST /runs` 提交任务。

## ⌨️ 命令

在仓库根目录执行 `make` 可列出全部目标。

| 命令 | 作用 |
| ---- | ---- |
| `make sync` | 安装全部 workspace 成员和开发依赖 |
| `make lock` | 更新全仓共用的 `uv.lock` |
| `make lint` | 用 ruff 检查代码 |
| `make format` | 用 ruff 格式化代码 |
| `make format-check` | 检查代码是否已按 ruff 格式化 |
| `make typecheck` | 用 pyright 和 basedpyright 做严格类型检查 |
| `make test` | 运行全部成员的测试 |
| `make check` | 先 lint、格式和类型检查，再测试 |
| `make serve` | 启动 web_service，监听 `http://127.0.0.1:8000` |
| `make build` | 构建 `shared` 和 `agents` 的 sdist 和 wheel |
| `make publish` | 把 `shared` 和 `agents` 发布到云效私人 PyPI |
| `make clean` | 删除字节码和工具缓存 |

也可以直接用 uv：

```bash
uv sync --all-packages
uv run --all-packages pytest
uv run --package web_service serve
```

## 📂 目录结构

```
.
├── apps/
│   └── web_service/    HTTP 服务，提交任务并查询步骤和结果
├── packages/
│   ├── shared/         任务、步骤、事件总线和 SQLite 存储
│   └── agents/         模型、工具和 AgentLoop
├── pyproject.toml      workspace 根配置
├── uv.lock             全仓共用锁文件
├── Makefile            常用命令入口
├── .env.example        发布、存储和模型配置样例
├── .python-version     固定为 3.14
└── .vscode/
    ├── launch.json     Cursor / VS Code 调试配置
    └── settings.json   Python 解释器、测试，以及 Python / JSON / Markdown 格式化
```

根项目是虚拟 workspace（`package = false`），成员匹配 `packages/*` 与 `apps/*`。依赖方向是 `web_service` → `agents` → `shared`。运行后生成的 `data/` 不进入版本控制。

## 🚢 发布

库包是 `shared` 和 `agents`，当前版本分别是 `0.2.1` 和 `0.3.0`。`web_service` 是应用，不发布。私人仓库地址配在根 `pyproject.toml` 的 `packages-pypi`。在 `.env` 填入发布用户名和密码后执行：

```bash
make publish
```

`.env` 和 `.pypirc` 不会进入版本控制。

## 📄 开源协议

[MIT](./LICENSE) © Lyndon
