# claude-setup

让 agent 更懂「口语化短提示」的一套通用配置：一个自动「需求展开」脚本 + 全局规则模板 + 脱敏流程文档。

纯本地运行，不联网、不调用模型、不改写你的原话。Claude Code 直接当 `UserPromptSubmit` 钩子用；Codex 及其他模型/工具可以用同一脚本的 stdin、命令行或 `--wrap` 模式。

## 内容

| 文件 | 说明 |
|---|---|
| `hooks/expand_prompt.py` | 核心脚本（多协议）：任务型消息自动注入「先展开理解再动手」规则；含「之前/上次/那个」等指代时，按关键词匹配检查点目录并附上相关文件提示（仅供参考）。可作 Claude Code `UserPromptSubmit` 钩子，也可被任何工具调用 |
| `settings.hooks.snippet.json` | 要合并进 `~/.claude/settings.json` 的钩子片段 |
| `CLAUDE.md.template` | 追加到 `~/.claude/CLAUDE.md` 的通用规则（展开理解、纠错沉淀、长耗时防循环、流程文档指针） |
| `hooks/checkpoint_guard.py` | `UserPromptSubmit` 钩子：当前会话上下文 ≥30 万 token 或超过 150 条消息时，注入一次简短提醒，建议写检查点并开新会话；纯本地、失败不阻塞 |
| `skills/handoff/SKILL.md` | `/handoff` 交接 skill：按模板写检查点并生成新会话开场提示 |
| `skills/README.md` | 说明：私有流程 skill 不随本公开仓库分发 |
| `templates/CHECKPOINT-TEMPLATE.md` | 检查点模板：目标与验收、批准范围、决定、已验证、失败、剩余、恢复命令、关联 |
| `tests/test_guard.py` | 检查点守护钩子的最小自测 |
| `install.sh` | 安装脚本：复制钩子与 skill，不动你的 settings 和 CLAUDE.md |

## 安装

```sh
git clone <仓库地址> claude-setup
cd claude-setup
./install.sh            # 复制 hook 到 ~/.claude/hooks/
```

然后手动两步（脚本只打印提示，不自动改你的配置）：

1. 把 `settings.hooks.snippet.json` 的内容合并进 `~/.claude/settings.json` 的 `hooks` 字段（已有 `SessionStart` 等其他钩子保留）。
2. 把 `CLAUDE.md.template` 追加到 `~/.claude/CLAUDE.md` 末尾。

## 工作原理

- 每条你发的消息先过 `expand_prompt.py`：
  - 闲聊/确认/纯截图/定时巡检 → 不注入，零影响；
  - 任务型 → 注入 `<prompt_expansion_protocol>`：对象、动作、约束与禁区、交付物、依据锚点五点展开，歧义分级（小歧义直接做，大歧义最多问 1-2 个带默认选项的问题），开头一行「我理解你要的是：…」。
- 消息含「之前/上次/那个/老格式」等指代时，额外附 `<related_checkpoints_hint>`：从检查点目录按关键词匹配 1-3 个可能相关的 md 路径，标注「仅供参考，需核实」。
- `checkpoint_guard.py` 在每个用户提示时读取当前会话日志尾部的最新用量，超过阈值只提醒一次，之后阈值上移 30 万 token；不调用任何外部服务。
- 不修改你的输入、不调用任何外部服务、无网络请求。

## 其他模型 / 工具怎么用

`expand_prompt.py` 会自动识别输入：Claude Code 的钩子 JSON（`prompt` 字段）、其他工具的 JSON（`prompt` / `message` / `text` / `user_prompt` / `content` 等字段，支持嵌套 `message.content` 和 content 块）、纯文本 stdin，或命令行参数。

输出格式（`--format`，也可用 `--json` / `--wrap` 简写）：

| 格式 | 输出 | 适用 |
|---|---|---|
| `text`（默认） | 仅注入的协议文本（非任务型消息输出为空） | Claude Code 钩子；任何把命令 stdout 当上下文注入的宿主 |
| `json` | `{"additionalContext": "..."}`（非任务型为空字符串） | 需要 JSON 的宿主/脚本 |
| `wrap` | 协议 + 原话拼成一条完整消息（非任务型原样输出） | 没有钩子机制的模型：粘贴到任意聊天窗口，或传给 CLI |

示例：

```sh
H=hooks/expand_prompt.py

# 1) 任何“提交前跑命令”的钩子，直接接 stdin 即可（JSON 或纯文本都行）
echo '{"prompt":"看一下管线现在怎么样"}' | python3 -I $H
printf '帮我看一下这个报错' | python3 -I $H

# 2) 需要 JSON 的宿主
python3 -I $H --json "看一下管线现在怎么样"
# -> {"additionalContext": "<prompt_expansion_protocol>..."}

# 3) 命令行 / 无钩子的模型：--wrap 把协议拼到消息前面
python3 -I $H --wrap "看一下管线现在怎么样"

# 4) Codex CLI（一次性执行）：把 wrap 结果作为提示词传给 codex
codex exec "$(python3 -I $H --wrap '看一下管线现在怎么样')"

# 5) 任意 CLI / 管道
printf '帮我看一下这个报错' | python3 -I $H --wrap | pbcopy   # 粘贴到聊天窗口
```

说明：

- **Codex CLI / Codex App 的交互界面没有「提交前」钩子**，没法像 Claude Code 那样每条消息自动注入。可以用上面的 `codex exec` 包装方式，或者把 `CLAUDE.md.template` 的内容放进 `~/.codex/AGENTS.md`（或项目里的 `AGENTS.md`），靠规则常驻生效。
- **Cursor / 其他支持命令钩子的工具**：如果钩子能通过 stdin 传消息文本或 JSON、并把 stdout 当上下文，直接指向本脚本即可（默认 `text` 格式）；若要 JSON 用 `--json`。
- 检查点路径用环境变量 `EXPAND_CHECKPOINT_DIR` / `EXPAND_INDEX_PATH` 指定，不设置时默认 `~/.claude/checkpoints`（不存在则跳过提示）。

## 可选：流程文档

流程思路（playbooks）放在单独的私有仓库，不随本仓库公开；需要时自行放到 `~/.claude/playbooks/`。

## 可选：指代检索的检查点目录

默认读 `~/.claude/checkpoints/*.md`（不存在则跳过提示）。如果你的记忆/检查点在别处：

```sh
export EXPAND_CHECKPOINT_DIR="$HOME/path/to/checkpoints"
export EXPAND_INDEX_PATH="$HOME/path/to/INDEX.md"
```

## 停用 / 卸载

- 临时停用：删掉 `~/.claude/settings.json` 里 `hooks.UserPromptSubmit` 那一段（规则仍在 CLAUDE.md 里）。
- 彻底卸载：删 `~/.claude/hooks/expand_prompt.py`、`~/.claude/playbooks/`，并移除 settings/CLAUDE.md 中对应片段。

## 隐私

本仓库不含任何个人路径、用户名、密钥、令牌、服务器地址、公司/客户名称或真实数据；请勿把 `~/.claude/settings.json`（可能含 API Key）提交进任何仓库。
