import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from host_switcher import read_role, switch_host
from repository import OBJECT_ID, Repository
from saves import (DEFAULTS, Backups, FilesBusy, copy_world, describe, paths, read_json, require_game_closed,
                   restore_world, safe_world, scan, write_json)
from transport import AppError, AuthenticationError, Network, RemoteChanged, github_remote, https
from windows import credentials, game_running


@dataclass(frozen=True)
class Review:
    world: str
    local: object
    cloud: object
    head: str
    reason: str
    allow_upload: bool = True


class Service:
    def __init__(self, root, report):
        self.root, self.report = root, report
        self.config = root / "settings.json"
        self.settings = {**DEFAULTS, **read_json(self.config, {})}
        self.network = Network(self.settings, report)
        self.git = None
        self.credential_store = credentials
        self.process_running = game_running

    @property
    def backups(self):
        return Backups(self.root, self.settings["limit"])

    def update(self, **changes):
        values = {**self.settings, **changes}
        paths(self.root, values)
        if not 1 <= values["limit"] <= 100 or not 1 <= values["proxy_port"] <= 65535:
            raise AppError("备份上限或代理端口超出允许范围。")
        if {"proxy_mode", "proxy_port", "reconnect"} & changes.keys():
            self.network.proxy = self.network.latency = None
        write_json(self.config, values)
        self.settings.update(values)

    def selection(self):
        remote, branch = self.settings["remote"], self.settings["branch"]
        if not remote:
            raise AppError("请先打开设置并运行仓库连接向导。")
        game, location = paths(self.root, self.settings)
        repository = Repository(self.git, location, self.network, self.report)
        token = self.credential_store(remote) if remote.startswith("https://github.com/") else ""
        return game, repository, remote, branch, token

    def baselines(self, world):
        game, _ = paths(self.root, self.settings)
        key = "\n".join((self.settings["remote"].casefold(), self.settings["branch"], str(game).casefold(), world))
        return key, self.settings["baselines"].get(key, {})

    def remember(self, world, digest, head, *, remote_digest=None, local_only=False):
        key, _ = self.baselines(world)
        baselines = dict(self.settings["baselines"])
        baselines[key] = {"digest": digest, "commit": head, "remote_digest": remote_digest or digest,
                          "local_only": local_only}
        self.update(baselines=baselines)

    def local_only(self, world, local):
        return bool(local and (local.local_only or self.baselines(world)[1].get("local_only")))

    def catalog(self, include_cloud=True):
        game, _ = paths(self.root, self.settings)
        local, errors = scan(game)
        cloud, head = {}, ""
        if include_cloud and self.settings["remote"] and self.git:
            _, repository, remote, branch, token = self.selection()
            head = repository.fetch(remote, branch, token)
            cloud, cloud_errors = repository.worlds(head)
            errors.extend(cloud_errors)
        return local, cloud, head, errors

    def validate_location(self, game):
        if not game.is_dir():
            raise AppError("找不到 Saves 目录。请先创建游戏角色，或选择已有的存档目录。")
        with tempfile.TemporaryFile(dir=game):
            pass

    def check_remote(self, remote, token):
        remote = github_remote(remote)
        _, location = paths(self.root, self.settings)
        repository = Repository(self.git, location, self.network, self.report)
        token = token or self.credential_store(remote)
        refs = repository.test(remote, token).decode("utf-8", "replace")
        branch = next((line.split("\t", 1)[0][len("ref: refs/heads/"):]
                       for line in refs.splitlines() if line.startswith("ref: refs/heads/")), "main")
        permission = "Git 读取成功 · 写入权限待确认"
        if token:
            slug = remote.removeprefix("https://github.com/").removesuffix(".git")
            metadata = self.network.github(f"/repos/{slug}", token)
            branch = metadata.get("default_branch") or branch
            if metadata.get("permissions", {}).get("push") is False:
                raise AuthenticationError("此 GitHub 账号没有仓库写入权限。")
            # Request the Git write-service advertisement without sending a pack or changing refs.
            request = remote + "/info/refs?service=git-receive-pack"
            status, advertisement = self.network.run(lambda proxy: https(request, proxy, auth=("x-access-token", token)))
            if status != 200 or b"# service=git-receive-pack" not in advertisement:
                raise AuthenticationError("GitHub 未授权此 Token 写入。请启用 Contents 读写权限。")
            permission = "Git 读取与写入服务鉴权通过"
        return remote, branch, permission

    def bind(self, remote, branch, token, *, tested=False, destination=None):
        if not tested:
            remote, _, _ = self.check_remote(remote, token)
        path_settings = self.settings if destination is None else {**self.settings, "repository": destination}
        _, location = paths(self.root, path_settings)
        repository = Repository(self.git, location, self.network, self.report)
        branch = branch.strip()
        repository.fetch(remote, branch, token or self.credential_store(remote))
        if token:
            self.credential_store(remote, token)
        self.update(remote=remote, branch=branch, repository=path_settings["repository"])

    def create_remote(self, name, token):
        if not token:
            raise AuthenticationError("创建私有仓库需要具有仓库创建权限的 Token。")
        remote = self.network.github("/user/repos", token, {"name": name, "private": True, "auto_init": False})
        return remote["clone_url"]

    def change_repository(self, new, migrate):
        candidate = {**self.settings, "repository": str(new)}
        _, destination = paths(self.root, candidate)
        _, old = paths(self.root, self.settings)
        if old == destination:
            return
        if old.is_relative_to(destination) or destination.is_relative_to(old):
            raise AppError("新旧仓库目录不能互相包含。")
        if migrate and (old / ".git").is_dir():
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
                raise AppError("迁移目标必须为空目录。")
            with tempfile.TemporaryDirectory(prefix=".stardew-migrate-", dir=destination.parent) as stage:
                copied = Path(stage) / "repository"
                shutil.copytree(old, copied, symlinks=True)
                if destination.exists():
                    destination.rmdir()
                copied.rename(destination)
        elif self.settings["remote"]:
            _, repository, remote, branch, token = self.selection()
            Repository(repository.exe, destination, self.network, self.report).fetch(remote, branch, token)
        self.update(repository=str(new))

    def compare(self, world, local, cloud):
        baseline = self.baselines(world)[1]
        previous_local = baseline.get("digest")
        previous_cloud = baseline.get("remote_digest", previous_local)
        if local and cloud and local.digest == cloud.digest:
            return "equal"
        if not local:
            return "download" if cloud else "missing"
        private = self.local_only(world, local)
        if not cloud:
            return "local_only" if private else ("conflict" if previous_local else "upload")
        if previous_cloud == cloud.digest:
            if previous_local == local.digest:
                return "equal"
            return "local_only" if private else "upload"
        if previous_local == local.digest:
            return "download"
        return "conflict"

    def sync(self, world, direction="smart", decision=None):
        safe_world(world)
        guard = self.settings["guard"]
        force_upload = direction == "upload"
        if direction == "upload" and guard and self.process_running():
            return "wait"
        if direction == "download":
            require_game_closed(guard)
        game, repo, remote, branch, token = self.selection()
        head = repo.fetch(remote, branch, token)
        target = game / world
        local = describe(target, world) if target.exists() else None
        worlds, errors = repo.worlds(head)
        if any(error.startswith(world + " · ") for error in errors):
            raise AppError("此云端存档无法校验，请检查仓库或选择历史版本。")
        cloud = worlds.get(world)
        status = self.compare(world, local, cloud)
        private = self.local_only(world, local)
        if force_upload and private:
            raise AppError("此存档是本地换主副本，上传已拦截，以保留云端房主。")
        if status == "equal" and (direction != "download" or local.digest == cloud.digest or self.settings["host_switch"]):
            self.remember(world, local.digest, head, remote_digest=cloud.digest,
                          local_only=local.local_only or (private and local.digest != cloud.digest))
            return ("本地换主副本与云端进度已对齐，无需同步。" if local.digest != cloud.digest else
                    "双端存档内容一致，无需同步。")
        if status == "missing":
            raise AppError("未找到有效存档，请检查 Saves 路径或选择其他世界。")
        if decision and (decision.head != head or
                         (decision.local.digest if decision.local else "") != (local.digest if local else "")):
            return Review(world, local, cloud, head, "本地或云端已出现新进度，请重新确认。", not private)
        if direction == "smart":
            if status == "conflict":
                reason = ("本地换主副本和云端都有新进度。可取消并保留本地，或先备份本地再下载云端。" if private else
                          "两端进度不同，需要确认保留哪一端。")
                return Review(world, local, cloud, head, reason, not private)
            if status == "local_only":
                return "本地换主副本有未同步进度，已留在本机。"
            direction = status
        if direction == "upload":
            if not local:
                raise AppError("此世界在本机没有完整存档。")
            if guard and self.process_running():
                return "wait"
            if not decision and (status in {"download", "conflict"} or
                                 (force_upload and self.baselines(world)[1].get("commit") not in {None, head})):
                return Review(world, local, cloud, head, "云端有新版本，请确认保留哪一端。")
            self.report("3/4 准备并上传所选存档")
            with tempfile.TemporaryDirectory(prefix=".stardew-upload-", dir=repo.git_dir) as stage:
                snapshot = Path(stage) / "world"
                try:
                    copy_world(target, snapshot, released=guard)
                except FilesBusy:
                    return "wait"
                copy = describe(snapshot, world)
                if guard and self.process_running():
                    return "wait"
                if copy.digest != local.digest or copy.digest != describe(target, world).digest:
                    return "wait"
                try:
                    commit = repo.upload(head, remote, branch, token, snapshot, copy)
                except RemoteChanged:
                    new_head = repo.fetch(remote, branch, token)
                    return Review(world, local, repo.worlds(new_head)[0].get(world), new_head,
                                  "队友刚刚推送了新版本，请重新比较。")
            self.remember(world, copy.digest, commit)
            return f"4/4 上传完成 · {copy.farm} · {commit[:7]}"
        if not cloud:
            raise AppError("云端没有此世界的当前版本。可在本地保留当前存档。")
        self.report("3/4 校验存档并备份本地版本")
        result = self.download(game, repo, world, head, "云端下载前自动备份", expected=local.digest if local else "",
                               fingerprint=cloud.digest)
        self.remember(world, result.digest, head, remote_digest=cloud.digest, local_only=result.local_only)
        return f"4/4 下载完成 · {result.farm}"

    def host_preparation(self, world):
        if not self.settings["host_switch"]:
            return None

        def prepare(payload, local):
            role = read_role(local / world)
            name = switch_host(payload, world, role.player_id)
            if name:
                self.report(f"已准备本地换主副本 · {name} · 游戏中使用 SMAPI 和 HostSwitcher 2.0.0")

        return prepare

    def download(self, game, repo, world, commit, reason, expected=None, fingerprint=None):
        require_game_closed(self.settings["guard"])
        with tempfile.TemporaryDirectory(prefix=".stardew-download-", dir=repo.git_dir) as stage:
            payload = Path(stage) / "world"
            verified = repo.export(commit, world, payload)
            if fingerprint and verified.digest != fingerprint:
                raise AppError("云端内容与同步索引不符，已停止覆盖。")
            result = restore_world(game, world, payload, self.backups, reason, self.settings["guard"], expected,
                                   prepare=self.host_preparation(world))
        self.prune(world)
        return result

    def prune(self, world):
        try:
            self.backups.prune(world)
        except OSError as error:
            self.report(f"存档操作成功，快照轮转未完成 · {error}")

    def history(self, world):
        _, repo, remote, branch, token = self.selection()
        head = repo.fetch(remote, branch, token)
        return head, repo.history(head, world)

    def restore_cloud(self, world, commit, publish, reviewed_head):
        require_game_closed(self.settings["guard"])
        if not OBJECT_ID.fullmatch(commit):
            raise AppError("云端版本 ID 无效。")
        game, repo, remote, branch, token = self.selection()
        head = repo.fetch(remote, branch, token)
        if publish and head != reviewed_head:
            raise RemoteChanged("云端已更新。请刷新历史并重新确认回退发布。")
        if commit not in {item[0] for item in repo.history(head, world)}:
            raise AppError("所选版本已不在当前远端历史中。")
        with tempfile.TemporaryDirectory(prefix=".stardew-history-", dir=repo.git_dir) as stage:
            payload = Path(stage) / "world"
            result = repo.export(commit, world, payload)
            if publish and result.local_only:
                raise AppError("所选历史版本带有本地换主标记，不能再次发布到云端。")
            target = game / world
            local = describe(target, world) if target.exists() else None
            if not local or local.digest != result.digest:
                local = restore_world(game, world, payload, self.backups, "云端历史回退前自动备份",
                                      self.settings["guard"], local.digest if local else "",
                                      prepare=self.host_preparation(world))
                self.prune(world)
            if publish:
                require_game_closed(self.settings["guard"])
                new_commit = repo.upload(head, remote, branch, token, payload, result)
                self.remember(world, local.digest, new_commit, remote_digest=result.digest, local_only=local.local_only)
            elif commit == head:
                self.remember(world, local.digest, head, remote_digest=result.digest, local_only=local.local_only)
        return f"已恢复 {commit[:7]}" + (" 并发布为新的云端提交。" if publish else " 至游戏目录。")

    def restore_local(self, world, snapshot):
        if not any(path == snapshot for path, _ in self.backups.list(world)):
            raise AppError("找不到所选快照。")
        game, _ = paths(self.root, self.settings)
        restore_world(game, world, snapshot / "data", self.backups, "本地快照恢复前自动备份", self.settings["guard"])
        self.prune(world)
        return "本地快照已恢复至游戏目录。"
