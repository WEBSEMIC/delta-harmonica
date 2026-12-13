# 我不是琴神-航天乱不乱，鼠鼠说了算（Delta Harmonica）

《三角洲行动》烽火地带口琴的自动演奏工具：**内核级虚拟 HID 注入 + Python 曲谱引擎 + PySide6 双界面**。软件免费，无激活码。

```
pip install -r requirements.txt
python main.py
```

免装 Python：安装包见博客文章 <https://tensormz.pages.dev/note/delta-harmonica/>（仓库只放源码，不含二进制）。

- 输入层：`interception` 内核过滤驱动（ctypes 直调，不走 SendInput）；可选 viGEmBus 手柄后端；无驱动时降级为「空跑」。
- 驱动：官方安装器 + x64 `interception.dll` 随包分发（`assets/driver/`，SHA256 校验），主界面【驱动向导】一键安装 / 卸载 / 分层诊断，装一次全机长期生效。
- 安装包：`build_installer.py` 产出 Setup + 独立卸载器；Setup 内置整个程序与驱动安装器，装完自动建快捷方式、登记「程序和功能」。
- 曲谱：MIDI（自动提取主旋律）/ JSON / TXT / **罗技 Lua 宏**四种格式。`.lua` 来自 `jiko-official.top` 等社区站点，`core/lua_converter.py` 做纯文本静态解析（正则 + 状态机折叠 `PressKey/ReleaseKey/PressMouseButton/Sleep/WaitUntil`），**不执行、不加载 Lua，不依赖 G HUB/LGS 运行时**——新版 G HUB 禁用自定义 Lua 后照样能用；出库前有「转换预览」表格逐条核对简谱，可调速率、可导出标准 JSON。
- 界面：主界面 880×744 管理曲谱与参数，内含**使用教程页**、**关于页（赞助二维码）**、**反馈按钮**（打开博客文章）；第二界面是 336×605 无边框置顶控制台，含 5 个 `RegisterHotKey` 全局热键（播放/暂停、停止、老板键、隐藏/显示控制台、紧急终止）；演奏时自动收起、暂停/停止/播完自动弹回，可在主界面关掉。悬浮窗是普通顶层窗口，占任务栏、可 `Alt+Tab`，切过去时光标自动归位；显示时不抢焦点，保证注入按键仍打进游戏。**曲目用分页列表（每页 10 条），不设播放按钮**——演奏键必须从游戏里按。
- 注入安全：鼠标抬键用 `state=DOWN|UP, flags=UP` 的正确配对编码，每次释放都确认落地（丢了补发），注入串行加锁（interception context 非线程安全），停止/退出时无条件全清所有键——不会出现「鼠标只能移动、点不动」的卡键。
- 主题：**只有亮色**，且是中性白而不是暖黄：底 `#F5F6F8` + 纯白卡片 + 墨黑文字 `#14161A` + 钴蓝 `#2F6BFF` 唯一交互色；分组标题用中性灰。深色主题已移除，旧配置里的 `dark` 会被自动收回 `light`。
- 内置曲谱：`assets/scores/` 随包分发 11 首成品谱（父亲、兰亭序、荒、寂寞的人伤心的歌、一路生花、大雨还在下、Lemon、再见、太阳照常升起、苦命的小曲、朋友的酒），由 `tools/make_builtin_scores.py` 从社区 `.lua` 静态转换而来，按 `key + mods` 直存指法（不经音高往返）。`core/builtin.py` 按包版本播种：老用户升级后自动补进曲库；同名的用户曲谱优先保留，内置包不会顶掉你自己的版本，只有断链时才用内置副本修补。用户导入的曲谱（含 `.lua`）会复制一份到 `%APPDATA%\DeltaHarmonica\scores\user\`，不直接引用 Downloads，换安装路径、清理下载目录都不丢。
- 软件管理器：免费软件，**不设登录窗、不要卡密**。启动时向 `/api/client/app?key=SJZ` 拉版本与公告（6 小时缓存），并由后台线程 POST `/api/client/activate`（之后每 30 分钟 `/api/client/verify` 心跳）上报设备——`machine` 是 CPU+主板+MachineGuid+BIOS+卷序列号+MAC 的 SHA256 前 32 位（落盘 `%APPDATA%\DeltaHarmonica\device.json` 保证稳定），服务端把这些记进 `app_devices`（打开次数/最后在线/IP/meta），管理端「设备」与「免费使用」页面才看得见这台机器。断网、超时、服务器 5xx 一律放行；只有 `BANNED` / `APP_DISABLED` / 强制更新（`VERSION_MISMATCH`）才拦。强制更新不依赖服务端 `force_update` 开关：服务端登记的版本号高于本地即拦，启动时立即检查、之后每次心跳复查。
- 安全边界：不注入进程、不读内存、不 Hook、不联网、不使用全局键盘钩子。
- 防篡改：主程序默认经 PyArmor 混淆（24 个模块中仅 `ui/main_window.py` 为明文，其余全为密文）+ `integrity.dat` 签名清单自校验（75 个运行时文件 / 104MB，HMAC-SHA256）+ 反调试。改一字节或换任一 dll 即拒绝启动；`assets` 不纳入校验，自定义曲谱不受影响。启动多约 0.35–0.5 秒。

完整安装（含驱动）、操作与冲突排查见 **[使用说明.md](使用说明.md)**。
打包：`python build_pyinstaller.py` → `python build_installer.py`（或 `python build_nuitka.py`）。
改了 `dist/` 里的文件后必须重跑 `python tools/make_integrity.py --base dist/DeltaHarmonica/_internal --exe dist/DeltaHarmonica/DeltaHarmonica.exe`，否则自校验会拦下启动。

> ⚠️ 自动化输入可能违反游戏用户协议，请自行评估；本项目仅用于游戏内娱乐演奏，不读游戏内存、不改游戏文件。

## 更新记录

### 0.2.5（2026-12-10）
- **导入的曲谱不会再丢**：导入时复制到 `%APPDATA%\DeltaHarmonica\scores\user\`，源文件被清理/移动不影响曲库；同名用户谱不再被内置包顶掉。
- **强制更新生效**：服务端改版本号即可让老客户端更新（解析 `app.version` / `update.latest` / `latest`，闸门常驻轮询）。
- **控制台**：新增 `Ctrl+Alt+W` 隐藏/显示控制台；演奏时自动收起、暂停/停止/播完自动弹回，主界面可关。
- **正式名称**：我不是琴神-航天乱不乱，鼠鼠说了算；主界面常驻免费声明。
- 安装包重建为 `DeltaHarmonica-Setup-0.2.5.exe`。

## 开源

源码以公开仓库形式发布，供查阅与二次开发：<https://github.com/WEBSEMIC/delta-harmonica>。
仓库为公开只读：任何人可克隆、阅读、提 Issue，写入权限仅限作者。
