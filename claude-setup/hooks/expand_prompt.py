#!/usr/bin/env python3
"""Inject an 'expand-before-act' protocol only for task-like prompts, plus
(for anaphoric prompts) a hint list of possibly related memory checkpoints.
Never rewrites user's words. Pure local, no LLM.

Works as:
  * Claude Code UserPromptSubmit hook (JSON on stdin -> protocol text on stdout)
  * generic filter: JSON {prompt|message|text|user_prompt|...} or raw text on stdin
  * CLI:  expand_prompt.py --prompt "..." [--format text|json|wrap]
          --json  same as --format json  ({"additionalContext": "..."})
          --wrap  same as --format wrap  (protocol + original message, for hosts
                  without hooks: paste into any chat or pipe into any CLI)
"""
import sys, json, re, os, glob, argparse

CHAT = re.compile(r'^(好|好的|好滴|嗯|哦|ok|okay|行|可以|是的|对|不|不用|继续|嗯嗯|中文|英文|1|2|3|是|否|[?？.。!！]+|谢谢)[\s。.!！]*$', re.I)
BARE = re.compile(r'^(好|嗯|行|可以|ok)[，,\s]*(的|吧)?[，,\s]*(部署吧|发布吧|推吧|发吧|传吧|开始吧?|继续吧?|执行吧?|做吧?|改吧?|弄吧?|搞吧?|跑吧?|上吧?|来吧?|测试吧?|看一下|看看|查一下|改一下|弄一下|搞一下|修一下|试一下|做一下|继续|开始|然后呢?)[\s。.!！?？]*$', re.I)
APPROVE = re.compile(r'^(部署吧|发吧|传吧|推吧|上吧|开始吧?|执行吧?|做吧?|改吧?|跑吧?|继续|下一步|接着做|就这样|没问题|可以|确认|同意)[\s。.!！]*$')
TASK_HINT = re.compile(r'(看|查|帮|给|做|改|加|删|跑|部署|测|修|弄|搞|找|传|拷|导|写|生成|整理|优化|同步|核对|确认|分析|排查|反馈|要不|能不能|是不是|为什么|怎么|什么|哪里|多少|哪个|啥|卡|报错|失败|没显示|不稳|救|问题|bug|error|一下)')
PROBLEM = re.compile(r'(卡了|报错|失败|没显示|不稳|问题|不行|没了|异常|红了|挂了|不对|怎么|为啥|为什么|怎么办)')
SKIP_PREFIX = ('MES 定时巡检', 'This session is being continued', '[Request interrupted')
ANAPHORA = re.compile(r'(之前|上次|上回|那次|那个|这套|这套流程|老格式|老规矩|跟之前|照之前|以前|刚才|昨天|前天|上次那个|原来的|旧的)')

CHECKPOINT_DIR = os.environ.get("EXPAND_CHECKPOINT_DIR") or os.path.expanduser("~/.claude/checkpoints")
STOP = set('之前 上次 那个 这个 这套 一下 看看 我们 你们 可以 怎么 什么 为什么 是不是 能不能 帮我 给我 现在 那个 上次 老格式 老规矩 流程 处理 任务 数据 情况 看看 一下 需要 还有 就是 不是 没有 已经 什么 怎么样 按照 一个 这个 一下 那些 这些'.split())
STOP_CH = {'之前','上次','那个','这个','这套','一下','看看','我们','可以','怎么','什么','为什么','是不是','能不能','帮我','给我','现在','老格式','老规矩','流程','处理','任务','数据','情况','需要','还有','就是','不是','没有','已经','怎么样','按照','一个','那些','这些','以前','刚才','昨天','原来','原来','旧的','那次','上回'}

def is_task(p: str) -> bool:
    p = p.strip()
    if not p or p.startswith('/') or p.startswith('#'): return False
    if any(p.startswith(s) for s in SKIP_PREFIX): return False
    if CHAT.match(p) or BARE.match(p) or APPROVE.match(p): return False
    core = re.sub(r'@pasted-\S+', '', p)
    core = re.sub(r'\[图片\]|\[Image[^\]]*\]|\[[^\]]*\]', '', core).strip()
    if not core: return False
    if len(core) <= 5: return False
    return bool(TASK_HINT.search(core)) or bool(PROBLEM.search(core)) or len(core) >= 12

def tokens(p: str):
    out = set()
    for m in re.findall(r'[A-Za-z][A-Za-z0-9_-]{1,}|[0-9]{2,}', p):
        out.add(m.lower())
    for seg in re.findall(r'[\u4e00-\u9fff]{2,}', p):
        for i in range(len(seg) - 1):
            bg = seg[i:i+2]
            if bg not in STOP_CH: out.add(bg)
    return out

INDEX_PATH = os.environ.get("EXPAND_INDEX_PATH") or os.path.join(os.path.dirname(CHECKPOINT_DIR), "INDEX.md")

def related_checkpoints(p: str, limit: int = 3):
    toks = tokens(p)
    if not toks: return []
    scores = {}
    titles = {}
    for path in glob.glob(os.path.join(CHECKPOINT_DIR, '*.md')):
        try:
            head = ''.join(open(path, errors='ignore').readlines()[:60])
        except Exception:
            continue
        name = os.path.basename(path)
        text = (name + ' ' + head).lower()
        sc = sum(1 for t in toks if t in text)
        if sc:
            scores[path] = sc
            for line in head.splitlines():
                if line.startswith('# '):
                    titles[path] = line[2:].strip()[:60]; break
    # INDEX.md 行里往往有更丰富的描述和关键词
    try:
        for line in open(INDEX_PATH, errors='ignore'):
            m = re.search(r'checkpoints/([\w.-]+\.md)', line)
            if not m: continue
            path = os.path.join(CHECKPOINT_DIR, m.group(1))
            if not os.path.exists(path): continue
            ll = line.lower()
            sc = sum(1 for t in toks if t in ll)
            if sc >= 2:
                scores[path] = scores.get(path, 0) + sc
                if path not in titles:
                    titles[path] = line.strip()[:80]
    except Exception:
        pass
    scored = [(sc, path, titles.get(path, '')) for path, sc in scores.items() if sc >= 3]
    scored.sort(key=lambda x: -x[0])
    return scored[:limit]

PROTOCOL = """<prompt_expansion_protocol>
用户这条消息是任务型提示，可能口语化或有指代。动手前先在心里完成下面几步，不要输出分析过程：
1. 展开成五点：对象（谁/哪个页面/哪个文件/哪台机器）、动作、约束与禁区、交付物（表/清单/结论/文件路径）、依据与锚点（"之前/那个"具体指哪次会话或哪份文件）。
2. 指代能自己查就自己查（记忆索引、检查点、历史会话、当前仓库），查到就带依据；查不到才问。
3. 歧义分级：不影响结果的小歧义，按最合理理解直接做；会改动数据、服务器、外部对象或导致返工的大歧义，最多问 1-2 个带默认选项的问题。
4. 开头用一行写明"我理解你要的是：…"，只写你实际采用的假设，不新增用户没说过的约束。
5. 严守既有规则：改代码/改数据/部署前先给方案并经用户同意；不因展开而放宽。
6. 能直接执行的任务就直接执行，不要因为展开而停下来反问。
</prompt_expansion_protocol>"""

PROMPT_KEYS = ("prompt", "user_prompt", "userPrompt", "message", "text", "content", "input", "query")

def extract_prompt(raw: str) -> str:
    """Accept Claude Code hook JSON, other tools' JSON, or plain text."""
    s = raw.strip()
    if not s:
        return ""
    try:
        data = json.loads(s)
    except Exception:
        return raw.rstrip("\n")
    if isinstance(data, dict):
        for k in PROMPT_KEYS:
            v = data.get(k)
            if isinstance(v, str):
                return v
            if isinstance(v, dict):  # e.g. {"message": {"role": "user", "content": "..."}}
                for kk in ("content", "text", "prompt"):
                    vv = v.get(kk)
                    if isinstance(vv, str):
                        return vv
                    if isinstance(vv, list):  # content blocks: [{"type":"text","text":"..."}]
                        txt = "".join(b.get("text", "") for b in vv if isinstance(b, dict))
                        if txt:
                            return txt
            if isinstance(v, list):
                txt = "".join(b.get("text", "") for b in v if isinstance(b, dict))
                if txt:
                    return txt
        return ""
    if isinstance(data, str):
        return data
    return raw.rstrip("\n")

def build_context(p: str) -> str:
    if not is_task(p):
        return ""
    parts = [PROTOCOL]
    if ANAPHORA.search(p):
        rel = related_checkpoints(p)
        if rel:
            lines = ["<related_checkpoints_hint>",
                     "消息里有指代词，以下是本地记忆里可能相关的检查点（仅按关键词匹配，仅供参考，需核实后再引用）："]
            for score, path, title in rel:
                lines.append(f"- {path} — {title}")
            lines.append("</related_checkpoints_hint>")
            parts.append("\n".join(lines))
    return "\n".join(parts)

def main():
    ap = argparse.ArgumentParser(description="expand-before-act prompt injector")
    ap.add_argument("--prompt", help="prompt text (use '-' to read from stdin)")
    ap.add_argument("prompt_pos", nargs="?", help="prompt text as a positional argument (same as --prompt)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--json", action="store_const", dest="fmt", const="json",
                   help='output {"additionalContext": "..."} instead of plain text')
    g.add_argument("--wrap", action="store_const", dest="fmt", const="wrap",
                   help="output protocol + original prompt (for hosts without hooks)")
    ap.add_argument("--format", choices=("text", "json", "wrap"), default="text")
    a = ap.parse_args()

    fmt = a.fmt or a.format
    if a.prompt is not None and a.prompt != "-":
        p = a.prompt
    elif a.prompt_pos is not None:
        p = a.prompt_pos
    else:
        p = extract_prompt(sys.stdin.read())

    ctx = build_context(p)
    if fmt == "json":
        print(json.dumps({"additionalContext": ctx}, ensure_ascii=False))
    elif fmt == "wrap":
        if ctx:
            print(ctx)
            print()
        print(p, end="" if p.endswith("\n") else "\n")
    else:
        if ctx:
            print(ctx)
    sys.exit(0)

if __name__ == "__main__":
    main()
