#!/usr/bin/env bash
# 安装 claude-setup：复制钩子与流程文档到 ~/.claude/，不修改 settings.json 与 CLAUDE.md。
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.claude"
mkdir -p "$DEST/hooks"
cp "$SRC/hooks/expand_prompt.py" "$DEST/hooks/expand_prompt.py"
chmod 755 "$DEST/hooks/expand_prompt.py"
echo "已复制："
echo "  $DEST/hooks/expand_prompt.py"
echo
echo "还需手动两步："
echo "1) 把 $SRC/settings.hooks.snippet.json 的 hooks 内容合并进 $DEST/settings.json"
echo "2) 把 $SRC/CLAUDE.md.template 追加到 $DEST/CLAUDE.md 末尾"
