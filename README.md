# ROMTool

Android ROM 解包 / 重打包工具。给 ColorOS / ColorOS for OnePlus 这类 OTA 包（`payload.bin`）
或已经拆出来的分区镜像做「镜像 → 目录树 → 镜像」的往返，最后按需组 super 与刷机包。
命令行与交互菜单双入口，Python 3.12 编写，外部工具全部换成开源实现。

工程布局与产物格式沿用现有的 `config/` 三件套 + 分区目录树约定，别人解到一半的工程也能直接
接管继续做；实现全部自写，不依赖任何闭源二进制。

## 能做什么

- **分解**：`ext4`、`erofs`、`boot` / `vendor_boot`（header v0–v4）、`super`（动态分区）、
  Android `sparse`。按 magic 判类型，读不懂的镜像（`vbmeta*.img`、`dtbo.img` 之类）
  跳过而不中断整条命令。
- **合成**：同样的类型倒着来，产物长度补零回原分区大小，重建的 super 分区表与设备一致。
- **`.new.dat(.N)` / `transfer.list` / `.br`**：纯 Python 读写，不再调 `sdat2img` / `brotli` CLI；分解时自动识别并解开，合成时自动放回去。
- **payload.bin**：内嵌 OTA zip 的 store-only payload 按偏移直读（不解 9 GB），可只列分区表；
  用 payload-dumper 当库在子进程里跑，只做全量提取。
- **ROM 包解压**：7-Zip 解到工程目录，读它的百分比画进度条。
- **工程管理**：新建 / 列表 / 删除（三道守卫，不带 `--yes` 只报占用）。
- **自检**：每次启动核对 20 个外部二进制的存在与 sha256（16 ms），只警告不阻断。

## 仓库结构

```
ROMTool.bat    入口：双击进菜单，带参数走命令行（转发到 tool\ROMTool.bat）
tool\
  romtool\     本体
    backends\  按镜像类型分的后端：erofs / ext4 / boot / super / payload
    cli.py menu.py   命令行与交互菜单
    pipeline.py      分解 / 合成的编排
    project.py rom.py  工程与 ROM 解压
    progress.py      进度条    tools.py  外部工具清单与定位
  runtime\     外部运行时：bin\（20 个二进制，按 dll 依赖分包）+ tools.json 清单 + vendor\（第三方 Python 源码）
  tests\       pytest
  docs\        BACKEND-CONTRACT.md（后端契约与 `_info` 字段表）
  pyproject.toml  requirements.txt  requirements-dev.txt
```

`runtime\bin\` 不能平铺：cygwin 构建必须和同目录的 `cygwin1.dll` 待在一起，所以按依赖分包——
`standalone\` 无外部依赖，`erofs\` / `e2fs\` / `android\` 各自带所需 dll。

`roms\`（ROM 包与解包工程）**不进仓库**：它是几十上百 GB 的数据，删错一次代价很大。
默认位置是仓库根旁边的 `roms\`，也可以用全局选项 `--root` 指到任意目录。

## 环境要求

- Windows 10 / 11 x64（外部二进制里有 cygwin 构建，靠同目录的 `cygwin1.dll` 运行）
- Python 3.12 及以上（`requires-python = ">=3.12"`）
- 磁盘：venv 与依赖约 200 MB，另加 ROM 与工程本身的空间

## 安装

```bat
cd tool
D:\Python\Python312\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

装完后用 `tool\ROMTool.bat ...` 跑命令（这个 bat 会把 `tool\` 加进 `PYTHONPATH`，并固定
`PYTHONIOENCODING`/`PYTHONUTF8`，中文输出不会乱码）。想要 `romtool` 这个短命令、或者想直接
`python -m romtool`，再补一步（venv 里没有 setuptools 时先装它，否则 `-e .` 会报 no module named setuptools）：

```bat
.venv\Scripts\python.exe -m pip install setuptools wheel
.venv\Scripts\python.exe -m pip install -e . --no-build-isolation
```

外部二进制随仓库提供，不用另外下载。`runtime\tools.json` 记着每个文件的版本、来源、许可与
sha256；`romtool tools list` 打清单，`romtool tools verify` 单独校验一遍。

payload-dumper 不在 PyPI 上（那边最新只有 0.3.0，没有 `--list` 与 zip 直读），源码 vendored 在
`runtime\vendor\payload-dumper\`，`requirements.txt` 用本地路径安装。

## 用法

双击 `ROMTool.bat` 进菜单：

```
主菜单    [1] 选工程   [9] 新建工程   [55] 解压 ROM   [0] 退出
工程菜单  [1] 分解   [2] 合成   [3] 提取 payload / OTA   [4] 合成 super
          [5] 删除工程   [8] 工具自检   [0] 返回
```

或者在命令行直接下命令（下面的 `roms\...` 假设数据根就在仓库根旁边）：

| 命令 | 作用 |
| --- | --- |
| `romtool detect <image>` | 只判类型并打印大小 |
| `romtool new "<名字>"` | 新建工程 `roms\RT_<名字>` |
| `romtool list [工程]` | 列工程，或列某工程里已识别的分区 |
| `romtool unpack <工程>` | 分解工程目录下的所有镜像 |
| `romtool repack <工程>` | 合成到 `<工程>\out\` |
| `romtool payload <payload.bin\|OTA.zip>` | 提取分区；`-l` 只列分区表 |
| `romtool rom <压缩包> --into <工程>` | 解压 ROM 包到工程（7-Zip） |
| `romtool delete <工程> [--yes]` | 报占用或真删 |
| `romtool tools verify\|list` | 校验 / 列出外部二进制 |
| `romtool menu` | 交互菜单（不带参数时的默认行为） |

```bat
tool\ROMTool.bat detect  roms\PLK110\C80.zip
tool\ROMTool.bat new     "A72 16.1.0"                     :: 建 roms\RT_A72 16.1.0（自动补 RT_）
tool\ROMTool.bat unpack  "roms\PKR110\RT_A43 15.0.2"     :: 分解目录下的镜像
tool\ROMTool.bat repack  "roms\PKR110\RT_A43 15.0.2"     :: 合成到 <工程>\out\
tool\ROMTool.bat payload "roms\PLK110\C80.zip" -o out -p system,product
tool\ROMTool.bat payload roms\ROM\payload.bin -l         :: 只列分区表，不需要 -o
tool\ROMTool.bat rom     roms\PLK110\C80.zip --into "RT_C80"
tool\ROMTool.bat delete  "A72 16.1.0"                     :: 只报大小，返回码 2
tool\ROMTool.bat delete  "A72 16.1.0" --yes               :: 真删
tool\ROMTool.bat list --root D:\roms                     :: 换个数据根找工程
```

细节：

- `rom` 用 7-Zip 解包，认 `.zip`/`.7z`/`.tar`/`.gz`/`.xz`/`.bz2`；工程里除 `config`/`out`
  以外已有东西就停下（要覆盖给 `--force`），磁盘不够会先报错。
- `delete` 有三道守卫：盘符根 / 一级目录、工具自己就在里面、目录里没有 `config/`
  （说明不是工程）——命中任一条都拒绝。
- `unpack` 遇到认不出的镜像打一行 `skipped` 后继续（`--only` 点名的那种才报错）；sparse
  源文件先转 raw，解出的目录按源文件名命名（`system.img` → `system/`），中间的
  `.unsparse.img` 用完即删。

## 工程布局

```
RT_<型号> <版本>/
  config/<分区>_info            第一行是类型（erofs / ext4 / boot / super），后面是 key=value
  config/<分区>_fs_config       AOSP 格式：路径 uid gid 权限
  config/<分区>_file_contexts   SELinux 文件上下文（正则）
  <分区>/                       解包出来的目录树
  out/                         重打包产物
```

工程 = 以 `RT` 开头且含 `config/` 子目录的目录。
新建工程和解包 ROM 都自动补 `RT_`，名字可以带空格和点。命令行里提到工程时 `RT_` 可以省
（`delete "A72 16.1.0"` 会找到 `RT_A72 16.1.0`），显式给绝对路径则直接操作任意目录。

那份 `_info` 是重打包的唯一依据：类型、块大小、`mount_point`、原分区长度 `size`（补零目标）、
erofs 的 `pcluster_size`、super 的 group 表……字段清单见 `tool/docs/BACKEND-CONTRACT.md`。

## 各后端怎么实现的（都有真机镜像往返证据）

- **erofs**：解包用 `erofs-rs`（纯 Rust，源码构建），它直接产出 AOSP 格式的 `fs_config` 与
  `file_contexts`；重打包用 `mkfs.erofs`，把两份元数据作为 `--fs-config-file` /
  `--file-contexts` 喂回去，宿主不需要任何 xattr 权限。证据：PKR110 的 product 分区往返后
  221 个条目大小与 sha256 全同、元数据逐行相同。真实 OPPO 镜像的物理簇是 16 KiB，
  解包把该值记进 `pcluster_size`，重打包带上 `-C 16384` 才装得回去。
- **ext4**：`e2fstool` 在本机对任何镜像都报 `Invalid argument while opening file`，所以走
  `debugfs`：`rdump` 出树、`ls -l -p` 批量取 uid/gid/mode、`ea_list` 取 `security.selinux`。
  重打包 `mke2fs` + `e2fsdroid`，标签由 file_contexts 施加。证据：ColorOS7 的 product 往返后
  `e2fsck -fn` 五遍全过，两份元数据逐行相同，5 种 SELinux 标签都还在。
- **boot / vendor_boot**：用 AOSP 的纯 Python `mkbootimg` / `unpack_bootimg`（LineageOS
  `android_system_tools_mkbootimg` 的 `lineage-23.0`，commit 与逐文件 blob sha1 记在
  `runtime/vendor/mkbootimg/COMMIT`）取代 Android Image Kitchen。证据：v1 boot.img 往返后
  boot image 本体 37,203,968 字节逐字节相同，header 文本两侧完全一致。
- **super**：`lpunpack` 拆分、`lpmake` 回包；解析 LP metadata 拿真实 group 表、槽位数与设备
  尺寸，按分区的原 group 与原 `maximum_size` 声明，不写死 `main`——OPPO / 一加的
  `qti_dynamic_partitions` 靠这个才能挂上。证据：自建 a_only / ab / vab / 多 group 夹具与
  真实混合工程，重建件的 metadata 区与原图逐字节相同。
- **payload.bin**：payload-dumper 当库、在子进程里跑（它内部会 `os.kill` 自己，差分分支还有
  上游 bug，隔离在子进程最安全）；OTA zip 里 store-only 的 payload 直接按偏移读。
- **sparse / dat / br**：纯 Python 读写。dat 与 br 不是独立后端，而是包在镜像外面的「容器」：
  分解时先把 `.new.dat(.N)` 的分段合并、把 `.br` 解压，再按里面的真实镜像类型走上面那些
  后端，`config/<分区>_info` 里记一行 `wrapper=dat|br`；合成时先出镜像，再按这行把容器放
  回去（`.br` 的压缩质量取 `_info` 的 `quality=`，默认 3）。
所有文件系统类后端都会把原分区长度记进 `_info` 的 `size`，重打包时把产物补零回该长度；
树比原分区大时保留树的尺寸并告警。

## 实现要点与刻意避开的做法

- 核心全部自写：类型识别读镜像 magic；ext4 走 `debugfs`；sdat2img / img2sdat 用纯 Python；
  不需要单独的 fspatch 步骤（`mkfs.erofs` 自己读 fs_config 与 file_contexts）；分区尺寸自行计算。
- 耗时操作有进度条：解压 ROM（读 7-Zip 的百分比）、分解、合成、`lpunpack` / `lpmake` 各一条
  原地刷新的行，超过 1 秒带已用秒数。payload 抽取不加自己的进度，直接让 payload-dumper 画
  它原本的进度条；输出被重定向时全部静默，日志保持纯文本。
- 刻意避开的做法：按第一个点截断工程名（`engineering.aging.img` 会撞车）、路径不加引号
  （带空格就失效）、退出时 `taskkill /im cmd.exe` 连带杀掉所有命令行窗口、缺元数据或缺工具
  还继续跑、`vbmeta` 之类读不懂的文件中断整条分解、sparse 源文件解出的目录名带 `.unsparse`、
  super 的 group 一律写成 `main`、设置项改错配置 key。

## 已知限制

- **AVB 不重签**：`vbmeta` 与镜像末尾的 AVB footer 会被补零，产物是未签名镜像，刷机得关掉
  校验或另外签名。
- **不做差分 OTA**：只支持全量 `payload.bin`。
- **super 只保 A 槽**：拆 super 时 `_b` 分区直接丢弃（带提示），A/B 完整信息不保留。
- Windows 上建不了设备节点与 FIFO，只能保留权限位与标签。
- 尚未在真机上验证过刷机可用性；镜像层面的往返与校验（`e2fsck`、`erofs-rs verify`、
  `unpack_bootimg --format info`、lpunpack 比对）是自动化做过且比对通过的。

## 测试

```bat
cd tool
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest tests -q
```

测试只用临时目录，不碰真实数据：镜像识别、sparse 往返、工程命名、删除守卫、progress 输出、
payload 子进程参数、工具自检、LP metadata 解析等。

## 外部工具的角色

`tool\runtime\bin\` 里 20 个二进制，被代码调用的是 8 个：

| 工具 | 用途 |
| --- | --- |
| `7za` | 解压 ROM 包（`[55]` / `romtool rom`） |
| `debugfs` | ext4 读取：`rdump` 出树、`ls -l -p` 与 `ea_list` 取 uid/gid/mode 与标签 |
| `e2fsdroid` | ext4 回包：按 fs_config / file_contexts 写元数据 |
| `mke2fs` | ext4 建空镜像 |
| `mkfs.erofs` | erofs 回包（`--fs-config-file` / `--file-contexts` / `-C` 物理簇） |
| `erofs-rs` | erofs 解包，直出 fs_config 与 file_contexts |
| `lpunpack` / `lpmake` | super 拆分与回包 |

其余 12 个**代码不调用**，留着给人手动用，改动前先想清楚：

- 校验：`e2fsck`（`e2fsck -fn` 验 ext4）、`fsck.erofs`（验 erofs）。
- 排障与备用：`dump.erofs`、`extract.erofs`（另一套 erofs 读出方式）；`e2fstool` 实测对任何
  镜像都报 `Invalid argument while opening file`，只作对照保留。
- 已被纯 Python 取代：`simg2img` / `img2simg` / `ext2simg`（sparse）、`brotli`（`.br` 走 Python
  绑定）、`resize2fs` / `tune2fs`（建镜像时直接算好尺寸与参数）。
- `busybox`：通用小程序集，当前没有调用点。

## 第三方组件

逐个组件的版本、许可证与上游地址见 **[NOTICE.md](NOTICE.md)**；下面是概览。

- `tool\runtime\bin\`：20 个外部二进制（erofs-utils 的 cygwin 构建、e2fsprogs、lpunpack /
  lpmake、7-Zip、busybox、brotli 等），版本、来源、许可与 sha256 全在
  `tool\runtime\tools.json`；许可分布大致是 Apache-2.0 ×6、GPL-2.0 ×6、GPL-2.0+ ×4、
  LGPL-2.1、MIT ×2，其余以各自上游为准。**打包分发前请逐个确认许可**，GPL 组件会约束分发方式。
- `tool\runtime\vendor\mkbootimg\`：LineageOS `android_system_tools_mkbootimg`（Apache-2.0），
  来源与逐文件 blob sha1 见同目录 `COMMIT`。
- `tool\runtime\vendor\payload-dumper\`：`5ec1cff/payload-dumper` 的修改版（fork 自上下载器项目），
  源码里没有随附 LICENSE，使用与再分发前请自行确认上游许可。commit 见同目录 `COMMIT`。
- 本仓库自身尚未声明开源许可。

## 相关文档

- `tool/docs/BACKEND-CONTRACT.md`：后端契约、`_info` 字段表、各后端的输入输出与验证步骤。
