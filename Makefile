.DEFAULT_GOAL := help

.PHONY: help sync lock lint format format-check typecheck test check serve build publish clean

help: ## 列出可用目标
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

sync: ## 安装全部 workspace 成员和开发依赖
	uv sync --all-packages

lock: ## 更新全仓共用的 uv.lock
	uv lock

lint: ## 用 ruff 检查代码
	uv run ruff check .

format: ## 用 ruff 格式化代码
	uv run ruff format .

format-check: ## 检查代码是否已按 ruff 格式化
	uv run ruff format --check .

typecheck: ## 用 pyright 和 basedpyright 做严格类型检查
	uv run --with pyright pyright
	uv run --with basedpyright basedpyright --level warning

test: ## 运行全部成员的测试
	uv run --all-packages pytest

check: lint format-check typecheck test ## 先 lint、格式和类型检查，再测试

serve: ## 启动 web-service，监听 http://127.0.0.1:8000
	@set -a; [ ! -f .env ] || . ./.env; set +a; uv run --package web-service serve

build: ## 构建 shared 和 agents 的 sdist 和 wheel
	rm -rf dist
	uv build --package shared --no-sources
	uv build --package agents --no-sources

publish: build ## 发布 shared 和 agents 到私人 PyPI，凭证从 .env 读取
	@test -f .env || (echo "缺少 .env，按 .env.example 写入 UV_PUBLISH_USERNAME 和 UV_PUBLISH_PASSWORD" && exit 1)
	set -a; . ./.env; set +a; uv publish --index packages-pypi --no-attestations dist/*

clean: ## 删除字节码和工具缓存
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .pytest_cache -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .ruff_cache -exec rm -rf {} + 2>/dev/null || true
	find . -name '*.pyc' -delete 2>/dev/null || true
	rm -f .coverage
