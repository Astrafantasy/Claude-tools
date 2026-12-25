#!/usr/bin/env python3
"""三级取网页小工具（只用 Python 标准库 + 本机 Google Chrome）。

级别 1：curl 走本机代理，抓静态网页 / 搜索结果（快）
级别 2：Chrome 无头模式（不出窗口），渲染 JS 页面、绕过脚本壳（慢）
级别 3：需要登录 / 验证码时只报告原因，不自动提交任何表单

用法：
  python3 tools/web.py search "查询词" [-n 8]
  python3 tools/web.py fetch URL [--max-chars 6000] [--screenshot PATH]
                             [--force-curl | --force-chrome]

环境变量：
  WEBFETCH_PROXY  代理地址，默认 http://127.0.0.1:7897；设为 none 表示不用代理

退出码：0 成功；2 被拦截/需要人工；1 参数或运行错误。
"""
import argparse
import base64
import html
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.parse
from html.parser import HTMLParser

DEFAULT_PROXY = "http://127.0.0.1:7897"
MAX_BYTES = 5 * 1024 * 1024
PROXY = os.environ.get("WEBFETCH_PROXY") or os.environ.get("HTTPS_PROXY") or DEFAULT_PROXY
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

BLOCK_RE = re.compile(
    r"(captcha|verify (you are|that you are) (a )?human|unusual traffic|"
    r"access denied|just a moment|checking your browser|人机验证|安全验证|"
    r"验证码|访问过于频繁|请开启\s*javascript)",
    re.I)


def proxy_ok(proxy):
    if not proxy or proxy.lower() == "none":
        return False
    p = urllib.parse.urlparse(proxy if "://" in proxy else "http://" + proxy)
    try:
        with socket.create_connection((p.hostname, p.port or 7897), timeout=1):
            return True
    except OSError:
        return False


def use_proxy():
    return proxy_ok(PROXY)


def base_curl_cmd(url, timeout=15):
    cmd = ["curl", "-sS", "-L", "--compressed", "--max-time", str(timeout),
           "--max-filesize", str(MAX_BYTES),
           "-A", UA, "-w", "\n__HTTP_STATUS__%{http_code}"]
    if use_proxy():
        cmd += ["-x", PROXY]
    else:
        cmd += ["--noproxy", "*"]
    return cmd + [url]


def run_curl(url, timeout=15):
    """返回 (status_code:int, body:str, err:str)。"""
    try:
        r = subprocess.run(base_curl_cmd(url, timeout), capture_output=True,
                           timeout=timeout + 5)
    except subprocess.TimeoutExpired:
        return 0, "", f"curl 超时（{timeout}s）"
    out = r.stdout.decode("utf-8", "replace")
    err = r.stderr.decode("utf-8", "replace").strip()
    m = re.search(r"\n__HTTP_STATUS__(\d+)\s*$", out)
    status = int(m.group(1)) if m else 0
    body = out[:m.start()] if m else out
    if status == 0 and not err:
        err = r.stderr.decode("utf-8", "replace").strip() or "无法连接"
    return status, body, err


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.title = ""
        self._in_title = False
        self._skip = 0
        self.description = ""

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self._skip += 1
        if tag == "meta":
            a = dict(attrs)
            if (a.get("name") or a.get("property") or "").lower() in (
                    "description", "og:description"):
                self.description = self.description or a.get("content", "")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return
        t = data.strip()
        if t:
            self.parts.append(t)

    def text(self):
        s = "\n".join(self.parts)
        s = re.sub(r"[ \t]+", " ", s)
        s = re.sub(r"\n{3,}", "\n\n", s)
        return s.strip()


def extract(html_text):
    p = _TextExtractor()
    try:
        p.feed(html_text)
    except Exception:
        pass
    return p.title.strip(), html.unescape(p.description).strip(), p.text()


def looks_blocked(status, title, text):
    if status in (401, 403, 407, 429, 451, 503):
        return True
    head = (title + "\n" + text[:3000])
    return bool(BLOCK_RE.search(head))


def chrome_dom(url, timeout=30, screenshot=None, wait_ms=5000):
    """无头 Chrome 渲染，返回 (dom:str, err:str)。"""
    if not os.path.exists(CHROME):
        return "", "未找到 Google Chrome"
    profile = tempfile.mkdtemp(prefix="webfetch-chrome-")
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--disable-extensions",
           "--no-first-run", "--no-default-browser-check", "--mute-audio",
           "--hide-scrollbars", "--user-data-dir=" + profile,
           "--window-size=1280,1600",
           "--virtual-time-budget=%d" % wait_ms]
    if use_proxy():
        cmd.append("--proxy-server=" + PROXY)
    else:
        cmd.append("--no-proxy-server")
    if screenshot:
        cmd.append("--screenshot=" + screenshot)
    cmd.append("--dump-dom" if not screenshot else url)
    if screenshot:
        pass
    cmd.append(url) if not screenshot else None
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        dom = r.stdout.decode("utf-8", "replace")
        # stdout 前面可能混入 Chrome 的日志行，只保留从 <html/<!DOCTYPE 开始的部分
        m = re.search(r"(?is)<!doctype|<html", dom)
        if m and m.start() > 0:
            dom = dom[m.start():]
        err = r.stderr.decode("utf-8", "replace")
        if r.returncode != 0 and not dom and err.strip():
            pass  # 下面统一整理错误
        if not dom:
            if not err.strip():
                err = "Chrome 无头未返回内容"
            return "", err.strip().splitlines()[-1][:300]
        if screenshot:
            cmd2 = [c for c in cmd if not c.startswith("--screenshot=") and c != url]
            cmd2 += ["--dump-dom", url]
            try:
                r2 = subprocess.run(cmd2, capture_output=True, timeout=timeout)
                dom = r2.stdout.decode("utf-8", "replace") or dom
            except subprocess.TimeoutExpired:
                pass
        return dom, err.strip()
    except subprocess.TimeoutExpired:
        return "", f"Chrome 无头超时（{timeout}s）"
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def fetch(url, max_chars=6000, screenshot=None, mode="auto"):
    """按三级流程取网页。返回 (exit_code, 输出文本)。"""
    if not re.match(r"^https?://", url):
        url = "https://" + url
    lines = []
    via = None
    title = text = ""
    status = 0
    if mode in ("auto", "curl"):
        status, body, err = run_curl(url)
        if status and body:
            title, desc, text = extract(body)
            if desc and desc not in text[:300]:
                text = desc + "\n" + text
            usable = len(text) >= 200 and not looks_blocked(status, title, text)
            if usable or mode == "curl":
                via = "curl"
        if mode == "curl":
            if not via:
                return 1, f"[失败] curl 未取到内容：status={status} {err}"
    if via is None:
        # 第 2 级：Chrome 无头
        if mode == "auto":
            lines.append("[第1级 curl 不足或被拦截，自动切第2级 Chrome 无头]")
        dom, cerr = chrome_dom(url, screenshot=screenshot)
        if dom:
            title, desc, text = extract(dom)
            if desc and desc not in text[:300]:
                text = desc + "\n" + text
            via = "chrome"
        else:
            lines.append(f"[失败] Chrome 无头也没取到：{cerr}")
            return 1, "\n".join(lines)
    if screenshot and via == "curl":
        chrome_dom(url, screenshot=screenshot)
    if looks_blocked(status if via == "curl" else 200, title, text):
        lines.append("[第3级] 页面疑似要求登录、验证码或拒绝访问，需要人工处理：")
        lines.append(f"URL: {url}")
        lines.append(f"标题: {title}")
        lines.append(text[:800])
        return 2, "\n".join(lines)
    lines.append(f"[via {via}] {title or '(无标题)'}")
    lines.append(f"URL: {url}")
    if screenshot:
        lines.append(f"截图: {screenshot}")
    lines.append("")
    if len(text) > max_chars:
        lines.append(text[:max_chars] + f"\n...[已截断，全文 {len(text)} 字，可用 --max-chars 调整]")
    else:
        lines.append(text or "(未提取到正文)")
    return 0, "\n".join(lines)


def decode_bing_link(href):
    m = re.search(r"[?&]u=a1([^&]+)", href)
    if m:
        s = m.group(1)
        s += "=" * (-len(s) % 4)
        try:
            return base64.urlsafe_b64decode(s).decode("utf-8", "replace")
        except Exception:
            pass
    return href


def search(query, n=8):
    url = "https://www.bing.com/search?q=" + urllib.parse.quote_plus(query) + "&setlang=zh-hans"
    status, body, err = run_curl(url, timeout=20)
    if not body or status != 200 or len(body) < 2000:
        # 试 cn.bing.com 直连兜底
        url2 = "https://cn.bing.com/search?q=" + urllib.parse.quote_plus(query)
        old = PROXY
        try:
            globals()["PROXY"] = "none"
            status, body, err = run_curl(url2, timeout=15)
        finally:
            globals()["PROXY"] = old
    if not body:
        return 1, f"[失败] 搜索无结果：status={status} {err}"
    items = re.findall(r'<li class="b_algo".*?(?=<li class="b_algo"|</ol>)', body, re.S)
    out = [f"搜索：{query}  （来源 bing，共 {len(items)} 条）", ""]
    k = 0
    for it in items:
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', it, re.S)
        if not m:
            continue
        href = html.unescape(m.group(1))
        title = re.sub(r"<[^>]+>", "", m.group(2))
        title = html.unescape(title).strip()
        sn = re.search(r'<p[^>]*>(.*?)</p>', it, re.S)
        snippet = re.sub(r"<[^>]+>", "", sn.group(1)) if sn else ""
        snippet = re.sub(r"\s+", " ", html.unescape(snippet)).strip()
        k += 1
        out.append(f"{k}. {title}")
        out.append(f"   {decode_bing_link(href)}")
        if snippet:
            out.append(f"   {snippet[:200]}")
        if k >= n:
            break
    if k == 0:
        return 2, "\n".join(out + ["(没解析出结果，可能是页面结构变了或被拦截)"])
    return 0, "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="三级取网页：curl -> Chrome 无头 -> 人工")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="用 Bing 搜索")
    s.add_argument("query")
    s.add_argument("-n", type=int, default=8)
    f = sub.add_parser("fetch", help="抓取网页正文")
    f.add_argument("url")
    f.add_argument("--max-chars", type=int, default=6000)
    f.add_argument("--screenshot", default=None)
    f.add_argument("--force-curl", action="store_true")
    f.add_argument("--force-chrome", action="store_true")
    a = ap.parse_args()
    if a.cmd == "search":
        code, text = search(a.query, a.n)
    else:
        mode = "curl" if a.force_curl else "chrome" if a.force_chrome else "auto"
        code, text = fetch(a.url, a.max_chars, a.screenshot, mode)
    print(text)
    sys.exit(code)


if __name__ == "__main__":
    main()
