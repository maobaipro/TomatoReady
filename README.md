# TomatoReady · 番茄书房

一款 Windows 本地小说阅读器。把 TXT 和在线作品放进同一个书架，记住上次读到的段落。下载完成后可以断网阅读、搜索正文、查看已缓存的段评，也可以导出电子书或听书。

**[下载 Windows x64 单文件版](https://github.com/maobaipro/TomatoReady/releases/latest/download/TomatoReady-Windows-x64.exe)**　·　[版本记录与校验文件](https://github.com/maobaipro/TomatoReady/releases)　·　[使用指南](docs/guide.md)

![番茄书房的网格书架，显示最近阅读、书籍来源和每本书的进度](docs/images/bookshelf.png)

## 开始阅读

1. 下载 **TomatoReady-Windows-x64.exe**，放进一个可写的文件夹后双击运行。无需安装 Python。支持 Windows 10 / 11 x64，需要 [Microsoft Edge WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/)。
2. 点 **添加书籍** 导入本地 TXT，或在 **在线搜书** 输入书名、作品链接或整段分享文字，核对作品后下载。
3. 点封面开始阅读。按 `Ctrl + K` 搜正文，`B` 加书签，`G` 跳章，`F` 切换专注，`N` 切换夜间模式。

首次打开是空书架，截图中的书籍和评论仅为演示。升级时先退出程序，把新版 EXE 放回原目录，保留旁边的 `书库` 文件夹。

## 离线段评

在下载管理勾选 **同时下载段评**，程序会先保存正文，再处理段评。旧书可以从 **书架 → 更多操作 → 补下载段评** 选择全书或部分章节。默认跳过已保存的完整缓存，中断后可继续。

阅读时开启顶部的段评按钮。**段尾数字只统计本地已缓存、点开能看到的评论**，没有缓存的段落留空。默认每段最多 5 条。高级设置中可以调整条数、关闭预加载，或选择是否显示头像和配图。

![阅读页展示段落书签、阅读进度与可点击的本地评论条数](docs/images/reading.png)

## 书架和书库

| 功能 | 用法 |
| --- | --- |
| 追更 | 全架查新后勾选要更新的书。支持暂停单本追更、调整队列、断点续传和仅重试失败项 |
| 正文检查 | 使用 SQLite 存储章节，按目录和正文摘要检查变化，更新后自动导出简体 TXT |
| 阅读 | 目录定位、书签摘录、全文搜索、主题和排版设置，可保留正文插图 |
| 导出 | EPUB、PDF、整本 TXT 和分章 TXT，可自定义书名和目录，EPUB 可附缓存段评 |
| 听书 | 使用 Windows 语音离线朗读或按章生成 WAV。在线 MP3 需确认将所选正文发给微软语音服务 |
| 迁移 | 书库工具可备份和恢复数据库。换机要保留封面、插图与段评时，请退出程序后复制整个书库 |

[查看下载管理截图](docs/images/downloads.png) · [了解备份范围、快捷键与常见问题](docs/guide.md)

本地 TXT 阅读无需联网。在线搜索、追更、段评和插图依赖上游服务，实际可用性及耗时会受网络和站点变化影响。请仅处理有权访问和保存的内容。

## 从源码运行

在 Windows x64 上安装 Python 3.12 和 Git，在 PowerShell 中运行以下命令。

```powershell
git clone https://github.com/maobaipro/TomatoReady.git
cd TomatoReady
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe prepare_engine.py
.\.venv\Scripts\python.exe desktop.py
```

`prepare_engine.py` 从上游发行页获取指定版本的 Windows 引擎，并在写入项目前核对 SHA-256。已有文件会先校验，校验失败时不会自动覆盖。只使用本地 TXT 阅读功能可以跳过这一步。

### 测试与打包

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe build_desktop.py
```

构建产物为 `dist\TomatoReady-Windows-x64.exe`，内含下载引擎、阅读界面、繁简词典和 Python 运行环境。用下面的命令计算文件摘要，与同一版本 Release 附带的 `SHA256SUMS.txt` 比较。

```powershell
Get-FileHash .\dist\TomatoReady-Windows-x64.exe -Algorithm SHA256
```

### 代码入口

| 路径 | 内容 |
| --- | --- |
| `desktop.py` | 桌面应用入口、本机服务与窗口生命周期 |
| `tomato.py` | 命令行入口。运行 `python tomato.py --help` 查看子命令 |
| `library_plus/` | 书库存储、增量同步、校验、段评缓存、导出与语音 |
| `library_plus/reader_ui/` | 书架、阅读器和下载管理界面 |
| `tests/` | 使用临时书库和模拟响应的离线测试 |
| `prepare_engine.py`、`build_desktop.py` | 下载并校验引擎、构建单文件程序 |

## 上游与致谢

本项目是独立的桌面阅读与书库管理工具，与番茄小说官方无隶属关系。

- 下载引擎使用 [Tomato Novel Downloader v2.5.2](https://github.com/zhongbai2333/Tomato-Novel-Downloader/releases/tag/v2.5.2)，保留上游 [MIT 许可和版权声明](LICENSE-Tomato.txt)。
- 繁简转换使用 [OpenCC](https://github.com/BYVoid/OpenCC) 词典，取自 [opencc-python-reimplemented](https://github.com/yichen0831/opencc-python)，随 `library_plus/opencc.zip` 附带许可和来源说明。
- 桌面界面使用 WebView2 和 Python.NET。打包版可在 **设置与帮助 → 关于与许可** 查看第三方声明。

反馈问题时请提供程序版本、Windows 版本、复现步骤与脱敏后的提示。请勿附上私人书库、小说正文或账号信息。
