# 第三方组件与许可证

本仓库随附下列第三方二进制与第三方源码，均为**按原样分发、未做修改**。需要这些二进制的源码时，
按下表的「上游 / 来源」取即可；我没有改动过它们的源码。许可证以各上游项目页面上的文本为准，
下表是整理结果，不构成法律意见。

`tool/runtime/tools.json` 里每个二进制的 `version` / `license` / `source` / `sha256` 是同一份事实的
机读版本，`romtool tools verify` 会用它校验文件完整性。

## 一、外部二进制（`tool/runtime/bin/`）

| 组件 | 版本 | 许可证 | 上游 / 来源 |
| --- | --- | --- | --- |
| erofs-rs | 0.1.0（本机自建） | MIT | https://github.com/ahsanihlwn/erofs-rs |
| mkfs.erofs / fsck.erofs / dump.erofs / extract.erofs | 1.6-affggh-230905 | GPL-2.0+ | https://github.com/affggh/erofs-utils_cygwin （上游 erofs-utils） |
| mke2fs / debugfs / e2fsck / resize2fs / tune2fs | 1.46.6 | GPL-2.0 | https://github.com/affggh/e2fsprogs_build （上游 e2fsprogs） |
| e2fsdroid | 1.46.6 | Apache-2.0 | 同上构建，源码属 AOSP（system/extras/e2fsprogs 之外的 e2fsdroid 工具） |
| e2fstool | 1.46.6 | 见上游 | https://github.com/affggh/e2fstool |
| ext2simg | 1.46.6 | Apache-2.0 | 同 e2fsprogs_build 构建（AOSP libsparse 工具） |
| simg2img / img2simg | aosp-legacy-cygwin64 | Apache-2.0 | AOSP `system/core/libsparse`：https://android.googlesource.com/platform/system/core/+/refs/heads/main/libsparse |
| lpmake / lpunpack | aosp-legacy-cygwin64 | Apache-2.0 | AOSP `system/core/fs_mgr/liblp`：https://android.googlesource.com/platform/system/core/+/refs/heads/main/fs_mgr/liblp |
| 7za | 26.06 | LGPL-2.1（含 unRAR 限制条款） | https://github.com/ip7z/7zip/releases/tag/26.06 |
| brotli | 1.2.1 | MIT | https://github.com/google/brotli/releases/tag/v1.2.1 |
| busybox（busybox-w32） | 1.39.0-FRP-6354 | GPL-2.0 | https://frippery.org/files/busybox/busybox64.exe |

补充说明：

- `affggh/e2fsprogs_build` 这个构建仓库在 GitHub 上标注为 GPL-3.0，而 e2fsprogs 上游是 GPL-2.0、
  AOSP 的 e2fsdroid 是 Apache-2.0。分发前请以**上游项目**的许可证文本为准，别只看构建仓库的标注。
- `simg2img` / `img2simg` / `lpmake` / `lpunpack` 的 Windows 构建在 `tools.json` 里标为
  `aosp-legacy-cygwin64`（AOSP 工具的老 cygwin 移植构建），源码对应上表的 AOSP 路径。
- `erofs` / `e2fs` / `android` 三组二进制各带一份 `cygwin1.dll`（Cygwin 运行时），必须与同目录的 exe
  一起分发。Cygwin 的许可与链接例外见 https://cygwin.com/licensing.html 。
- GPL 组件（mkfs.erofs、mke2fs、debugfs、busybox 等）随本仓库二进制分发时，源码义务由上面的上游地址
  满足；若你把这些二进制再打包进自己的发行物，请确保同样能提供对应源码。

## 二、随源码附带的第三方代码（`tool/runtime/vendor/`）

| 组件 | 来源 | 许可证 |
| --- | --- | --- |
| mkbootimg（`mkbootimg.py` / `unpack_bootimg.py` / `repack_bootimg.py` / `gki/`） | LineageOS `android_system_tools_mkbootimg`，分支 `lineage-23.0`，commit `808ecd09666ffe0ff5800f02af693abce56eb395`（见同目录 `COMMIT`，含逐文件 blob sha1） | Apache-2.0（文件头声明） |
| payload-dumper（`payload_dumper/`） | fork `5ec1cff/payload-dumper`，commit `6d4d2d3ede13c37ab84d5737396eff8276d9fbf0`，上游 `nnsee/payload-dumper`（见同目录 `COMMIT`） | 仓库内未附 LICENSE 文件，上游也未标注；使用与再分发前请自行与作者确认 |

## 三、Python 依赖

按 `tool/requirements.txt` 由 pip 安装，不随本仓库分发：`protobuf`、`zstd`（PyPI 名 `zstd`）、
`brotli`、`bsdiff4`、`httpx`、`enlighten`，以及本地路径安装的 `./tool/runtime/vendor/payload-dumper`。
各自许可证见对应 PyPI 页面。

## 四、本仓库自身

本仓库尚未声明开源许可证（默认即保留所有权利）。如果需要对外授权，请先补一个 `LICENSE` 文件。