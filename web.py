#!/usr/bin/env python3
"""三级取网页小工具（只用 Python 标准库 + 本机浏览器 Chrome/Chromium/Edge）。

级别 1：curl 走代理，抓静态网页 / 搜索结果（快）
级别 2：浏览器无头模式（不出窗口），渲染 JS 页面、绕过脚本壳（慢）
级别 3：需要登录 / 验证码时只报告原因（并可自动截图），不自动提交任何表单

用法：
  python3 web.py search "查询词" [-n 8]
  python3 web.py fetch URL [--max-chars 6000] [--screenshot PATH]
                        [--download-dir DIR] [--force-curl | --force-chrome]
  python3 web.py info            # 显示当前代理、代理是否开启、使用的浏览器

代理解析顺序：
  1. 环境变量 WEBFETCH_PROXY（设为 none 表示强制不用代理）
  2. macOS 系统代理设置（scutil --proxy，自动跟随系统变化）
  3. 环境变量 HTTPS_PROXY / HTTP_PROXY
  4. 默认 http://127.0.0.1:7897
  端口探测不通时本次不走代理。

PDF：自动下载到 --download-dir（默认 ~/Downloads/webfetch），不解析正文。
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
import time
import urllib.parse
from html.parser import HTMLParser

DEFAULT_PROXY = "http://127.0.0.1:7897"
MAX_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 100 * 1024 * 1024
DEFAULT_DL_DIR = os.path.expanduser("~/Downloads/webfetch")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

CHROME_CANDIDATES = [
    os.environ.get("CHROME_BIN"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
]

BLOCK_RE = re.compile(
    r"(captcha|verify (you are|that you are) (a )?human|unusual traffic|"
    r"access denied|just a moment|checking your browser|attention required|"
    r"人机验证|安全验证|验证码|访问过于频繁|您的访问出现异常|请开启\s*javascript)",
    re.I)
LOGIN_RE = re.compile(
    r"(登录后(查看|继续|才能|可见)|请先?登录|请登录|扫码登录|账号登录|"
    r"sign in to continue|log ?in to continue|you must be logged in)",
    re.I)


def detect_system_proxy():
    """读取 macOS 系统代理；返回 http://host:port 或 None。"""
    if sys.platform != "darwin" or not shutil.which("scutil"):
        return None
    try:
        out = subprocess.run(["scutil", "--proxy"], capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:
        return None

    def field(name):
        m = re.search(rf"{name}\s*:\s*(\S+)", out)
        return m.group(1) if m else None

    for enable, host, port in (("HTTPSEnable", "HTTPSProxy", "HTTPSPort"),
                               ("HTTPEnable", "HTTPProxy", "HTTPPort")):
        if field(enable) == "1" and field(host) and field(port):
            return f"http://{field(host)}:{field(port)}"
    return None


def resolve_proxy():
    env = os.environ.get("WEBFETCH_PROXY")
    if env:
        return env
    sysp = detect_system_proxy()
    if sysp:
        return sysp
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        v = os.environ.get(k)
        if v:
            return v
    return DEFAULT_PROXY


def find_chrome():
    for c in CHROME_CANDIDATES:
        if c and os.path.exists(c):
            return c
    return None


def parse_proxy(proxy):
    if not proxy or proxy.lower() == "none":
        return None
    p = urllib.parse.urlparse(proxy if "://" in proxy else "http://" + proxy)
    if not p.hostname or not p.port:
        return None
    return p


def proxy_ok(proxy):
    p = parse_proxy(proxy)
    if not p:
        return False
    try:
        with socket.create_connection((p.hostname, p.port), timeout=1):
            return True
    except OSError:
        return False


PROXY = resolve_proxy()
PROXY_UP = proxy_ok(PROXY)


def proxy_source():
    if os.environ.get("WEBFETCH_PROXY"):
        return "WEBFETCH_PROXY"
    if detect_system_proxy():
        return "系统代理(scutil)"
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        if os.environ.get(k):
            return k
    return "默认值"


def is_local_host(url):
    h = (urllib.parse.urlparse(url).hostname or "").lower()
    return h in ("localhost", "127.0.0.1", "::1") or h.endswith(".local")


def base_curl_cmd(url, timeout=15, direct=False, max_bytes=None, output=None):
    cmd = ["curl", "-sS", "-L", "--compressed", "--max-time", str(timeout),
           "--max-filesize", str(max_bytes or MAX_BYTES), "-A", UA]
    if output:
        cmd += ["-o", output, "-w", "%{http_code}"]
    else:
        cmd += ["-w", "\n__HTTP_STATUS__%{http_code}__CT__%{content_type}"]
    if PROXY_UP and not direct and not is_local_host(url):
        cmd += ["-x", PROXY]
    else:
        cmd += ["--noproxy", "*"]
    return cmd + [url]


def run_curl(url, timeout=15, direct=False):
    """返回 (status_code:int, body:str, err:str, content_type:str)。"""
    try:
        r = subprocess.run(base_curl_cmd(url, timeout, direct), capture_output=True,
                           timeout=timeout + 5)
    except subprocess.TimeoutExpired:
        return 0, "", f"curl 超时（{timeout}s）", ""
    out = r.stdout.decode("utf-8", "replace")
    err = r.stderr.decode("utf-8", "replace").strip()
    m = re.search(r"\n__HTTP_STATUS__(\d+)(?:__CT__(.*))?$", out, re.S)
    status = int(m.group(1)) if m else 0
    ctype = (m.group(2) or "").strip().lower() if m else ""
    body = out[:m.start()] if m else out
    if status == 0 and not err:
        err = "无法连接"
    return status, body, err, ctype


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


def looks_blocked(status, title, text, raw_html=""):
    if status in (401, 403, 407, 429, 451, 503):
        return True
    head = title + "\n" + text[:3000]
    if BLOCK_RE.search(head) or LOGIN_RE.search(head):
        return True
    if raw_html and re.search(
            r"(cf-chl-|challenge-platform|g-recaptcha|h-captcha|geetest|"
            r"cf-turnstile|__cf_chl)", raw_html[:200000], re.I):
        return True
    return False


def chrome_dom(url, timeout=30, screenshot=None, wait_ms=5000):
    """无头浏览器渲染，返回 (dom:str, err:str)。不出窗口、不改用户浏览器配置。"""
    chrome = find_chrome()
    if not chrome:
        return "", "未找到 Chrome/Chromium/Edge（可用环境变量 CHROME_BIN 指定）"
    profile = tempfile.mkdtemp(prefix="webfetch-chrome-")
    base = [chrome, "--headless=new", "--disable-gpu", "--disable-extensions",
            "--no-first-run", "--no-default-browser-check", "--mute-audio",
            "--hide-scrollbars", "--user-data-dir=" + profile,
            "--window-size=1280,1600", "--virtual-time-budget=%d" % wait_ms]
    if PROXY_UP and not is_local_host(url):
        base.append("--proxy-server=" + PROXY)
    else:
        base.append("--no-proxy-server")
    try:
        if screenshot:
            try:
                subprocess.run(base + ["--screenshot=" + screenshot, url],
                               capture_output=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
        try:
            r = subprocess.run(base + ["--dump-dom", url],
                               capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return "", f"Chrome 无头超时（{timeout}s）"
        dom = r.stdout.decode("utf-8", "replace")
        m = re.search(r"(?is)<!doctype|<html", dom)
        if m and m.start() > 0:
            dom = dom[m.start():]
        if not dom:
            return "", "Chrome 无头未返回内容（可能被拦截或网络不通）"
        return dom, ""
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def _unique_path(path):
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(f"{root}-{i}{ext}"):
        i += 1
    return f"{root}-{i}{ext}"


def download_pdf(url, save_dir=None):
    """下载 PDF 到下载目录。返回 (exit_code, 输出文本)。"""
    save_dir = os.path.expanduser(save_dir or DEFAULT_DL_DIR)
    os.makedirs(save_dir, exist_ok=True)
    name = os.path.basename(urllib.parse.urlparse(url).path) or "download.pdf"
    name = re.sub(r"[^\w.\-]+", "_", name)
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    dest = _unique_path(os.path.join(save_dir, name))
    try:
        r = subprocess.run(base_curl_cmd(url, timeout=120, max_bytes=MAX_PDF_BYTES,
                                         output=dest),
                           capture_output=True, timeout=130)
        status = int((r.stdout.decode().strip() or "0")[-3:]) if r.stdout.strip() else 0
        err = r.stderr.decode("utf-8", "replace").strip()
    except subprocess.TimeoutExpired:
        return 1, "[失败] PDF 下载超时（120s）"
    if status != 200 or not os.path.exists(dest):
        if os.path.exists(dest) and os.path.getsize(dest) == 0:
            os.remove(dest)  # 本次下载产生空文件，清掉
        return 1, f"[失败] PDF 下载失败：status={status} {err}"
    with open(dest, "rb") as fh:
        head = fh.read(5)
    if head != b"%PDF-":
        os.remove(dest)  # 不是 PDF，清掉本次产生的错误文件
        return 2, f"[第3级] 链接返回的不是 PDF（可能需要登录或验证码）：{url}"
    size = os.path.getsize(dest)
    return 0, (f"[PDF 已下载] {dest}\n大小：{size / 1024:.0f} KB\n"
               f"提示：web.py 不解析 PDF 正文，可用 Read 工具读取该文件；"
               f"如需改存放位置请加 --download-dir。")


def fetch(url, max_chars=6000, screenshot=None, mode="auto", download_dir=None):
    """按三级流程取网页。返回 (exit_code, 输出文本)。"""
    if not re.match(r"^https?://", url):
        url = "https://" + url
    if re.search(r"\.pdf(?:[?#]|$)", url, re.I) and mode != "chrome":
        return download_pdf(url, download_dir)
    lines = []
    via = None
    title = text = ""
    status = 0
    ctype = ""
    ctime = 15 if PROXY_UP else 8
    if mode in ("auto", "curl"):
        status, body, err, ctype = run_curl(url, timeout=ctime)
        if "pdf" in ctype and mode != "curl":
            return download_pdf(url, download_dir)
        if status and body:
            title, desc, text = extract(body)
            if desc and desc not in text[:300]:
                text = desc + "\n" + text
            usable = len(text) >= 200 and not looks_blocked(status, title, text, body)
            if usable or mode == "curl":
                via = "curl"
        if mode == "curl":
            if not via:
                return 1, f"[失败] curl 未取到内容：status={status} {err}"
    if via is None:
        # 第 2 级：无头浏览器
        if mode == "auto":
            lines.append("[第1级 curl 不足或被拦截，自动切第2级 Chrome 无头]")
        dom, cerr = chrome_dom(url, timeout=30 if PROXY_UP else 15,
                               screenshot=screenshot)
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
        shot = screenshot
        if not shot and find_chrome():
            os.makedirs(DEFAULT_DL_DIR, exist_ok=True)
            shot = os.path.join(DEFAULT_DL_DIR,
                                time.strftime("blocked-%Y%m%d-%H%M%S.png"))
            chrome_dom(url, timeout=20 if PROXY_UP else 10, screenshot=shot)
        lines.append("[第3级] 页面疑似要求登录、验证码或拒绝访问，需要人工处理：")
        lines.append(f"URL: {url}")
        lines.append(f"标题: {title}")
        if shot and os.path.exists(shot):
            lines.append(f"截图: {shot}")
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
    status, body, err, _ = run_curl(url, timeout=20)
    if not body or status != 200 or len(body) < 2000:
        # 试 cn.bing.com 直连兜底
        url2 = "https://cn.bing.com/search?q=" + urllib.parse.quote_plus(query)
        status, body, err, _ = run_curl(url2, timeout=15, direct=True)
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


def info():
    chrome = find_chrome()
    out = [
        f"代理：{PROXY}（来源：{proxy_source()}）",
        f"代理端口：{'已开启' if PROXY_UP else '未开启 / 不可用，本次不走代理'}",
        f"浏览器：{chrome or '未找到（可设 CHROME_BIN）'}",
        f"下载目录：{DEFAULT_DL_DIR}",
    ]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="三级取网页：curl -> Chrome 无头 -> 人工")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info", help="显示代理和浏览器状态")
    s = sub.add_parser("search", help="用 Bing 搜索")
    s.add_argument("query")
    s.add_argument("-n", type=int, default=8)
    f = sub.add_parser("fetch", help="抓取网页正文（PDF 自动下载）")
    f.add_argument("url")
    f.add_argument("--max-chars", type=int, default=6000)
    f.add_argument("--screenshot", default=None)
    f.add_argument("--download-dir", default=None)
    f.add_argument("--force-curl", action="store_true")
    f.add_argument("--force-chrome", action="store_true")
    a = ap.parse_args()
    if a.cmd == "info":
        print(info())
        return sys.exit(0)
    if a.cmd == "search":
        if not PROXY_UP:
            print("[提示] 代理未开启，本次直接连接（境外搜索结果可能失败）", file=sys.stderr)
        code, text = search(a.query, a.n)
    else:
        if not PROXY_UP:
            print("[提示] 代理未开启，本次直接连接（境外站点可能失败）", file=sys.stderr)
        mode = "curl" if a.force_curl else "chrome" if a.force_chrome else "auto"
        code, text = fetch(a.url, a.max_chars, a.screenshot, mode, a.download_dir)
    print(text)
    sys.exit(code)


if __name__ == "__main__":
    main()
