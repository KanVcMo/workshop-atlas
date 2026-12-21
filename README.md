# 工坊星图 Workshop Atlas

查看 Steam 创意工坊模组的依赖关系、被依赖情况与中文简介。本地扫描，不上传任何数据。

## 启动

### 方式一：双击（推荐给朋友）

| 系统 | 双击这个文件 |
|---|---|
| macOS | `启动.command`（首次若提示无法打开：右键 → 打开 → 仍要打开） |
| Windows | `启动.bat` |

浏览器会自动打开。关闭那个终端/命令行窗口即停止服务。

### 方式二：命令行

```bash
python3 server.py          # Windows 上是 python server.py
```

然后打开 http://127.0.0.1:4173/

首次启动会自动扫描一次本机模组。**扫描只读，不会修改任何游戏或模组文件。**

## 需要装什么

只需要 **Python 3.9 或更高**，其余**零依赖**，不用 `pip install`、不用 Node、不用打包。

- macOS：系统自带 python3，通常直接可用
- Windows：到 https://www.python.org/downloads/ 安装，**安装时勾选 "Add Python to PATH"**

## 参数

```bash
python3 server.py --port 8080      # 换端口（端口被占用时用）
python3 server.py --host 0.0.0.0   # 允许局域网访问，同一 WiFi 下朋友能打开
python3 server.py --scan           # 启动前强制重扫一次
python3 server.py --no-open        # 不自动打开浏览器
```

游戏目录**自动发现**，通过 Steam 库路径查找，通常不需要手动指定。实测本机找到：
`~/Library/Application Support/Steam/steamapps/workshop/content/211820`

如果你的 Steam 装在非默认盘位，把游戏目录加入 Steam 库即可被识别。

## 它做什么

**1. 订阅管理**：把本机所有模组按标签类别铺开，图左文右，每张卡显示中文名、原文名、标签、状态、创意工坊链接。

**2. 依赖与被依赖**：列出一个模组依赖谁、被谁依赖，附字段级证据（`metadata.requires` / `metadata.includes`）。

**3. 关系图**：详情页画一跳邻域图。左边是它依赖的，右边是依赖它的。

**4. 简介翻译**：外文简介一键翻成中文，标题批量翻译并缓存，首次打开就有译文。

## 三件必须说清的事

### 没有「启用/关闭」开关，这是故意的

Starbound 的工坊模组启用状态由 Steam 订阅管理，不是文件开关。ACF 文件里**不存在** enabled/disabled 字段（实测）。强行实现只能移动或重命名游戏文件，会被 Steam 校验还原，还可能损坏存档。

所以本项目做的是**订阅管理面板**：显示状态、给出创意工坊链接、导出待处理清单，由你去 Steam 里操作。

### 「本机未找到」不是「未安装」

扫描范围是本机目录。说「未安装」等于声称我们知道它存在于工坊且未被订阅，而这个数据我们没有：`workshop.ok` 实测 100/100 为 false，Steam Web API 不返回依赖字段。

所以关系**唯一来源是模组包内字段**。不读工坊页面、不读简介、不补全、不传递。

### 依赖的两种语义不能合并

| 类型 | 字段 | 含义 | 本机实测 |
|---|---|---|---|
| 必需依赖 | `metadata.requires` | 缺了会崩 | 3 条 |
| 顺序参照 | `metadata.includes` | 只是加载顺序，缺了少联动 | 358 条 |

`includes` 这个名字起得不好，官方文档自己承认过。它表示「这些内容若装了，必须排在我之前」，**不是**「我包含它们」。界面上两者的标题与计数从不合并。

## 支持的游戏

| 游戏 | appid | 容器 | 状态 |
|---|---|---|---|
| Starbound | 211820 | `.pak` | 完整支持（本机 100 个模组） |
| Unturned | 304930 | `Config.json` | 支持（本机 12 个模组，含暂存区） |
| Garry's Mod | 4020 | `.gma` | 已实现，本机无样本 |
| tModLoader | 105600 | `.tmod` | 已实现，本机无样本 |

Unturned 有两个别处没有的特点，代码里专门处理过：

- `Config.json` 带 `//` 注释，标准 JSON 解析器会直接报错，需要先去注释；
- 只有 `RequiredWorkshopFileIds` 是机器可读的依赖字段，其余要靠正文识别。

其他游戏：Steam 没有统一依赖标准，多数模组根本没有机器可读的依赖声明。通用层只能列模组、翻译、看订阅状态，不能给依赖分析。

## 换一台电脑（迁移到台式机）

整份目录直接拷过去就能跑，不需要安装依赖、不需要重新配置。注意下面几条。

### 会变化的东西

| 项 | 换机后 | 说明 |
|---|---|---|
| Steam 安装路径 | 自动重新发现 | 走注册表 `SteamPath` + `libraryfolders.vdf`，不用手填 |
| 多磁盘库 | 自动识别 | 台式机常有 `D:` `E:` 多个库，`libraryfolders.vdf` 里有几条就认几条 |
| 模组数量 | 大幅增加 | 扫描时间随之变长（见下） |
| `data/cache/atlas.json` | **必须删掉** | 里面是旧机器的扫描结果，不删会显示旧数据 |

### 迁移步骤（两条路，选一条）

#### 路线 A：用 GitHub（推荐，不用 U 盘、不会漏文件）

仓库是公开的：<https://github.com/KanVcMo/workshop-atlas>

台式机上先装 Git（Windows 装 Git for Windows，`git --version` 能出版本即可），然后：

```bat
git clone https://github.com/KanVcMo/workshop-atlas.git D:\工坊
cd /d D:\工坊
del data\cache\atlas.json
启动.bat
```

不想装 Git 也行：打开仓库页面 → `Code` → `Download ZIP` → 解压 →
删 `data\cache\atlas.json` → 双击 `启动.bat`。效果一样。

**两台机器都改了怎么办**：在台式机上先 `git pull`，改完
`git add -A && git commit -m "..." && git push`。Mac 上下次做之前也先
`git pull`。不用管分支，都在 `main` 上。

#### 路线 B：拷目录

1. **拷贝整个目录**到台式机，路径随意（例如 `D:\工坊`）。
2. **删掉旧缓存**：`data/cache/atlas.json`。这是旧机器的扫描快照，
   留着会导致界面上显示的还是旧模组的列表。
   想保留译文缓存的话，`data/cache/translate/` 与 `titles.json` 可以留着——
   它们与机器无关。
3. **双击 `启动.bat`**（Windows）。首次启动会自动全量扫描。
4. 看界面右上角的模组总数对不对。

两条路都要删 `data/cache/atlas.json`——这一步别省。

### 首次扫描会很慢

现在这台 Mac 上是 112 个模组、1.47 秒。台式机模组多 10–50 倍的话，
按线性推算在 15 秒到 1 分钟量级。**慢的部分是逐文件 I/O，不是解析逻辑**：
Unturned 一个模组要遍历近 3000 个文件，是 Starbound 的 30 倍。

首次扫描期间界面会显示进度，不是卡死。如果实在慢得受不了，
可以先只扫一个游戏验证通路：

```bat
python server.py --scan
```

扫完之后结果缓存到 `data/cache/atlas.json`，下次启动直接读缓存，秒开。

### Windows 上专门处理过的两件事

- **控制台中文乱码**：Windows 默认代码页 GBK，打印中文可能抛
  `UnicodeEncodeError` 把进程直接终止。`server.py` 启动时会把标准输出
  强制成 UTF-8，即使 `chcp` 没生效也不会崩。
- **路径大小写与盘符**：`libraryfolders.vdf` 里 Steam 库路径是
  `D:\\SteamLibrary` 这种转义形式，解析时会还原成正常路径。

### 不要一起拷的东西

```
.server.log / .atlas-*.log      旧机器的运行日志
.atlas-*.pid / .server.pid      PID 文件，指向不存在的旧进程
__pycache__/                    字节码缓存，跨机器无意义
```

删掉不影响使用，留着可能导致「显示在运行但打不开」的误判。

## 发布到 GitHub

分两步，都不需要输密码：

1. 双击 `一键配SSH.command` — 公钥自动进剪贴板，浏览器打开添加页，点 `New SSH key`，`Cmd+V` 粘贴，保存。
2. 双击 `启动推送.command` — 自动测连通、换 SSH 地址、推送。

之后每次改完，直接双击 `启动推送.command` 就行，不会再问密码。

## 目录

```
server.py            本地 HTTP 服务 + 扫描调度 + 翻译 + 订阅读取
atlas_scanner/       扫描器（格式解析、依赖提取、图谱构建）
app/                 前端（原生 JS，无构建步骤）
data/cache/          扫描缓存与翻译缓存（已预置一份示例，首次打开即有译文）
tests/               扫描器测试
```

## 依赖

Python 3.9+，只用标准库。不需要 pip install。
前端原生 JS，不需要 npm、不需要打包。

## 隐私

所有数据留在本机。不联网的部分：扫描、依赖分析、界面渲染。
联网的部分只有两个，且都可以不用：Steam Web API（取标题/简介/封面）、翻译接口（取中文译文）。缓存命中时不发请求。

`data/cache/` 里预置的是作者本机的扫描结果，含模组标题与工坊 ID（这些本来就是公开信息），不含任何个人路径。
