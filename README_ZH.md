# TikTok 直播推流码生成器 · 中文精简安全版（基于 v3.2.7）

本项目基于 [Loukious/TikTokStreamKeyGenerator v3.2.7](https://github.com/Loukious/TikTokStreamKeyGenerator/releases/tag/v3.2.7) 定制，已完成**全量简体中文本地化**、**精简 60 秒安全提醒模式**与**定时结束直播**功能，适用于在 Windows 上通过 OBS 推流至 TikTok LIVE。

---

## 核心特性

1. **全量简体中文界面**
   - 完整汉化主界面、设置弹窗（账号 / 推流 / 评论）、设备设置、扫码/浏览器登录、LIVE Studio Cookies 导入、违规申诉、直播活动中心及直播管理工具。
   - 向下兼容旧版英文 `config.json`（例如旧版 `Gaming` 分类配置可自动识别为「游戏」）。

2. **精简 60 秒安全提醒模式（极大节省 RapidAPI 签名额度）**
   - 工作区仅保留 **「直播」**（`Ctrl+1`）与 **「安全」**（`Ctrl+2`）两个标签页。
   - 已关闭实时数据统计、在线观众列表、聊天客户端、额外安全详情轮询，以及启动捐赠/更新弹窗。
   - **固定每 60 秒自动检测活跃违规**（无论窗口是否处于前台/最小化），日常轮询仅请求活跃违规接口（每分钟约 1 次签名请求，相比原版每小时节省约 97% 签名额度），并保留历史违规记录与手动「立即检测安全状态」按钮。
   - 检测到新的活跃违规时，自动触发三重提醒：**任务栏闪烁 + 系统提示音 + 非阻塞置顶弹窗**（点击「查看安全详情」可一键跳转至安全页面并处理申诉）。
   - **完整保留直播保活机制**：5 秒主播心跳、本地 FFmpeg SEI 签名代理与健康监测、桌面端 TNS 状态上报均保持正常运作。

3. **定时结束直播**
   - 在「直播设置」卡片中新增 **「定时结束」** 开关与日期时间选择器（精确到分钟，`yyyy-MM-dd HH:mm`）。
   - 开播前自动校验：若已开启定时结束且设定时间早于当前时间，将提示修改后才能开播。
   - 底部状态栏实时显示倒计时（跨「直播」「安全」页面始终可见）。
   - 直播期间到达设定时间后，自动调用 TikTok 关播接口结束直播、停止本地代理、播放提示音并弹出非阻塞提醒通知；未开播时不会误触发。
   - 设置会自动保存到 `config.json`，下次启动时若已保存的时间已过期则自动取消勾选。

4. **自动检查更新（每 3 天一次）**
   - 启动时及程序常驻运行期间，自动判断距离上次成功检查是否已满 **3 天**（`last_update_check_ts` 自动保存到 `config.json`），满 3 天后在后台静默检查 GitHub Releases 最新版本；检测到新版本时弹出中文更新提示并可一键跳转下载。
   - 也可随时通过右上角 **账号 → 检查更新…** 或右键菜单 **检查更新…** 手动立即检查。

---

## Windows 快速使用

### 方式一：源码直接运行（推荐开发/快速体验）

1. 安装 **Python 3.10 ~ 3.13（64 位）**（安装时勾选 `Add python.exe to PATH`）。
2. 将 `ffmpeg.exe` 放入项目目录下的 `bin\ffmpeg.exe`（或确保 `ffmpeg` 在系统 PATH 中）。
3. 双击运行 **`start_windows.bat`**，脚本会自动创建虚拟环境 `.venv`、安装依赖并启动中文界面。

### 方式二：本地一键打包为独立 Windows EXE（自动内置 FFmpeg）

1. 确保 Windows 已安装 Python 3.11 ~ 3.13（64 位）且网络畅通。
2. 双击运行 **`build_windows.bat`**（或在命令行执行 `build_windows.bat 3.2.7 Release`）。
3. 脚本会自动：
   - 创建 `.venv-build` 并安装 Nuitka 等编译依赖；
   - 运行全部离线单元测试；
   - 使用 Nuitka 编译独立 `.exe`，并自动下载内置 `bin\ffmpeg.exe`；
   - 执行离线冒烟测试，最终在 `artifacts\` 目录生成免安装压缩包：
     `artifacts\TiktokStreamKeyGenerator-Release-win-x86_64-3.2.7-unsigned.zip`。

### 方式三：GitHub Actions 云端一键打包 Windows EXE

将本项目推送到你自己的 GitHub 仓库后：
1. 打开仓库的 **Actions** 页面，选择 **`Build Windows Chinese Edition`** 工作流。
2. 点击 **Run workflow**（默认版本号 `3.2.7`，构建类型 `Release`）。
3. 构建完成后在页面底部的 **Artifacts** 中下载 `TikTokStreamKeyGenerator-zh-win-x64-Release-3.2.7` 解压即用（无需配置 SignPath 签名密钥，已自动内置 FFmpeg）。

---

## 开播配置步骤

1. **配置 RapidAPI 密钥**：点击右上角 **设置 → 账号**，粘贴您的 RapidAPI 密钥（点击 `?` 按钮可打开签名服务页面）。
2. **登录或导入 Cookies**：点击右上角 **账号** 菜单，可选择：
   - **扫码登录**（支持 TikTok 手机端扫码或 Windows 浏览器登录）；
   - **从 LIVE Studio 导入…**（Windows 专用，直接读取本地 TikTok LIVE Studio 账号）；
   - **导入 Cookies…**（载入浏览器导出的 `cookies.json`）。
3. **配置直播信息**：填写直播标题、选择直播分类（选「游戏」时选择游戏标签）、按需开启 **定时结束** 并设定结束时间。
4. **开始直播**：点击底部 **开始直播**，待「代理状态」提示“本地代理已就绪”后，复制下方显示的**本地推流地址**和**推流密钥**填入 OBS 即可开始推流。
5. **安全监控**：程序在后台固定每 60 秒检测一次活跃违规；如出现违规将立刻闪烁任务栏、响铃并弹窗提醒，可随时切到 **「安全」** 页面（`Ctrl+2`）查看详情或提交申诉。

---

## 运行离线测试

```bash
QT_QPA_PLATFORM=offscreen python scripts/run_tests.py
```

（Linux/macOS 开发环境可使用 `.venv/bin/python scripts/run_tests.py`。）
