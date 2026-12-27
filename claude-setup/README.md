# claude-setup

让 Claude Code 更懂「口语化短提示」的一套通用配置：一个自动「需求展开」钩子 + 全局规则模板 + 脱敏流程文档。

纯本地运行，不联网、不调用模型、不改写你的原话。

## 内容

| 文件 | 说明 |
|---|---|
| `hooks/expand_prompt.py` | `UserPromptSubmit` 钩子：任务型消息自动注入「先展开理解再动手」规则；含「之前/上次/那个」等指代时，按关键词匹配检查点目录并附上相关文件提示（仅供参考） |
| `settings.hooks.snippet.json` | 要合并进 `~/.claude/settings.json` 的钩子片段 |
| `CLAUDE.md.template` | 追加到 `~/.claude/CLAUDE.md` 的通用规则（展开理解、纠错沉淀、长耗时防循环、流程文档指针） |
| `install.sh` | 安装脚本：复制钩子，不动你的 settings 和 CLAUDE.md |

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
- 不修改你的输入、不调用任何外部服务、无网络请求。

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
