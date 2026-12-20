import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from host_switcher import read_role
from transport import AppError
from windows import ensure_released, game_running


WORLD_ID = re.compile(r".+_\d+\Z")
IGNORED = {".git", ".ds_store", "thumbs.db", "desktop.ini"}
SEASONS = {"spring": "春季", "summer": "夏季", "fall": "秋季", "autumn": "秋季", "winter": "冬季",
           "0": "春季", "1": "夏季", "2": "秋季", "3": "冬季"}
DEFAULTS = {"saves": "", "repository": "", "remote": "", "branch": "main", "world": "",
            "proxy_mode": "auto", "proxy_port": 7890, "limit": 10, "reconnect": True,
            "guard": True, "host_switch": False, "baselines": {}}


class GameActive(AppError):
    pass


class FilesBusy(AppError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path, fallback):
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return fallback


def write_json(path, value):
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as target:
            json.dump(value, target, ensure_ascii=False, indent=2, sort_keys=True)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def default_saves():
    roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    return roaming / "StardewValley/Saves"


def is_link(path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def safe_name(name):
    reserved = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?\Z", re.I)
    return (name and not re.search(r'[<>:"/\\|?*\x00-\x1f]', name) and
            not name.endswith((".", " ")) and not reserved.fullmatch(name) and
            name.casefold() not in IGNORED)


def safe_world(world):
    if not safe_name(world) or not WORLD_ID.fullmatch(world) or world.startswith(".stardew-"):
        raise AppError("存档目录名无效。")
    return world


def paths(root, settings):
    game = (root / settings["saves"] if settings["saves"] else default_saves()).resolve()
    repository = (root / (settings["repository"] or "Stardew-Saves-Repo")).resolve()
    checks = ((game, repository), (game, root / "MinGit"), (game, root / "LocalBackups"),
              (repository, root / "LocalBackups"), (repository, root / "MinGit"))
    for first, second in checks:
        second = second.resolve()
        if first.is_relative_to(second) or second.is_relative_to(first):
            raise AppError("Saves、独立仓库和程序数据目录必须彼此分开。")
    if root.resolve().is_relative_to(repository) or root.resolve().is_relative_to(game):
        raise AppError("Saves 或独立仓库不能包含程序目录。")
    return game, repository


def world_files(folder):
    if is_link(folder) or not folder.is_dir():
        raise AppError(f"不能读取链接或无效存档目录 {folder.name}。")
    files = []
    for directory, children, names in os.walk(folder, onerror=lambda error: _raise(error)):
        current = Path(directory)
        children[:] = [name for name in children if name.casefold() not in IGNORED]
        for name in [*children, *names]:
            if name.casefold() in IGNORED:
                continue
            path = current / name
            if not safe_name(name) or is_link(path):
                raise AppError(f"存档包含不安全的文件路径 {name}。")
            if path.is_file():
                files.append((path.relative_to(folder).as_posix(), path))
    return sorted(files)


def _raise(error):
    raise error


def xml_values(path, fields):
    values = {}
    stack = []
    try:
        with path.open("rb") as source:
            for event, element in ET.iterparse(source, events=("start", "end")):
                if event == "start":
                    stack.append(element)
                    continue
                key = element.tag.rsplit("}", 1)[-1]
                if len(stack) == 2 and key in fields and element.text:
                    values[key] = element.text.strip()
                if len(stack) > 1:
                    stack[-2].remove(element)
                stack.pop()
    except ET.ParseError as error:
        raise AppError(f"存档 XML 无法解析（{path.name}）。") from error
    return values


@dataclass(frozen=True)
class World:
    id: str
    farm: str
    farmer: str
    date: str
    minutes: int
    digest: str
    core: str
    changed: str
    size: int
    host: str = ""
    local_only: bool = False


def describe(folder, world):
    files = world_files(folder)
    info, main = folder / "SaveGameInfo", folder / world
    if not info.is_file() or not main.is_file():
        raise AppError(f"存档 {world} 缺少 SaveGameInfo 或核心存档。")
    fields = {"farmName", "name", "millisecondsPlayed", "dateStringForSaveGame", "dayOfMonthForSaveGame",
              "seasonForSaveGame", "yearForSaveGame"}
    values = xml_values(info, fields)
    year, season, day = (values.get(key) for key in ("yearForSaveGame", "seasonForSaveGame", "dayOfMonthForSaveGame"))
    if not all((year, season, day)):
        # SaveGameInfo fields vary across game versions. The world XML has the active calendar.
        calendar = xml_values(main, {"year", "currentSeason", "dayOfMonth"})
        year = year or calendar.get("year")
        season = season or calendar.get("currentSeason")
        day = day or calendar.get("dayOfMonth")
    date = (f"第 {year} 年 · {SEASONS.get(season.lower(), season)} {day} 日" if all((year, season, day))
            else values.get("dateStringForSaveGame") or "日期未知")
    try:
        minutes = max(0, int(values.get("millisecondsPlayed", "0")) // 60000)
    except ValueError:
        minutes = 0
    overall = hashlib.sha256()
    size, latest, core = 0, 0, ""
    for name, path in files:
        before = path.stat()
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").digest()
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise FilesBusy("存档正在写入，请等待游戏保存完成。")
        overall.update(name.encode("utf-8") + b"\0" + digest)
        if path == main:
            core = digest.hex()
        latest = max(latest, after.st_mtime)
        size += after.st_size
    return World(world, values.get("farmName") or world.rsplit("_", 1)[0], values.get("name") or "未知",
                 date, minutes, overall.hexdigest(), core,
                 datetime.fromtimestamp(latest, timezone.utc).isoformat(timespec="seconds"), size,
                 local_only=read_role(main).local_copy)


def scan(game):
    worlds, errors = {}, []
    if not game.is_dir():
        return worlds, errors
    for folder in sorted(game.iterdir()):
        if not WORLD_ID.fullmatch(folder.name) or folder.name.startswith(".stardew-"):
            continue
        try:
            if is_link(folder) or not folder.is_dir() or not (folder / "SaveGameInfo").is_file():
                continue
            worlds[folder.name] = describe(folder, safe_world(folder.name))
        except (OSError, AppError) as error:
            errors.append(f"{folder.name} · {error}")
    return worlds, errors


def copy_world(source, destination, *, released=False):
    destination.mkdir()
    for name, path in world_files(source):
        if released:
            try:
                ensure_released(path)
            except OSError as error:
                if getattr(error, "winerror", None) in {32, 33}:
                    raise FilesBusy("存档文件仍被占用，正在等待释放。") from error
                raise
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def require_game_closed(guard):
    if guard and game_running():
        raise GameActive("游戏运行中。请保存进度并关闭游戏后再覆盖存档。")


class Backups:
    def __init__(self, root, limit):
        self.root, self.limit = root / "LocalBackups", limit

    def folder(self, world):
        base = self.root / safe_world(world)
        if any(path.exists() and is_link(path) for path in (self.root, base)):
            raise AppError("快照目录不能使用链接。")
        return base

    def list(self, world):
        base = self.folder(world)
        if not base.is_dir():
            return []
        records = []
        for path in sorted(base.iterdir(), reverse=True):
            if path.name.startswith(".") or is_link(path) or not path.is_dir():
                continue
            try:
                record = read_json(path / "snapshot.json", None)
                if (isinstance(record, dict) and all(key in record for key in ("date", "created", "reason", "size"))
                        and (path / "data").is_dir() and not is_link(path / "data")):
                    records.append((path, record))
            except (OSError, ValueError):
                continue
        return records

    def make(self, source, world, reason):
        base = self.folder(world)
        base.mkdir(parents=True, exist_ok=True)
        metadata = describe(source, world)
        now = datetime.now(timezone.utc)
        suffix = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", metadata.date)[:40].rstrip(" .")
        name = now.strftime("%Y%m%dT%H%M%S.%fZ") + "_" + suffix
        with tempfile.TemporaryDirectory(prefix=".snapshot-", dir=base) as staging:
            snapshot = Path(staging) / "snapshot"
            snapshot.mkdir()
            copy_world(source, snapshot / "data", released=True)
            if describe(snapshot / "data", world).digest != metadata.digest:
                raise FilesBusy("备份期间存档已发生变化，已停止覆盖。")
            write_json(snapshot / "snapshot.json", {"created": now.isoformat(), "date": metadata.date,
                                                    "reason": reason, "size": metadata.size})
            snapshot.rename(base / name)
        return metadata.digest

    def prune(self, world):
        for folder, _ in self.list(world)[self.limit:]:
            shutil.rmtree(folder)

    def delete(self, world, snapshot=None):
        for folder, _ in self.list(world):
            if snapshot is None or folder == snapshot:
                shutil.rmtree(folder)


def restore_world(game, world, source, backups, reason, guard, expected=None, *, prepare=None):
    require_game_closed(guard)
    safe_world(world)
    game.mkdir(parents=True, exist_ok=True)
    target = game / world
    staging = Path(tempfile.mkdtemp(prefix=".stardew-replace-", dir=game))
    original = staging / "original"
    payload = staging / "payload"
    try:
        copy_world(source, payload)
        if prepare and target.exists():
            if is_link(target):
                raise AppError("本地存档目录是链接，已停止覆盖。")
            prepare(payload, target)
        metadata = describe(payload, world)
        if target.exists():
            backup_hash = backups.make(target, world, reason)
            if expected is not None and expected != backup_hash:
                raise FilesBusy("本地存档已变化，请刷新后重新确认。")
            if describe(target, world).digest != backup_hash:
                raise FilesBusy("备份后本地存档又发生变化，已停止覆盖。")
        elif expected:
            raise FilesBusy("本地存档已移除，请刷新后重新确认。")
        require_game_closed(guard)
        if target.exists():
            target.rename(original)
        try:
            require_game_closed(guard)
            payload.rename(target)
        except BaseException:
            if original.exists():
                try:
                    original.rename(target)
                except OSError as error:
                    raise AppError(f"恢复中断，原始存档仍保存在 {original} 。") from error
            raise
        if original.exists():
            shutil.rmtree(original, ignore_errors=True)
        return metadata
    finally:
        # Keep the original directory if a filesystem error prevented moving it back.
        if not original.exists():
            shutil.rmtree(staging, ignore_errors=True)
