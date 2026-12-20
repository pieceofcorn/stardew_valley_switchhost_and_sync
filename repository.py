import json
import os
import re
import socket
import subprocess
import tempfile
from dataclasses import asdict, replace
from pathlib import Path

from saves import IGNORED, WORLD_ID, World, describe, is_link, safe_name, safe_world, utc_now, world_files
from transport import AuthenticationError, AppError, NetworkError, RemoteChanged, git_authorization, network_environment
from windows import NO_WINDOW


INDEX = ".stardew-sync.json"
SYNC_REF = "refs/stardew-sync/last-upload"
OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
CONNECTION_ERRORS = ("timed out", "timeout", "could not resolve", "failed to connect", "connection reset",
                     "connection refused", "recv failure", "send failure", "unexpected disconnect",
                     "empty reply", "proxy", "network is unreachable", "http 502", "http 503", "http 504",
                     "connection was aborted", "connection was reset", "early eof", "curl 92")


class GitError(AppError):
    pass


class Repository:
    def __init__(self, executable, path, network, report):
        if not executable:
            raise AppError("请先在设置中检测 Git 或安装 MinGit。")
        self.exe, self.path, self.network, self.report = executable, path, network, report
        self.git_dir = path / ".git"

    def git(self, *args, attach=True, proxy=None, token="", remote="", data=None, index=None, output=None):
        # Inherited Git environment variables can redirect commands or enable credential tracing.
        env = {key: value for key, value in network_environment(proxy).items()
               if not key.upper().startswith("GIT_") and key.upper() != "GCM_TRACE"}
        env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_OPTIONAL_LOCKS="0",
                   GIT_NO_REPLACE_OBJECTS="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   LC_ALL="C")
        options = {"core.hooksPath": os.devnull, "core.quotepath": "false", "core.fsmonitor": "false",
                   "credential.interactive": "never", "protocol.ext.allow": "never",
                   "fetch.recurseSubmodules": "false", "http.sslVerify": "true", "commit.gpgSign": "false",
                   "user.name": socket.gethostname(), "user.email": "stardew-save-sync@localhost"}
        hidden = [token] if token else []
        if proxy is not None:
            options.update({"http.proxy": proxy, "http.followRedirects": "false"})
            if self.network.git_openssl:
                import certifi
                options.update({"http.sslBackend": "openssl", "http.sslCAInfo": certifi.where()})
        if token:
            key, secret = git_authorization(token, remote)
            options.update({"credential.helper": "", "http.extraHeader": "", key: secret})
            hidden.append(secret)
        elif remote.startswith("https://github.com/"):
            # Explicitly use the system credential manager when no app-specific PAT was supplied.
            options["credential.helper"] = "manager"
        for number, (key, value) in enumerate(options.items()):
            env[f"GIT_CONFIG_KEY_{number}"] = key
            env[f"GIT_CONFIG_VALUE_{number}"] = value
        env["GIT_CONFIG_COUNT"] = str(len(options))
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        self.report(f"Git · {args[0]}")
        command = [str(self.exe)]
        if attach:
            command += [f"--git-dir={self.git_dir}", f"--work-tree={self.path}"]
        try:
            result = subprocess.run([*command, *map(str, args)], env=env, input=data,
                                    stdout=output if output is not None else subprocess.PIPE,
                                    stderr=subprocess.PIPE, creationflags=NO_WINDOW,
                                    timeout=90 if proxy is not None else 45)
        except subprocess.TimeoutExpired as error:
            error_type = NetworkError if proxy is not None else GitError
            raise error_type(f"Git {args[0]} 操作超时。") from error
        details = result.stderr.decode("utf-8", "replace").strip()
        if result.returncode and args[0] == "push" and result.stdout:
            # With --porcelain Git reports ref status (including stale leases) on stdout.
            details = "\n".join(part for part in (details, result.stdout.decode("utf-8", "replace").strip()) if part)
        for secret in hidden:
            details = details.replace(secret, "[已隐藏]")
        if result.returncode:
            lower = details.lower()
            if proxy is not None and "schannel" in lower and "sec_e_no_credentials" in lower:
                self.network.git_openssl = True
                raise NetworkError("Windows TLS 凭证不可用。Git 可通过 OpenSSL 重新连接。")
            if any(text in lower for text in ("non-fast-forward", "stale info", "fetch first",
                                               "failed to update ref", "cannot lock ref")):
                raise RemoteChanged("远端分支刚刚更新，已停止推送，请重新比较。")
            if any(text in lower for text in ("authentication", "could not read username", "repository not found",
                                               "permission to", "error: 401", "error: 403", "password from user",
                                               "access denied", "credential store", "access rights")):
                raise AuthenticationError("GitHub 凭证失效或缺少仓库权限。请在设置中检查 Token 和协作者邀请。")
            if proxy is not None and any(text in lower for text in CONNECTION_ERRORS):
                raise NetworkError(details or "GitHub 连接失败。")
            raise GitError(details or f"Git {args[0]} 失败（{result.returncode}）。")
        return result.stdout or b""

    def configure(self, remote, branch):
        self.validate_branch(branch)
        self.path.mkdir(parents=True, exist_ok=True)
        if not self.git_dir.exists():
            if any(self.path.iterdir()):
                raise AppError("仓库目录已有文件，请选择空目录或该远程仓库的 Git 副本。")
            self.git("init", "--template=", "--initial-branch", branch, self.path, attach=False)
        if not self.git_dir.is_dir() or is_link(self.git_dir):
            raise AppError("仓库目录必须包含独立的 .git 目录。")
        remotes = self.git("remote").decode().splitlines()
        if "origin" in remotes:
            current = self.git("config", "--local", "--get", "remote.origin.url").decode().strip()
            if current.casefold() != remote.casefold():
                raise AppError("此目录已绑定其他远程仓库。请选择新的空目录后再绑定。")
        else:
            self.git("remote", "add", "origin", remote)

    def validate_branch(self, branch):
        if not branch or branch.startswith("-") or branch in {"HEAD", "@"}:
            raise AppError("分支名称无效。")
        self.git("check-ref-format", "refs/heads/" + branch, attach=False)

    def remote_operation(self, args, token, remote, *, attach=True):
        if remote.startswith("https://github.com/"):
            return self.network.run(lambda proxy: self.git(*args, attach=attach, proxy=proxy,
                                                           token=token, remote=remote))
        # Local fixture repositories use the same Git protocol and require no network configuration.
        return self.git(*args, attach=attach)

    def test(self, remote, token):
        return self.remote_operation(("ls-remote", "--symref", remote, "HEAD"), token, remote, attach=False)

    def fetch(self, remote, branch, token):
        self.report("2/4 校验远端版本")
        self.configure(remote, branch)
        # Fetch a wildcard refspec so an empty remote also succeeds, and prune deleted refs.
        self.remote_operation(("fetch", "--prune", "--no-tags", "--no-recurse-submodules", remote,
                               "+refs/heads/*:refs/remotes/origin/*"), token, remote)
        ref = f"refs/remotes/origin/{branch}"
        output = self.git("for-each-ref", "--format=%(objectname) %(refname)", ref).decode().splitlines()
        for line in output:
            commit, found = line.split(" ", 1)
            if found == ref:
                return commit
        if self.git("for-each-ref", "--format=%(refname)", "refs/remotes/origin/").strip():
            raise AppError(f"远端没有分支 {branch}。请在仓库向导中选择正确的分支。")
        return ""

    def tree(self, commit, *paths, recursive=False):
        if not commit:
            return []
        args = ("-r",) if recursive else ()
        raw = self.git("ls-tree", "-z", *args, commit, "--", *paths)
        records = []
        for line in raw.split(b"\0"):
            if not line:
                continue
            header, name = line.split(b"\t", 1)
            mode, kind, oid = header.decode("ascii").split()
            records.append((name.decode("utf-8", "surrogateescape"), mode, kind, oid))
        return records

    def blob(self, oid):
        return self.git("cat-file", "blob", oid)

    def manifest(self, commit):
        record = self.tree(commit, INDEX)
        if record and record[0][1] in {"100644", "100755"}:
            try:
                raw = self.blob(record[0][3])
                value = json.loads(raw)
                if value.get("version") == 1 and isinstance(value.get("worlds"), dict):
                    return value["worlds"]
            except (ValueError, AttributeError):
                pass
        return {}

    def export(self, commit, world, destination):
        safe_world(world)
        records = self.tree(commit, world, recursive=True)
        if not records:
            raise AppError("此云端版本没有所选世界。")
        destination.mkdir()
        seen = {}
        for name, mode, kind, oid in records:
            parts = name.split("/")
            if len(parts) < 2 or parts[0] != world:
                raise AppError("远端存档目录结构无效。")
            if any(part.casefold() in IGNORED - {".git"} for part in parts[1:]):
                continue
            if mode not in {"100644", "100755"} or kind != "blob" or not all(map(safe_name, parts[1:])):
                raise AppError("远端存档含有链接或不安全的文件路径。")
            relative = parts[1:]
            for offset in range(1, len(relative) + 1):
                prefix = "/".join(relative[:offset])
                if seen.setdefault(prefix.casefold(), prefix) != prefix:
                    raise AppError("远端路径含有 Windows 无法区分的大小写重名。")
            target = destination.joinpath(*relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                self.git("cat-file", "blob", oid, output=stream)
        return describe(destination, world)

    def worlds(self, commit):
        manifest = self.manifest(commit)
        result = {}
        errors = []
        for name, _, kind, oid in self.tree(commit):
            if kind != "tree" or not WORLD_ID.fullmatch(name) or not safe_name(name):
                continue
            entry = manifest.get(name)
            if (isinstance(entry, dict) and entry.get("tree") == oid and
                    all(isinstance(entry.get(key), str) for key in ("farm", "farmer", "date", "changed", "host", "digest", "core")) and
                    all(isinstance(entry.get(key), int) and entry[key] >= 0 for key in ("minutes", "size")) and
                    all(SHA256.fullmatch(entry[key]) for key in ("digest", "core"))):
                result[name] = World(name, entry["farm"], entry["farmer"], entry["date"], entry["minutes"],
                                     entry["digest"], entry["core"], entry["changed"], entry["size"], entry["host"])
                continue
            try:
                with tempfile.TemporaryDirectory(prefix=".legacy-", dir=self.git_dir) as temp:
                    info = self.export(commit, name, Path(temp) / "world")
                    date = self.git("log", "-1", "--format=%cI", commit, "--", name).decode().strip()
                    result[name] = replace(info, changed=date)
            except (AppError, OSError) as error:
                errors.append(f"{name} · {error}")
        return result, errors

    def upload(self, head, remote, branch, token, source, info):
        if info.local_only:
            raise AppError("此存档是本地换主副本，上传已拦截，以保留云端房主。")
        world = safe_world(info.id)
        with tempfile.TemporaryDirectory(prefix=".upload-", dir=self.git_dir) as staging:
            index = Path(staging) / "index"
            self.git("read-tree", head or "--empty", index=index)
            changes = bytearray()
            for name, _, _, oid in self.tree(head, world, recursive=True):
                changes.extend(b"0 " + b"0" * len(oid) + b"\t" + name.encode("utf-8", "surrogateescape") + b"\0")
            for name, path in world_files(source):
                oid = self.git("hash-object", "-w", "--no-filters", "--", path).strip()
                changes.extend(b"100644 " + oid + b"\t" + f"{world}/{name}".encode() + b"\0")
            self.git("update-index", "-z", "--index-info", data=bytes(changes), index=index)
            first_tree = self.git("write-tree", index=index).decode().strip()
            world_tree = self.git("rev-parse", f"{first_tree}:{world}").decode().strip()
            manifest = self.manifest(head)
            manifest[world] = {**asdict(info), "tree": world_tree, "changed": utc_now(), "host": socket.gethostname()}
            changes = bytearray()
            payload = json.dumps({"version": 1, "worlds": manifest}, ensure_ascii=False, indent=2, sort_keys=True)
            self.index_blob(changes, INDEX, (payload + "\n").encode())
            ignores = self.tree(head, ".gitignore")
            current = self.blob(ignores[0][3]) if ignores and ignores[0][1] in {"100644", "100755"} else b""
            rules = b".DS_Store\nThumbs.db\ndesktop.ini\n"
            if rules not in current:
                self.index_blob(changes, ".gitignore", current.rstrip(b"\n") + (b"\n" if current else b"") + rules)
            self.git("update-index", "-z", "--index-info", data=bytes(changes), index=index)
            tree = self.git("write-tree", index=index).decode().strip()
            identity = socket.gethostname().replace("<", "").replace(">", "") or "Stardew Save Sync"
            title = " ".join(f"[同步上传] {info.farm} (农夫: {info.farmer}) - {info.date}".split())
            parent = ("-p", head) if head else ()
            commit = self.git("commit-tree", tree, *parent, "-m", title,
                              "-m", f"同步设备 {identity}", index=index).decode().strip()
            self.git("update-ref", SYNC_REF, commit)
        ref = f"refs/heads/{branch}"
        self.remote_operation(("push", "--porcelain", f"--force-with-lease={ref}:{head}", remote,
                               f"{commit}:{ref}"), token, remote)
        return commit

    def index_blob(self, changes, name, payload):
        oid = self.git("hash-object", "-w", "--stdin", data=payload).strip()
        changes.extend(b"100644 " + oid + b"\t" + name.encode() + b"\0")

    def history(self, head, world):
        if not head:
            return []
        data = self.git("log", "--format=%H%x00%aI%x00%an%x00%s", head, "--", safe_world(world))
        return [tuple(line.split("\0", 3)) for line in data.decode("utf-8", "replace").splitlines() if line]
