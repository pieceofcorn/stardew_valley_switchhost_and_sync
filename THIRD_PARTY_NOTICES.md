# 第三方组件声明

Windows 便携版使用以下组件。发布 ZIP 的 `Licenses` 目录包含随附的许可文本。

| 组件 | 版本 | 许可及源码 |
| --- | --- | --- |
| PySide6 Essentials、Shiboken6 | 6.12.1 | [LGPL v3](https://doc.qt.io/qtforpython-6/overviews/qtdoc-lgpl.html) · [对应源码](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/) |
| Qt Base、Qt SVG | 6.12.1 | [Qt 许可](https://doc.qt.io/qt-6/licensing.html) · [Qt Base 源码](https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/qtbase-everywhere-src-6.12.1.tar.xz) · [Qt SVG 源码](https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/qtsvg-everywhere-src-6.12.1.tar.xz) |
| CPython | 3.14.4 | [Python 许可](https://docs.python.org/3.14/license.html) · [对应源码](https://www.python.org/downloads/release/python-3144/) |
| OpenSSL | 3.0.19 | [Apache License 2.0](https://github.com/openssl/openssl/blob/openssl-3.0.19/LICENSE.txt) · [对应源码](https://github.com/openssl/openssl/tree/openssl-3.0.19) |
| PyInstaller 启动器 | 6.22.3 | [GPL 与分发例外](https://pyinstaller.org/en/stable/license.html) · [源码](https://github.com/pyinstaller/pyinstaller) |
| HTTPX、HTTPCore、AnyIO、h11、idna、socksio、typing-extensions、certifi | 见发布包许可目录 | 对应包的上游许可文本按组件保留 |

PySide6 和 Qt 以独立的动态库随 Windows 便携版提供。可在 `_internal` 下用 ABI 兼容的自行构建版本替换这些库。对这些库的修改与调试按各自的许可条款进行。Qt 自身使用的第三方组件见 [Qt 第三方声明](https://doc.qt.io/qt-6/licenses-used-in-qt.html)。

离线换主实现参考了 **lyneyj 的 HostSwitcher 2.0.0**。模组及其许可见 [HostSwitcher 原发布页](https://www.nexusmods.com/stardewvalley/mods/48601)。
