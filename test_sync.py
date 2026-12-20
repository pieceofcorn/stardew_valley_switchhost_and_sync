import hashlib
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from host_switcher import RESIDENT, dictionary_item, read_role
from repository import Repository
from saves import describe
from sync import Review, Service
from transport import AppError, git_executable, install_mingit


WORLD = "Clover_384920192"
OTHER = "Maple_593284192"


def make_world(root, world, day):
    folder = root / world
    folder.mkdir(parents=True, exist_ok=True)
    (folder / world).write_text(f"<SaveGame><dayOfMonth>{day}</dayOfMonth><year>2</year>"
                                "<currentSeason>fall</currentSeason></SaveGame>", encoding="utf-8")
    (folder / "SaveGameInfo").write_text("<Farmer><name>Skylar</name><farmName>清风</farmName>"
                                         "<millisecondsPlayed>9000000</millisecondsPlayed></Farmer>", encoding="utf-8")
    return folder


def make_coop_world(root, day, host="101", farmhand="-202"):
    folder = make_world(root, WORLD, day)
    summary = ET.parse(folder / "SaveGameInfo")
    summary.getroot().find("name").text = "Alex" if host == "101" else "Sam"
    ET.SubElement(summary.getroot(), "UniqueMultiplayerID").text = host
    summary.write(folder / "SaveGameInfo", encoding="utf-8")
    tree = ET.parse(folder / WORLD)
    save = tree.getroot()
    farmer = ET.SubElement(save, "player")
    farmer.extend(deepcopy_element(child) for child in summary.getroot())
    ET.SubElement(farmer, "homeLocation").text = "FarmHouse"
    ET.SubElement(farmer, "caveChoice").text = "1"
    mail = ET.SubElement(farmer, "mailReceived")
    for value in ("willyBoatFixed", "personalLetter"):
        ET.SubElement(mail, "string").text = value
    ET.SubElement(ET.SubElement(farmer, "eventsSeen"), "string").text = "65"
    helper = ET.SubElement(ET.SubElement(save, "farmhands"), "Farmer")
    for key, value in (("name", "Sam" if farmhand != "101" else "Alex"), ("UniqueMultiplayerID", farmhand),
                       ("homeLocation", "Cabin42"), ("money", "412")):
        ET.SubElement(helper, key).text = value
    cabin = ET.SubElement(ET.SubElement(save, "locations"), "GameLocation")
    ET.SubElement(cabin, "name").text = "Cabin42"
    ET.SubElement(cabin, "farmhandReference").text = farmhand
    center = ET.SubElement(save.find("locations"), "GameLocation")
    ET.SubElement(center, "name").text = "CommunityCenter"
    areas = ET.SubElement(center, "areasComplete")
    for state in ("false", "false", "false", "true", "false", "false"):
        ET.SubElement(areas, "boolean").text = state
    ET.SubElement(save, "gameVersion").text = "1.6.15"
    tree.write(folder / WORLD, encoding="utf-8")
    return folder


def deepcopy_element(node):
    return ET.fromstring(ET.tostring(node))


class SyncTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="stardew-sync-test-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.git = git_executable(self.work)
        if not self.git:
            self.skipTest("Git is required for the integration tests")
        self.remote = self.work / "remote.git"
        self.git_run("init", "--bare", "--initial-branch=main", self.remote)
        self.game1, self.game2 = self.work / "game1", self.work / "game2"
        self.service1 = self.service("device1", self.game1)
        self.service2 = self.service("device2", self.game2)

    def git_run(self, *args):
        return subprocess.check_output([self.git, *map(str, args)], stderr=subprocess.STDOUT).strip()

    def service(self, name, game):
        app = self.work / name
        app.mkdir()
        service = Service(app, lambda _: None)
        service.git = self.git
        service.update(saves=str(game), remote=str(self.remote), guard=False, limit=1)
        return service

    def test_empty_remote_sync_scoped_download_and_dual_history(self):
        local = make_world(self.game1, WORLD, 18)
        other = make_world(self.game1, OTHER, 11)
        (local / "old-data").write_bytes(b"legacy")
        (local / "Thumbs.db").write_bytes(b"temporary")
        self.assertEqual(self.service1.catalog()[2], "")
        self.assertIn("上传完成", self.service1.sync(WORLD))
        first_head = self.service1.catalog()[2]
        self.assertIn("上传完成", self.service1.sync(OTHER))
        self.assertIn("下载完成", self.service2.sync(WORLD))
        self.assertFalse((self.game2 / OTHER).exists())
        self.assertFalse((self.game2 / WORLD / "Thumbs.db").exists())
        self.assertFalse((self.game1 / ".git").exists())
        self.assertIn("内容一致", self.service2.sync(WORLD))
        make_world(self.game1, WORLD, 19)
        (local / "old-data").unlink()
        self.assertIn("上传完成", self.service1.sync(WORLD))
        self.assertIn("下载完成", self.service2.sync(WORLD))
        self.assertFalse((self.game2 / WORLD / "old-data").exists())
        snapshot = self.service2.backups.list(WORLD)
        self.assertEqual(len(snapshot), 1)
        self.assertTrue((snapshot[0][0] / "data" / "old-data").exists())
        self.assertEqual(describe(other, OTHER).digest, self.service1.catalog()[1][OTHER].digest)
        self.assertIn("恢复", self.service2.restore_local(WORLD, snapshot[0][0]))
        self.assertTrue((self.game2 / WORLD / "old-data").exists())
        head, history = self.service2.history(WORLD)
        self.assertEqual(len(history), 2)
        self.assertEqual(history[1][0], first_head)
        self.assertIn("新的云端提交", self.service2.restore_cloud(WORLD, first_head, True, head))
        self.assertEqual(len(self.service2.history(WORLD)[1]), 3)
        self.assertEqual(len(self.service2.backups.list(WORLD)), 1)

    def test_fork_and_stale_review_do_not_replace_local_or_remote(self):
        make_world(self.game1, WORLD, 4)
        self.service1.sync(WORLD)
        self.service2.sync(WORLD)
        make_world(self.game2, WORLD, 6)
        make_world(self.game1, WORLD, 7)
        self.service1.sync(WORLD)
        review = self.service2.sync(WORLD)
        self.assertIsInstance(review, Review)
        self.assertIn("6 日", review.local.date)
        self.assertIn("7 日", review.cloud.date)
        self.assertIsInstance(self.service2.sync(WORLD, "upload"), Review)
        make_world(self.game1, WORLD, 8)
        self.service1.sync(WORLD)
        retry = self.service2.sync(WORLD, "download", review)
        self.assertIsInstance(retry, Review)
        self.assertNotEqual(review.head, retry.head)
        self.assertEqual(describe(self.game2 / WORLD, WORLD).digest, review.local.digest)
        self.assertIn("下载完成", self.service2.sync(WORLD, "download", retry))

    def test_teammate_push_between_fetch_and_push_is_intercepted(self):
        make_world(self.game1, WORLD, 4)
        self.service1.sync(WORLD)
        self.service2.sync(WORLD)
        make_world(self.game1, WORLD, 5)
        make_world(self.game2, WORLD, 6)
        real = Repository.remote_operation
        pushed = False

        def race(repository, args, *rest, **kwargs):
            nonlocal pushed
            if args[0] == "push" and not pushed:
                pushed = True
                self.service2.sync(WORLD)
            return real(repository, args, *rest, **kwargs)

        with patch.object(Repository, "remote_operation", race):
            result = self.service1.sync(WORLD)
        self.assertIsInstance(result, Review)
        self.assertIn("6 日", result.cloud.date)
        self.assertIn("5 日", describe(self.game1 / WORLD, WORLD).date)

    def test_game_guard_precedes_upload_and_overwrite(self):
        local = make_world(self.game1, WORLD, 18)
        self.assertEqual(describe(local, WORLD).minutes, 150)
        self.service1.update(guard=True)
        self.service1.process_running = lambda: True
        self.assertEqual(self.service1.sync(WORLD, "upload"), "wait")
        self.assertEqual(self.service1.catalog()[2], "")
        with patch("saves.game_running", return_value=True):
            with self.assertRaisesRegex(AppError, "游戏运行中"):
                self.service1.sync(WORLD, "download")

    def test_legacy_repository_has_matching_content_without_synced_timestamp(self):
        legacy = self.work / "legacy"
        self.git_run("clone", self.remote, legacy)
        local = make_world(self.game1, WORLD, 12)
        shutil.copytree(local, legacy / WORLD)
        self.git_run("-C", legacy, "add", WORLD)
        self.git_run("-C", legacy, "-c", "user.name=Legacy", "-c", "user.email=legacy@localhost",
                     "commit", "-m", "Existing game save")
        self.git_run("-C", legacy, "push", "origin", "main")
        self.assertIn("内容一致", self.service1.sync(WORLD))
        self.assertIn("下载完成", self.service2.sync(WORLD))
        self.assertEqual(describe(self.game2 / WORLD, WORLD).digest, describe(local, WORLD).digest)

    def test_existing_git_skips_mingit_download(self):
        self.assertEqual(install_mingit(self.work, None), self.git)
        self.assertFalse((self.work / "MinGit").exists())

    def test_download_swaps_coop_host_and_never_uploads_converted_data(self):
        cloud = make_coop_world(self.game1, 14)
        self.assertIn("上传完成", self.service1.sync(WORLD))
        local = make_coop_world(self.game2, 13, "-202", "101")
        previous = describe(local, WORLD).digest
        head = self.service1.catalog()[2]
        self.service2.update(host_switch=True)

        self.assertIn("下载完成", self.service2.sync(WORLD, "download"))
        converted = ET.parse(local / WORLD).getroot()
        self.assertEqual(converted.findtext("player/UniqueMultiplayerID"), "-202")
        self.assertEqual(converted.findtext("player/homeLocation"), "Cabin42")
        self.assertEqual(converted.findtext("player/caveChoice"), "1")
        self.assertEqual(converted.findtext("player/dayOfMonthForSaveGame"), "14")
        self.assertEqual(converted.findtext("player/money"), "412")
        self.assertEqual(converted.findtext("locations/GameLocation/farmhandReference"), "-202")
        self.assertEqual(converted.findtext("farmhands/Farmer/UniqueMultiplayerID"), "101")
        self.assertIsNotNone(dictionary_item(converted.find("farmhands/Farmer"), RESIDENT))
        self.assertEqual({item.text for item in converted.findall("player/mailReceived/string")},
                         {"willyBoatFixed", "ccBoilerRoom"})
        self.assertEqual(ET.parse(local / "SaveGameInfo").getroot().findtext("name"), "Sam")
        self.assertTrue(read_role(local / WORLD).local_copy)
        backup = self.service2.backups.list(WORLD)[0][0]
        self.assertEqual(describe(backup / "data", WORLD).digest, previous)
        self.assertEqual(self.service1.catalog()[2], head)
        self.assertEqual(self.service2.catalog()[1][WORLD].digest, describe(cloud, WORLD).digest)
        self.assertIn("进度已对齐", self.service2.sync(WORLD))

        make_coop_world(self.game1, 15)
        self.assertIn("上传完成", self.service1.sync(WORLD))
        self.assertIn("下载完成", self.service2.sync(WORLD))
        edited = ET.parse(local / WORLD)
        edited.getroot().find("dayOfMonth").text = "16"
        edited.write(local / WORLD, encoding="utf-8")
        self.assertIn("已留在本机", self.service2.sync(WORLD))
        self.service2.update(host_switch=False)
        with self.assertRaisesRegex(AppError, "上传已拦截"):
            self.service2.sync(WORLD, "upload")
        self.assertIn("下载完成", self.service2.sync(WORLD, "download"))
        self.assertEqual(read_role(local / WORLD).player_id, 101)
        self.assertFalse(read_role(local / WORLD).local_copy)

    def test_unmatched_coop_character_leaves_local_intact(self):
        make_coop_world(self.game1, 14)
        self.service1.sync(WORLD)
        local = make_coop_world(self.game2, 13, "303", "101")
        previous = describe(local, WORLD).digest
        self.service2.update(host_switch=True)
        with self.assertRaisesRegex(AppError, "无法唯一匹配"):
            self.service2.sync(WORLD, "download")
        self.assertEqual(describe(local, WORLD).digest, previous)
        self.assertEqual(self.service2.backups.list(WORLD), [])

    def test_history_publish_uses_pristine_payload_while_restoring_local_host(self):
        make_coop_world(self.game1, 13)
        self.service1.sync(WORLD)
        first = self.service1.catalog()[2]
        make_coop_world(self.game1, 14)
        self.service1.sync(WORLD)
        head = self.service1.catalog()[2]
        local = make_coop_world(self.game2, 11, "-202", "101")
        self.service2.update(host_switch=True)
        self.assertIn("新的云端提交", self.service2.restore_cloud(WORLD, first, True, head))
        self.assertEqual(read_role(local / WORLD).player_id, -202)
        new_head = self.service1.catalog()[2]
        self.assertNotEqual(new_head, head)
        self.assertEqual(self.git_run("--git-dir", self.remote, "rev-parse", f"{new_head}:{WORLD}"),
                         self.git_run("--git-dir", self.remote, "rev-parse", f"{first}:{WORLD}"))
        self.assertIn("进度已对齐", self.service2.sync(WORLD))

    def test_opt_in_package_verifies_hash_before_install(self):
        archive = self.work / "fixture.zip"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("cmd/git.exe", b"git fixture")
        data = archive.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        from types import SimpleNamespace
        import json
        import platform
        architecture = {"AMD64": "64-bit", "ARM64": "arm64", "X86": "32-bit"}[platform.machine().upper()]
        asset = {"name": f"MinGit-2.0-{architecture}.zip", "digest": "sha256:" + "0" * 64,
                 "browser_download_url": "https://github.com/git-for-windows/git/releases/download/v2.0/test.zip"}

        def retrieve(url, proxy, *, destination=None, **_):
            if destination is None:
                return 200, json.dumps({"assets": [asset]}).encode()
            destination.write_bytes(data)
            return 200, b""

        network = SimpleNamespace(run=lambda fn: fn(""), report=lambda _: None)
        with patch("transport.git_executable", return_value=None), patch("transport.https", side_effect=retrieve):
            with self.assertRaisesRegex(AppError, "校验失败"):
                install_mingit(self.work, network)
            self.assertFalse((self.work / "MinGit").exists())
            asset["digest"] = "sha256:" + digest
            with patch("transport.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"git version 2")):
                installed = install_mingit(self.work, network)
            self.assertEqual(installed.read_bytes(), b"git fixture")


if __name__ == "__main__":
    unittest.main()
