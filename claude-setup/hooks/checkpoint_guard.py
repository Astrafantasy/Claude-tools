#!/usr/bin/env python3
"""UserPromptSubmit hook: remind to write a checkpoint and rotate sessions
when the current session has grown large.

Pure local, no LLM, no network. Fails silently (exit 0) on any error so it
never blocks a prompt.

Trigger: latest assistant usage context >= CONTEXT_LIMIT tokens, or prompt
count since last reminder >= PROMPT_INTERVAL. After a reminder, the threshold
is raised by CONTEXT_LIMIT and re-armed after PROMPT_INTERVAL prompts.

Usage as Claude Code hook: JSON on stdin with session_id / transcript_path.
CLI for tests: checkpoint_guard.py --transcript FILE --session ID [--state FILE]
"""
import argparse
import json
import os
import sys

CONTEXT_LIMIT = 300_000
TURN_WARN = 150
PROMPT_INTERVAL = 30
TAIL_BYTES = 400_000
STATE_PATH = os.path.expanduser('~/.claude/state/checkpoint_guard.json')

REMINDER = (
    "[检查点提醒] 本会话上下文已较大（约 {k} 万 token / {n} 条消息）。"
    "建议先用 handoff skill 写检查点，再开新会话继续，避免上下文过长导致变慢和遗漏。"
    "未到阶段节点可忽略。"
)


def load_state(path):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def latest_usage(path):
    """Return (context_tokens, assistant_count_in_tail) or (0, 0)."""
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            f.seek(max(0, size - TAIL_BYTES))
            chunk = f.read().decode('utf-8', errors='ignore')
    except Exception:
        return 0, 0
    ctx = 0
    seen = 0
    for line in reversed(chunk.splitlines()):
        if not line.strip().startswith('{'):
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get('type') != 'assistant':
            continue
        seen += 1
        msg = d.get('message')
        u = msg.get('usage') if isinstance(msg, dict) else None
        if isinstance(u, dict):
            ctx = (u.get('input_tokens') or 0) + (u.get('cache_creation_input_tokens') or 0) \
                + (u.get('cache_read_input_tokens') or 0)
            break
    return ctx, seen


def evaluate(session_id, transcript, state, context_limit=CONTEXT_LIMIT):
    """Return (reminder_text_or_empty, new_state_entry)."""
    ctx, _ = latest_usage(transcript) if transcript else (0, 0)
    entry = state.get(session_id) or {}
    prompts = int(entry.get('prompts', 0)) + 1
    armed_at = int(entry.get('armed_at', context_limit))
    if ctx >= armed_at or prompts >= TURN_WARN:
        entry = {'prompts': 0, 'armed_at': max(armed_at, ctx) + context_limit}
        return REMINDER.format(k=ctx // 10000, n=prompts), entry
    entry['prompts'] = prompts
    entry['armed_at'] = armed_at
    return '', entry


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--transcript')
    ap.add_argument('--session')
    ap.add_argument('--state', default=STATE_PATH)
    a = ap.parse_args()
    session_id = a.session
    transcript = a.transcript
    if not session_id and not transcript:
        try:
            data = json.load(sys.stdin)
            session_id = data.get('session_id') or data.get('sessionId')
            transcript = data.get('transcript_path') or data.get('transcriptPath')
        except Exception:
            return
    if not session_id:
        session_id = os.path.basename(transcript or '') or 'unknown'
    state = load_state(a.state)
    text, entry = evaluate(session_id, transcript, state)
    if text:
        state[session_id] = entry
        # keep state small
        if len(state) > 300:
            state = dict(list(state.items())[-200:])
        save_state(a.state, state)
        print(text)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
