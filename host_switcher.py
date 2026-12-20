"""Offline save adaptation for lyneyj's HostSwitcher 2.0.0.

The resident tag lets the original runtime mod continue handling house ownership.
The separate sync tag keeps a converted copy out of uploads from this app.
"""

from copy import deepcopy
from dataclasses import dataclass
import re
import xml.etree.ElementTree as ET

from transport import AppError


RESIDENT = "lyneyj.HostSwitcher/MainHouseResident"
LOCAL_COPY = "StardewSaveSync/LocalHostSwap"
AREA_FLAGS = ("ccPantry", "ccCraftsRoom", "ccFishTank", "ccBoilerRoom", "ccVault", "ccBulletin")
GLOBAL_MAIL = frozenset(AREA_FLAGS + (
    "HasSkullKey", "HasRustyKey", "HasDwarvishTranslationGuide", "pamHouseUpgrade",
    "communityUpgradeShortcuts", "abandonedJojaMartAccessible", "willyBoatFixed", "willyBoatHull",
    "willyBoatAnchor", "willyBoatTicketMachine", "ccMovieTheaterJoja", "leoMoved", "leoMoved%&NL&%",
    "ccMovieTheater", "ccIsComplete", "JojaMember", "jojaPantry", "jojaCraftsRoom", "jojaFishTank",
    "jojaBoilerRoom", "jojaVault", "Farm_Eternal",
))
SUMMARY_FIELDS = (
    "name", "gender", "Gender", "UniqueMultiplayerID", "skin", "hair", "accessory", "facialHair",
    "hairstyleColor", "pantsColor", "newEyeColor", "shirt", "pants", "shoes", "hat", "leftRing", "rightRing",
    "shirtItem", "pantsItem", "farmingLevel", "miningLevel", "fishingLevel", "foragingLevel",
    "combatLevel", "money", "farmName", "dayOfMonthForSaveGame", "seasonForSaveGame", "yearForSaveGame",
    "millisecondsPlayed",
)
ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
ET.register_namespace("xsd", "http://www.w3.org/2001/XMLSchema")


@dataclass(frozen=True)
class HostRole:
    player_id: int | None = None
    local_copy: bool = False


def player_id(value):
    if not value or not re.fullmatch(r"-?\d{1,19}", value.strip()):
        return None
    uid = int(value)
    return uid if uid != 0 and -(2**63) <= uid < 2**63 else None


def read_role(path):
    """Read only the top-level player, without retaining the rest of the world tree."""
    stack = []
    uid, local_copy = None, False
    try:
        with path.open("rb") as stream:
            for event, node in ET.iterparse(stream, events=("start", "end")):
                if event == "start":
                    stack.append(node)
                    continue
                if len(stack) >= 2 and stack[1].tag == "player":
                    if len(stack) == 2:
                        return HostRole(uid, local_copy)
                    if len(stack) == 3 and node.tag == "UniqueMultiplayerID":
                        uid = player_id(node.text)
                    elif len(stack) == 6 and node.text == LOCAL_COPY:
                        local_copy |= [element.tag for element in stack[2:]] == ["modData", "item", "key", "string"]
                if len(stack) > 1:
                    stack[-2].remove(node)
                stack.pop()
    except ET.ParseError as error:
        raise AppError("主存档 XML 无法解析，已停止操作。") from error
    return HostRole()


def dictionary_item(farmer, key):
    return next((item for item in farmer.findall("modData/item") if item.findtext("key/string") == key), None)


def set_farm_data(farmer, key, value):
    data = farmer.find("modData")
    if data is None:
        data = ET.SubElement(farmer, "modData")
    item = dictionary_item(farmer, key)
    if item is None:
        item = ET.SubElement(data, "item")
        ET.SubElement(ET.SubElement(item, "key"), "string").text = key
        ET.SubElement(item, "value")
    slot = item.find("value/string")
    if slot is None:
        slot = ET.SubElement(item.find("value"), "string")
    slot.text = value


def write_field(parent, name, value):
    if value is None:
        return
    node = parent.find(name)
    if node is None:
        node = ET.SubElement(parent, name)
    node.text = value


def merge_flags(destination, farmers, field, allowed, inferred=()):
    container = destination.find(field)
    seen = {child.text for child in container} if container is not None else set()
    for farmer in farmers:
        for flag in farmer.findall(f"{field}/*"):
            if flag.text in allowed and flag.text not in seen:
                if container is None:
                    container = ET.SubElement(destination, field)
                container.append(deepcopy(flag))
                seen.add(flag.text)
    for value in inferred:
        if value not in seen:
            if container is None:
                container = ET.SubElement(destination, field)
            ET.SubElement(container, "string").text = value
            seen.add(value)


def shared_progress(root, host):
    center = next((location for location in root.findall("locations/GameLocation")
                   if location.findtext("name") == "CommunityCenter"), None)
    flags = []
    if center is not None:
        flags.extend(flag for flag, area in zip(AREA_FLAGS, center.findall("areasComplete/boolean"))
                     if area.text in {"true", "1"})
    theater = root.findtext("theaterBuildDate") or host.findtext("theaterBuildDate") or "-1"
    if re.fullmatch(r"\d+", theater):
        flags.append("ccMovieTheater")
    return flags


def parse(path):
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
        return ET.parse(path, parser)
    except ET.ParseError as error:
        raise AppError(f"无法读取换主所需的 XML 文件 {path.name}，已停止覆盖。") from error


def switch_host(payload, world, target_id):
    """Convert a staged world and return the selected farmer's name, or None if already host."""
    main, summary = payload / world, payload / "SaveGameInfo"
    current = read_role(main)
    if current.player_id is None or target_id is None:
        raise AppError("无法从主存档确认本地或云端角色 ID，已停止覆盖。关闭换主选项后可下载原档。")
    if current.player_id == target_id:
        return None

    tree = parse(main)
    root = tree.getroot()
    version = root.findtext("gameVersion") or ""
    supported = re.fullmatch(r"1\.6\.(\d+)(?:\.\d+)?", version)
    if not supported or int(supported[1]) < 15 or root.tag != "SaveGame":
        raise AppError("此档的游戏版本暂未支持离线换主。请使用 1.6.15 起的 1.6 系列存档，或关闭换主后下载原档。")

    host, farmhands = root.find("player"), root.find("farmhands")
    candidates = farmhands.findall("Farmer") if farmhands is not None else []
    matches = [farmer for farmer in candidates if player_id(farmer.findtext("UniqueMultiplayerID")) == target_id]
    if len(matches) != 1 or any(player_id(farmer.findtext("UniqueMultiplayerID")) == current.player_id for farmer in candidates):
        raise AppError("云端存档中无法唯一匹配本机角色。请确认该角色已加入此农场，或关闭换主后下载原档。")
    selected = matches[0]
    farmers = [host, *candidates]
    residents = [farmer for farmer in farmers if dictionary_item(farmer, RESIDENT) is not None]
    if len(residents) > 1:
        raise AppError("云端存档存在多个主农舍住户标记，已停止覆盖。")
    if not residents:
        set_farm_data(host, RESIDENT, "true")
    set_farm_data(selected, LOCAL_COPY, str(current.player_id))

    write_field(selected, "farmName", host.findtext("farmName"))
    for world_field, farmer_field in (("dayOfMonth", "dayOfMonthForSaveGame"), ("currentSeason", "seasonForSaveGame"),
                                     ("year", "yearForSaveGame")):
        write_field(selected, farmer_field, root.findtext(world_field))
    if selected.findtext("caveChoice", "0") == "0":
        write_field(selected, "caveChoice", host.findtext("caveChoice"))
    for farmer in (host, selected):
        position = farmer.find("positionBeforeEvent")
        if position is not None:
            for axis in ("X", "Y"):
                write_field(position, axis, "0")
    merge_flags(selected, farmers, "mailReceived", GLOBAL_MAIL, shared_progress(root, host))
    merge_flags(selected, farmers, "eventsSeen", {"65", "558291"})

    info = parse(summary)
    info_root = info.getroot()
    if info_root.tag != "Farmer":
        raise AppError("SaveGameInfo 的类型不支持离线换主，已停止覆盖。")
    for name in SUMMARY_FIELDS:
        new_value = selected.find(name)
        if new_value is not None:
            old_value = info_root.find(name)
            if old_value is not None:
                old_index = list(info_root).index(old_value)
                info_root.remove(old_value)
                info_root.insert(old_index, deepcopy(new_value))
            else:
                info_root.append(deepcopy(new_value))

    host_index, selected_index = list(root).index(host), list(farmhands).index(selected)
    root.remove(host)
    farmhands.remove(selected)
    host.tag, selected.tag = "Farmer", "player"
    root.insert(host_index, selected)
    farmhands.insert(selected_index, host)
    tree.write(main, encoding="utf-8", xml_declaration=True)
    info.write(summary, encoding="utf-8", xml_declaration=True)
    role = read_role(main)
    if role != HostRole(target_id, True):
        raise AppError("离线换主校验失败，已停止覆盖。")
    return selected.findtext("name") or str(target_id)
