# 头像工坊 (Avatar Workshop)

把动漫 / 插画（真人照片也行）里的人物抠出来，出透明底、方形头像、圆形头像，可选背景色。

## 功能

- 两档模型：**快速 ISNet**（约 1.1 秒/张）与 **干净 BirefNet**（约 6.8 秒/张，浅色背景更干净）
- 「保留发丝」模式：软 alpha + 边带 matte，细发丝不会被削成点
- 修边工具：魔棒（按颜色连通域）、框选、钢笔（曲线/折线），可消除也可从原图恢复
- 全屏修图（Ctrl+F）、撤销 / 重做（Ctrl+Z / Ctrl+Shift+Z）
- 输出开关：抠图 / 带底色 / 方形 / 圆形 任选，可设「每个文件 ≤ N MB」自动压
- 和「ASS 取色器」联动：点吸色自动开吸管，取完回填并切回本窗口

## 安装

- **用现成的**：从 [Releases](https://github.com/BTTLimit/AvatarWorkshop/releases) 下载 `AvatarWorkshop-v*-portable.zip`（约 146 MB，含运行时），解压即用，免装 Python。
- **从源码跑**：`pip install rembg onnxruntime pillow`，再运行 `avatar_gui.py`；首次抠图会下载模型（约 176 MB）到 `%USERPROFILE%\.rembg`。

## 使用

- 把图片拖进窗口 → 左侧列表确认 → 选形状 / 输出尺寸 / 背景色 / 输出类型。
- 点「开始抠图」，完成后点「保存全部」，结果写在原图所在文件夹。
- 要点吸色：取消勾选「取色时隐藏本窗口和命令行」，点「取色器吸色」即可对着本体取色。

<details>
<summary>详细说明（原有内容）</summary>

把图片批量抠成头像的 Windows 小工具：抠图、换背景色、方形 / 圆形、512–2048、实时预览，保存透明或带底色的 PNG。
可与 [ASS 取色器](https://github.com/BTTLimit/ASSColorPicker) 联动：从取色器吸色后自动套到底色。

![主界面](docs/main.png)
![修边 / 框选 / 钢笔](docs/refine.png)
![全屏修图](docs/fullscreen.jpg)

## 功能

- **先设置再抠图**：拖入图片只进列表，设好模型 / 保留发丝后点「开始抠图」；换设置也不会偷偷重抠
- **两种模型**：快速 ISNet（约 1 秒/张）/ 干净 BirefNet（约 7 秒/张，浅色背景、复杂图更干净）
- **保留发丝**：软 alpha + 轮廓外差值 matte，1px 细发丝也能补成连续丝；半透明边缘按背景色反混合，黑底不发白
- **手动修边**：
  - 魔棒：按颜色取连通块，消除 / 恢复（支持半透明像素）
  - 框选：拖出矩形，松开即处理
  - 钢笔：多点折线 / 平顺曲线（Catmull-Rom），控制点可拖动、可放到画面外
  - 缩放 / 适应 / 右键拖动、Ctrl+F 全屏修图、图片边界框
  - 撤销 Ctrl+Z / 重做 Ctrl+Shift+Z，工具栏也有按钮
- **背景色**：色块 / 调色板 / 颜色框粘贴 /「取色器吸色」/ 透明 / 白底
- **形状与尺寸**：方形 / 圆形，512 / 768 / 1024 / 2048
- **输出开关**：抠图（透明）/ 带底色 / 方形头像 / 圆形头像，只存勾选的
- **体积上限**：每个文件 ≤ N MB（0 = 不限）；超限先 PNG 优化，再逐步缩小，必要时量化
- **保存结果在窗口内**：按钮下方显示「✓ 已保存 N 个文件 + 路径」，不弹窗
- **取色器联动**：点「取色器吸色」自动进吸管；取到颜色自动套色；取消也会恢复窗口
- **Esc 一键关闭**：头像工坊 + 取色器一起关；**无 cmd 窗口**（pythonw 启动）

## 快速开始

1. 到 [Releases](https://github.com/BTTLimit/AvatarWorkshop/releases) 下载 `AvatarWorkshop-v1.9.6-portable.zip`（约 470MB，含 Python 运行时）。
2. 解压，双击 `头像工坊.bat`（或压缩包里的快捷方式）。
3. 拖图片进窗口，先设「模型 / 保留发丝」，点「开始抠图」。
4. 调背景色 / 形状 / 尺寸，按需勾选「输出」和体积上限，点「保存全部」。

首次运行会下载抠图模型（约 176MB）到 `%USERPROFILE%\.rembg`，之后离线可用。

> 不想下载 470MB？用下面的「源码运行」也可以，需要自己装 Python 依赖。

## 与「ASS 取色器」的联动

两个软件是独立程序，通过 **本机回环 HTTP + 剪贴板 + 一个状态文件** 协作，不写注册表。
取色器那边的实现细节见 [ASSColorPicker 的 README](https://github.com/BTTLimit/ASSColorPicker#与头像工坊的联动)。

### 1. 从本工具启动取色器

点「取色器吸色」时执行：

```text
ASSColorPicker.exe --pick            # 勾选“取色时隐藏本窗口和命令行”（默认）
ASSColorPicker.exe --pick --keep-app # 未勾选，保留头像工坊本体
```

- 取色器没有运行：启动器起在 `127.0.0.1:47823`，打开页面 `?pick=1`，350ms 后自动开吸管。
- 取色器已经在运行：发 `POST /api/request-pick[?keepApp=1]`，页面轮询到就自动开吸管，不会再开第二个窗口。

### 2. keep-app：不隐藏本体

- 勾选「取色时隐藏本窗口和命令行」：启动器不传 `--keep-app`，放大镜会隐藏头像工坊、命令行和取色器。
- 取消勾选：传 `--keep-app`，放大镜只隐藏取色器，**头像工坊保持可见**，可以直接吸本体预览窗口里的颜色。

### 3. 取色结果

放大镜左键取色后把 `HBBGGRR` 写入剪贴板。本工具常驻监听剪贴板（0.2 秒一次）：

- 带标记的写法（`#RRGGBB` / `HBBGGRR` / `rgb(...)`）随时认；
- 裸 6 位十六进制只在本次开过取色器之后才认，避免误触；
- 读到颜色立刻套到底色并刷新预览。

### 4. 取消也恢复

取色器每次取色会写 `%LOCALAPPDATA%\ASSColorPicker\pick-state.json`：

```json
{"picking": true,  "seq": 3, "t": 639326656405057075}
{"picking": false, "seq": 3, "result": "canceled", "t": 639326656405057999}
```

本工具点吸色后每 400ms 读一次：`t` 变化且 `picking=false` 就恢复窗口并置顶。
所以放大镜里按 Esc / 右键取消，头像工坊也会自动弹回来，不用等 90 秒超时。

### 5. Esc 一键关闭

- 头像工坊窗口里任意位置按 Esc：关自己，并调用 `close_color_picker()` 把取色器一起关掉。
- 取色器窗口里按 Esc（没开弹窗）：取色器发 `/api/close-all`，启动器向标题含 `头像工坊`（兼容旧名 `抠头像`）和 `ASS 取色器` 的窗口发 `WM_CLOSE`，两边一起关。
- 全屏修图里按 Esc：先取消选区 / 退出全屏，再按一次才关。

### 6. 窗口标题与路径

- 本工具窗口标题：`头像工坊 vX · 背景调色 + 预览`（旧名 `抠头像` 也兼容）。
- 取色器窗口标题：`ASS 取色器 · Aegisub 颜色代码`。
- 取色器路径写在 `avatar_cutout.py` 顶部：

```python
PICKER_EXE = r"C:\Software_Portable\ASScolorPicker\ASSColorPicker.exe"
```

取色器装在别处时改这一行即可；不需要联动可以忽略。

### 7. 数据位置

| 路径 | 内容 |
| --- | --- |
| `%USERPROFILE%\.rembg` | 抠图模型缓存 |
| `%LOCALAPPDATA%\ASSColorPicker\pick-state.json` | 取色状态（本工具读取） |
| 原图所在文件夹 | 默认输出目录（原图在桌面时输出到「下载」） |

## 源码运行

需要 Windows + Python 3.10+（推荐 3.12，官方安装包自带 tkinter）。

```powershell
pip install -r requirements.txt
python avatar_gui.py
```

首次运行同样会下载抠图模型。把图片拖进窗口，点「开始抠图」即可。

> 便携版自带 `runtime/`（约 470MB），源码仓库不包含它；发布包在 Releases。

## 目录

```text
avatar_gui.py       图形界面（抠图 / 调色 / 预览 / 修边 / 输出 / 取色器联动）
avatar_cutout.py    抠图与头像生成算法、发丝 matte、反混合、剪贴板取色
头像工坊.bat        便携版启动入口（pythonw，无 cmd）
使用说明.txt        面向使用者的说明
requirements.txt    Python 依赖
示例/原图.png       测试图
docs/screenshot.png README 截图
```

## 版本

- **v1.9.6** 输出开关（抠图/带底色/方形/圆形）+ 每文件体积上限（0=不限）
- v1.9.5 修边画布图片边界框；半透明边缘改用背景色反混合，黑底发丝不再发白
- v1.9.4 拖入后先等「开始抠图」；低倍率双层快速平移（0ms/帧）；钢笔控制点可拖、可放画面外；重做 Ctrl+Shift+Z
- v1.9.3 框选矩形、钢笔折线/曲线选区；Ctrl+F 全屏修图
- v1.9.2 修边画布用当前背景色；魔棒支持半透明像素
- v1.9.1 保留发丝开关（软 alpha + 差值 matte）
- v1.9.0 两处 mask 修复（边缘外人、补洞白块）；快速/干净模型切换；手动修边
- v1.8.2 保存完成不弹窗，结果与路径显示在窗口内
- v1.8.1 取消勾选「取色时隐藏本窗口」时，放大镜不再隐藏本体（keep-app）
- v1.8.0 改名「头像工坊」（原名「抠头像工具」）
- v1.7 取色器自动进吸管；取消吸色也恢复窗口；任意窗口 Esc 关闭全部；pythonw 去 cmd
- v1.6 取色完成后窗口自动置顶
- v1.5 取色时临时隐藏抠图器与命令行
- v1.4 剪贴板实时套色；关窗自动关取色器
- v1.0–v1.3 ISNet-anime 抠图、自动裁头、方形/圆形头像、统一界面

## 许可

MIT，见 [LICENSE](LICENSE)。

</details>
