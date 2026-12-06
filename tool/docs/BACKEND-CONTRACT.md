# Backend contract (frozen 2026-12-07)

Everything below is already implemented in `romtool/`; do not change it, code against it.

## Skin

One module per image kind under `romtool/backends/`. The registry auto-imports every
module there (`romtool/backends/__init__.py:load_builtin`), so a module only has to
self-register at import time:

```python
from . import register
from ..context import RepackContext, UnpackContext

class ErofsBackend:
    kind = "erofs"
    def detect(self, path) -> bool: ...
    def unpack(self, ctx: UnpackContext) -> None: ...
    def repack(self, ctx: RepackContext) -> list[Path]: ...

backend = register(ErofsBackend())
```

`kind` is the string stored in `config/<p>_info` line 1 (`erofs`, `ext4`, `boot`,
`super`, `payload`). It must match `romtool/image.py:detect_kind` values.

`*.new.dat(.N)` + `transfer.list` and `*.br` are containers, not kinds: the pipeline
(`romtool/pipeline.py`) unwraps them before detection and re-applies them after
repacking, so a backend never sees one.

## Contexts (`romtool/context.py`, frozen dataclasses)

UnpackContext: `image` (the file to read), `name` (partition name), `tree_dir`
(`<project>/<name>`, the tree to create), `config_dir` (`<project>/config`),
`project_root`, `tools` (Toolbox), `log` (logging.Logger), `dry_run`, `wrapper`
(`dat` / `br` / empty; `write_info` records it automatically and repack re-applies it).Properties: `info_path`, `fs_config_path`, `file_contexts_path`.
Method: `write_info(kind, **fields)` - writes `config/<p>_info` atomically.

RepackContext: `name`, `kind`, `tree_dir`, `config_dir`, `project_root`, `out_dir`
(`<project>/out`), `tools`, `log`, `dry_run`, `compress` (erofs algorithm,
default `lz4hc`), `compress_level` (default 8), `info` (dict of what unpack put
after line 1 of `_info`, e.g. `block_size`, `mount_point`).
Properties: `fs_config_path`, `file_contexts_path`.

## Metadata files (AOSP format, must survive a round trip)

- `config/<p>_info` - line 1 = kind, then `key=value` lines.
- `config/<p>_fs_config` - `<path> <uid> <gid> <mode>` with mode in octal with a
  leading 0, path relative to the partition root, no leading slash, except the
  root entry, which carries the partition name as a prefix (`system/lost+found 0 0 0700`)
  (see a real file: `roms/PLK110/RT_C.76 17.0.0/config/my_bigball_fs_config`).
- `config/<p>_file_contexts` - `<regex> <selinux context>` per line, regex is a
  full path with a leading `/` (real sample:
  `roms/PLK110/RT_C.76 17.0.0/config/my_bigball_file_contexts`).
- `config/<p>_info` for boot images stores `kind=boot` and `cmdline`/`board` when known.

Unpack owns all three files for its partition. Repack refuses to run when
`_fs_config` or `_file_contexts` is missing (`Project.require_metadata` raises
MetadataMissing before the backend is called).

## Tools

`ctx.tools.run(name, args, cwd=None, check=True, env_extra=None, timeout=None)`
returns `subprocess.CompletedProcess`, never goes through a shell, and raises
`ExternalToolFailed(tool, code, tail)` when `check=True` and the exit code is not 0.
Names available in `runtime/tools.json` (paths are resolved for you, do not hardcode
directories): `7za`, `brotli`, `busybox`, `debugfs`, `dump.erofs`, `e2fsck`,
`e2fsdroid`, `e2fstool`, `erofs-rs`, `ext2simg`, `extract.erofs`, `fsck.erofs`,
`img2simg`, `lpmake`, `lpunpack`, `mke2fs`, `mkfs.erofs`, `resize2fs`, `simg2img`,
`tune2fs`.

`tools.json` version facts: erofs-rs 0.1.0 (self-built), mkfs/fsk/dump.erofs 1.6
(cygwin), mke2fs/debugfs/e2fstool 1.46.6 (cygwin), lpmake/lpunpack/simg2img
(cygwin, 64-bit), 7za 26.06, brotli 1.2.1, busybox 1.39.0.

## Ground rules

1. No new third-party dependencies beyond what `.venv` already has (protobuf,
   zstd, brotli, bsdiff4, httpx, enlighten, payload_dumper).
2. Windows only, Python 3.12, paths contain spaces - always pass argument lists,
   never build command strings.
3. Fail loud: raise `RomToolError` subclasses from `romtool/errors.py`; never `sys.exit`,
   never `os.kill`, never swallow a non-zero exit code.
4. Every number that a real device needs (block size, mount point, partition
   group) comes from the image or from `ctx.info`, never from a hardcoded
   constant - except the reproducible build timestamp, which is
   `1230768000` (2009-01-01, the AOSP build epoch) and lives in one
   named constant per module.
5. Unpack must be re-runnable: delete/replace the tree it owns, never touch
   another partition's files.

## Verification

```
cd <仓库根>\tool
.venv\Scripts\python.exe -m compileall -q romtool
.venv\Scripts\python.exe -m romtool detect <file>
.venv\Scripts\python.exe -m romtool tools verify
.venv\Scripts\python.exe -m pytest tests -q
```

The tool lives in `<repo>\tool\`, the data in `<repo>\roms\`.
Real inputs to test against live under `roms\<model>\...`; make your own throwaway
project inside `roms\.tmp-<yourname>\` and delete it when done.
## `_info` fields actually in use (recorded after implementation)

Unpack owns these; repack reads them back through `ctx.info` and must not invent
values. Keys are snake_case, values are plain strings (integers stay bare digits).

- `wrapper` (written by the pipeline, not by a backend): `dat` or `br` when the image
  arrived inside a container. Repack puts the container back afterwards
  (`<name>.img.br`, or `<name>.new.dat` + `<name>.transfer.list`); `quality` sets the
  brotli level and defaults to 3.
- erofs: `block_size`, `mount_point` (partition name, no leading slash),  `pcluster_size` (physical cluster size, omitted for uncompressed images; repack
  passes it as `-C` or the rebuilt image will not fit), `size` (source image length).
- ext4: `block_size`, `inode_size`, `mount_point` (with leading slash, from the
  superblock's `s_last_mounted`), `size` (source image length), `fs_size` (the
  length the ext4 superblock itself claims - usually a little shorter than the
  file, the rest being padding or AVB).
- boot: `imgtype` (boot / vendor_boot), `header_version`, `page_size`, `os_version`,
  `os_patch_level`, `payload_size` (image pages end, AVB excluded), `image_size`
  (partition length), `cmdline`, `avb` (`vbmeta`, `vbmeta+footer`, or absent).
- super: `mode` (a_only / ab / vab), `metadata_size`, `slots`, `group`,
  `groups`, `group_map`, `block_size`, `super_size`, `partitions`.

`size` means the same thing in every filesystem kind: the original partition length (the
image file's own length, which is what an LP partition entry carries). ext4 keeps
`fs_size` beside it so mke2fs starts from the filesystem's geometry instead of
guessing from the padding.
Repack pads its output back to that length when the freshly built image is smaller,
so a rebuilt super keeps the partition table the device expects; it keeps the built
size and warns when the tree grew past it. Legacy projects without `size` keep the
old shrink-to-fit behaviour.

boot and super images carry no filesystem, so their `_fs_config` / `_file_contexts`
are written empty - they exist only because `Project.require_metadata` gates every
repack path.