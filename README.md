# Stardew Save Sync · 星露谷存档同步

在 Windows 上用 GitHub 同步《星露谷物语》的农场存档。可以按农场上传、下载和比较进度，也可以从 GitHub 历史或本地快照恢复存档。

## 下载与启动

从 [Releases](https://github.com/pieceofcorn/stardew_valley_switchhost_and_sync/releases/latest) 下载 Windows x64 便携 ZIP。完整解压到有写入权限的目录，双击 `StardewSaveSync\StardewSaveSync.exe`。移动程序时，请复制包含 `_internal` 的整个目录。

首次运行会检测本机 Git。找不到可用的 Git 时，可以在程序里下载 MinGit。普通存档同步可以直接配置 GitHub。需要换房主时再安装 SMAPI 和 HostSwitcher。

## 配置 GitHub

1. 准备专门存放存档的私有仓库。和朋友共用时，由仓库拥有者在 **Settings → Collaborators → Add people** 邀请对方。每个人使用自己的 GitHub 账号和令牌。 [GitHub 邀请协作者](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/repository-access-and-collaboration/inviting-collaborators-to-a-personal-repository)
2. 创建个人访问令牌（PAT）。自己的仓库可用细粒度令牌，只授权目标仓库并给 **Contents → Read and write** 权限。受邀加入他人的个人私库时，可用自己创建的 classic 令牌并勾选 `repo`。请把令牌保留在自己的设备上。 [GitHub 令牌说明](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
3. 打开「设置与向导 → GitHub 仓库 → 启动配置向导」，选择绑定已有私库、加入共享仓库，或创建个人私库。绑定已有仓库时，填写仓库 HTTPS 地址和 PAT，点击「测试连接与权限」，核对分支（例如 `main`）后点击「绑定仓库」。
4. 在「设置与向导 → 存档目录与桌面」核对存档目录。默认是 `%APPDATA%\StardewValley\Saves`。自定义时选包含各农场子目录的 `Saves` 文件夹。

默认的独立 Git 仓库和本地快照目录分别是程序目录中的 `Stardew-Saves-Repo` 和 `LocalBackups`。程序配置写入 `settings.json`，令牌由当前 Windows 用户的凭据管理器保管。

## 上传、下载与恢复

1. 初次同步由拥有正确存档的人在游戏中睡觉保存并退出，再到「一键同步」选中农场，点击「一键上传」。
2. 接收者绑定同一仓库和分支后，先退出游戏，再点击「刷新状态」，选中对应农场并点击「一键下载」。覆盖已有存档前，工具会自动保留快照。
3. 平时可用「一键智能同步」。程序根据上次成功同步的内容判断方向。双端都有改动时，请核对双方进度后选择保留哪一端。

- 游戏运行时，下载和恢复默认禁用。上传请求可以等游戏退出后再继续。
- 在「历史版本 → 本地快照」可以找回覆盖前的存档。默认每个农场保留最近 10 份，上限可在设置里修改。
- 在「历史版本 → GitHub 云端历史」可以选择以前的提交。回退时勾选「将此版本作为新提交发布到 GitHub」才会发布该历史版本。

## 下载时切换本机房主

支持星露谷 **1.6.15 起的 1.6 系列存档**。功能默认关闭，在「设置与向导 → 快照与游戏保护」开启「下载到本机时自动切换为本机房主」。

### 安装 SMAPI 和 HostSwitcher

1. 先启动过一次原版星露谷，然后退出。下载并解压 SMAPI，运行 `install on Windows.bat`，按提示选择游戏安装目录。 [SMAPI 下载](https://smapi.io/) · [Windows 安装说明](https://stardewvalleywiki.com/Modding:Installing_SMAPI_on_Windows)
2. 从 Nexus Mods 下载 HostSwitcher 2.0.0。解压后，把包含 `manifest.json` 和 `HostSwitcher.dll` 的 `HostSwitcher` 文件夹放到游戏安装目录的 `Mods` 下。 [HostSwitcher 下载](https://www.nexusmods.com/stardewvalley/mods/48601?tab=files)
3. 运行游戏目录里的 `StardewModdingAPI.exe`，确认控制台已加载 Host Switcher。Steam 用户也可以使用安装器给出的 Steam 启动选项。联机时各玩家使用相同的 HostSwitcher 版本。

### 使用换房主功能

工具会按本机同一农场现有房主的角色 ID，在云端存档中匹配农场帮手，覆盖前会备份旧档。匹配不到唯一角色时会停止覆盖。生成的本机换主副本不能上传，云端房主保持原样。

只当过联机房客时，本机没有该农场的可加载存档。第一次下载会保留云端房主。如果云端农场已有你的角色，可以先通过 SMAPI 打开下载的存档，在游戏里按 `[`，用 HostSwitcher 选中自己的角色。退到标题画面并重载，睡觉保存后退出。再开启工具的换主选项，点一次「一键下载」生成受上传保护的本机副本。这个过程以云端进度为准，并先备份本地存档。手动换主后的存档请在这一步完成前留在本机。

打开换主后的存档时，仍需用 SMAPI 加载 HostSwitcher，由原模组处理房屋归属和联机重连。关闭换主选项后，可以用「一键下载」恢复云端原档。 [HostSwitcher 使用说明](https://www.nexusmods.com/stardewvalley/mods/48601)

## 常见问题

- **GitHub 连接超时**。在「设置与向导 → 网络代理」点「测试 GitHub 连通性」，按本机环境选择自动检测、手动代理或直连。
- **私库返回 403 或 404**。用自己的 GitHub 账号打开仓库，确认已接受邀请、令牌未过期且具有访问权限。
- **找不到农场**。确认游戏已睡觉保存，检查 `Saves` 目录和 GitHub 分支，再点击「刷新状态」。

## 从源码运行与构建

在 Windows PowerShell 中进入项目目录。使用 Python 3.11 或更高版本。

```powershell
python -m pip install --target .build-deps -r requirements.txt
python main.py
python -m unittest -v test_sync
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -DistPath 'dist\new-build'
```

构建产物在 `dist\new-build\StardewSaveSync`。测试使用临时 Git 仓库，覆盖同步、回退和本机换主保护。

## 致谢

本项目的离线换主实现参考了 **lyneyj 的 HostSwitcher 2.0.0**，包括农场帮手交换、农舍住户标记和部分共享进度的处理。请从原发布页下载模组，并通过 SMAPI 在游戏中加载。 [HostSwitcher 原发布页](https://www.nexusmods.com/stardewvalley/mods/48601) · [SMAPI](https://smapi.io/)

便携版运行时使用 PySide6、Qt 和 Python。随附的第三方组件许可见 [第三方声明](THIRD_PARTY_NOTICES.md)。
