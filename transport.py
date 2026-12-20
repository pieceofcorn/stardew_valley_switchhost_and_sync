import base64
import concurrent.futures
import hashlib
import json
import os
import platform
import re
import shutil
import ssl
import stat
import subprocess
import tempfile
import time
import winreg
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from windows import NO_WINDOW


class AppError(RuntimeError):
    pass


class NetworkError(AppError):
    pass


class AuthenticationError(AppError):
    pass


class RemoteChanged(AppError):
    pass


def github_remote(value):
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)/?", value.strip(), re.I)
    if not match:
        raise AppError("请输入 GitHub 的仓库 HTTPS 地址，例如 https://github.com/用户名/仓库名。")
    owner, name = match.groups()
    name = name.removesuffix(".git")
    if name in {"", ".", ".."}:
        raise AppError("仓库名无效。")
    return f"https://github.com/{owner}/{name}.git"


def registry(path, key, hive=winreg.HKEY_CURRENT_USER):
    try:
        with winreg.OpenKey(hive, path) as handle:
            return winreg.QueryValueEx(handle, key)[0]
    except OSError:
        return None


def git_executable(root):
    candidates = [shutil.which("git.exe")]
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        path = registry(r"SOFTWARE\GitForWindows", "InstallPath", hive)
        if path:
            candidates.append(Path(path) / "cmd/git.exe")
    for env in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(env):
            path = Path(os.environ[env])
            candidates.append(path / ("Programs/Git/cmd/git.exe" if env == "LOCALAPPDATA" else "Git/cmd/git.exe"))
    candidates.append(root / "MinGit/cmd/git.exe")
    for candidate in dict.fromkeys(str(p) for p in candidates if p):
        if not Path(candidate).is_file():
            continue
        try:
            result = subprocess.run([candidate, "--version"], creationflags=NO_WINDOW,
                                    capture_output=True, timeout=4)
            if result.returncode == 0 and result.stdout.startswith(b"git version "):
                return Path(candidate)
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def network_environment(proxy):
    proxies = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    env = {key: value for key, value in os.environ.items() if key.lower() not in proxies}
    if proxy:
        env.update(HTTP_PROXY=proxy, HTTPS_PROXY=proxy)
    return env


def https(url, proxy, *, method="GET", headers=None, auth=None, payload=None, destination=None, timeout=8):
    import httpx

    def require_tls(request):
        if request.url.scheme != "https":
            raise NetworkError("连接或下载地址必须使用 HTTPS。")

    limits = httpx.Timeout(timeout, connect=min(timeout, 8))
    try:
        with httpx.Client(proxy=proxy or None, verify=ssl.create_default_context(), trust_env=False,
                          timeout=limits, follow_redirects=destination is not None,
                          event_hooks={"request": [require_tls]}) as client:
            with client.stream(method, url, headers=headers, auth=auth, json=payload) as response:
                status = response.status_code
                if status in {502, 503, 504}:
                    raise NetworkError(f"GitHub 暂时不可用（HTTP {status}）。")
                if destination and status == 200:
                    with destination.open("wb") as stream:
                        for chunk in response.iter_bytes():
                            stream.write(chunk)
                    return status, b""
                return status, response.read()
    except httpx.RequestError as error:
        raise NetworkError(f"HTTPS 请求失败 · {error}") from error


def valid_proxy(configured):
    try:
        parsed = urlsplit(configured)
        if (parsed.scheme in {"http", "https", "socks5", "socks5h"} and parsed.hostname and
                not parsed.username and not parsed.password and not parsed.query and not parsed.fragment):
            return configured
    except ValueError:
        pass
    return ""


def system_proxy():
    path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    if not registry(path, "ProxyEnable"):
        return ""
    configured = registry(path, "ProxyServer") or ""
    if "=" in configured:
        settings = dict(part.split("=", 1) for part in configured.split(";") if "=" in part)
        configured = settings.get("https") or settings.get("http") or ""
        if not configured and settings.get("socks"):
            configured = "socks5h://" + settings["socks"]
    if configured and "://" not in configured:
        configured = "http://" + configured
    return valid_proxy(configured)


class Network:
    ports = (7890, 7897, 10808, 10809, 1080)

    def __init__(self, settings, report):
        self.settings, self.report = settings, report
        self.proxy = None
        self.latency = None
        self.git_openssl = False

    def probe(self, proxy):
        start = time.monotonic()
        try:
            status, _ = https("https://github.com/", proxy, method="HEAD", timeout=4)
        except NetworkError:
            return None
        return round((time.monotonic() - start) * 1000) if 200 <= status < 400 else None

    def detect(self):
        self.report("1/4 检测 GitHub 连接")
        mode = self.settings["proxy_mode"]
        if mode == "direct":
            groups = [[""]]
        elif mode == "manual":
            groups = [self.candidates((self.settings["proxy_port"],))]
        else:
            locked = system_proxy()
            inherited = valid_proxy(os.environ.get("HTTPS_PROXY") or os.environ.get("ALL_PROXY") or "")
            candidates = self.candidates(self.ports) + ([inherited] if inherited else []) + [""]
            groups = ([[locked]] if locked else []) + [list(dict.fromkeys(candidates))]
        for candidates in groups:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(candidates)) as executor:
                results = list(executor.map(self.probe, candidates))
            for proxy, ms in zip(candidates, results):
                if ms is not None:
                    self.proxy, self.latency = proxy, ms
                    self.report(f"GitHub · {proxy or '直连'} · {ms} ms")
                    return proxy
        self.proxy = self.latency = None
        raise NetworkError("当前网络模式下无法连接 github.com。")

    @staticmethod
    def candidates(ports):
        return [f"{protocol}://127.0.0.1:{port}" for port in ports for protocol in ("http", "socks5h")]

    def run(self, operation):
        attempts = 2 if self.settings["reconnect"] else 1
        for attempt in range(attempts):
            try:
                proxy = self.detect() if self.proxy is None else self.proxy
                return operation(proxy)
            except NetworkError:
                self.proxy = self.latency = None
                if attempt + 1 == attempts:
                    raise
                self.report("连接异常，正在重新检测并重试")

    def github(self, path, token, payload=None):
        if not re.fullmatch(r"[A-Za-z0-9_]+", token):
            raise AuthenticationError("请输入有效的 GitHub Personal Access Token。")

        def request(proxy):
            status, body = https("https://api.github.com" + path, proxy, method="GET" if payload is None else "POST",
                                 headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"},
                                 payload=payload, timeout=12)
            if status in {401, 403, 404}:
                raise AuthenticationError("仓库不可访问。请检查 Token、仓库链接及协作者邀请。")
            if not 200 <= status < 300:
                raise AppError(f"GitHub API 返回 HTTP {status}。")
            return json.loads(body)

        # Creating a repo is a single POST. A lost response can be resolved with a read-only check.
        if payload is not None:
            return request(self.detect() if self.proxy is None else self.proxy)
        return self.run(request)


def install_mingit(root, network):
    existing = git_executable(root)
    if existing:
        return existing
    destination = root / "MinGit"
    if destination.exists():
        raise AppError(f"MinGit 目录中没有可用的 Git。请检查目录 {destination} 后重试。")
    architecture = {"AMD64": "64-bit", "ARM64": "arm64", "X86": "32-bit"}.get(platform.machine().upper())
    if not architecture:
        raise AppError("当前 Windows 架构没有对应的 MinGit 包。")
    with tempfile.TemporaryDirectory(prefix=".mingit-", dir=root) as staging:
        staged = Path(staging)
        endpoint = "https://api.github.com/repos/git-for-windows/git/releases/latest"
        status, body = network.run(lambda proxy: https(endpoint, proxy, timeout=15))
        if status != 200:
            raise AppError(f"Git for Windows 发行版信息读取失败（HTTP {status}）。")
        release = json.loads(body)
        pattern = rf"MinGit-[\d.]+-{architecture}\.zip"
        asset = next((item for item in release.get("assets", []) if re.fullmatch(pattern, item["name"])), None)
        if not asset or not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""):
            raise AppError("官方发行版未提供带 SHA-256 校验值的适配包。")
        archive = staged / "mingit.zip"
        url = asset["browser_download_url"]
        if not url.startswith("https://github.com/git-for-windows/git/releases/download/"):
            raise AppError("MinGit 下载地址不在官方发行页。")
        network.report("正在下载并校验 MinGit")
        status, _ = network.run(lambda proxy: https(url, proxy, destination=archive, timeout=180))
        if status != 200:
            raise AppError(f"MinGit 下载失败（HTTP {status}）。")
        with archive.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != asset["digest"][7:]:
                raise AppError("MinGit 压缩包校验失败。")
        extracted = staged / "files"
        with zipfile.ZipFile(archive) as package:
            for member in package.infolist():
                target = (extracted / member.filename).resolve()
                if not target.is_relative_to(extracted.resolve()) or stat.S_ISLNK(member.external_attr >> 16):
                    raise AppError("MinGit 压缩包含有无效路径。")
            package.extractall(extracted)
        git = extracted / "cmd/git.exe"
        result = subprocess.run([git, "--version"], capture_output=True, creationflags=NO_WINDOW, timeout=8)
        if result.returncode or not result.stdout.startswith(b"git version "):
            raise AppError("下载的 MinGit 无法启动。")
        extracted.rename(destination)
    return destination / "cmd/git.exe"


def git_authorization(token, remote):
    encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return f"http.{remote}.extraHeader", "Authorization: Basic " + encoded
