# rootfs-builder

`rootfs-builder` 是一个面向嵌入式固件的 Debian/Ubuntu rootfs 构建框架。当前仓库的
默认目标是 Debian 13 Trixie arm64，并按 lichee Debian 的 base 固件思路准备了
Allwinner overlay、Wi-Fi/BT firmware 和本地 `.deb` 包。prebuilt base rootfs 由
构建命令在本地生成，可用于分发，但不由 Git 跟踪。

构建过程本身不调用 `sudo`。宿主机需要预先安装 mmdebstrap、QEMU binfmt、user
namespace 所需工具和文件系统工具。

## 当前状态

- 默认设备入口：`devices/demo-arm64/device.yaml`
- Debian rootfs profiles：`configs/debian/trixie/{base,xfce,gnome3,kde}.yaml`
- Ubuntu Noble profiles：`configs/ubuntu/noble/{base,xfce,gnome3,kde}.yaml`
- Ubuntu RISC-V 示例：`devices/demo-riscv64/device.yaml` 复用 `configs/ubuntu/noble/base.yaml`
- 默认 base 生成路径：`prebuilt/debian/trixie/base/arm64/rootfs.tar.zst`
- lichee overlay：`overlays/lichee/{base,debug,firmware}`
- 本地包目录：`packages/<source>/<group>/<arch>/*.deb`
- 构建输出：`out/dist/`、`out/logs/`、`out/perf/`、`out/work/rootfs-builder/`

`docs/lichee-debian` 只作为本地参考目录保留在工作区并被 `.gitignore` 忽略；实际参与
构建的 overlay、firmware、packages 已经拷贝到仓库外层目录。`prebuilt/` 是本地生成
目录，已被 `.gitignore` 忽略。

## 构建流程

```text
mmdebstrap bootstrap
        │
        ▼
prebuilt/<distribution>/<suite>/<profile>/<arch>/rootfs.tar.zst
        │
        ▼
namespace + chroot + overlay + firmware + hooks + local packages
        │
        ├──► out/dist/*-custom.tar.zst
        └──► out/dist/*-custom.img
```

每个产物都会生成：

- `*.sha256`
- `*.manifest.json`
- `*.build.log`
- `*.perf.json`
- `*.packages.txt`，仅压缩包
- `*.config.yaml`，仅压缩包，已脱敏

## 快速开始

安装宿主依赖：

```bash
bash scripts/install-host-deps.sh
```

等价的核心依赖：

```bash
sudo apt update
sudo apt install -y \
  mmdebstrap uidmap qemu-user-static binfmt-support \
  debian-archive-keyring ubuntu-keyring \
  zstd xz-utils e2fsprogs python3 python3-venv python3-yaml
sudo update-binfmts --enable qemu-aarch64
sudo update-binfmts --enable qemu-riscv64
```

Ubuntu 24.04 默认可能通过 AppArmor 限制未受约束程序创建 user namespace。专用构建机
或 VM 上可临时放开：

```bash
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
```

安装或刷新 CLI，并检查配置：

```bash
make install
.venv/bin/rootfs-builder doctor -c devices/demo-arm64/device.yaml
.venv/bin/rootfs-builder validate -c devices/demo-arm64/device.yaml
```

不带任何参数运行会进入交互选择：先选设备，再选 rootfs 发行版、profile 和动作。
交互模式以 `device.yaml` 的 `rootfs` 作为设备支持列表，同时会扫描 `configs/`
下的其它 rootfs 配置；不在支持列表里的项会标红为 `unsupported`，但仍可选择。

如果已有旧的 `.venv`，改动 `pyproject.toml` 或 Python 包名后需要刷新 editable install：

```bash
.venv/bin/pip install -e .
```

完整构建 Debian arm64：

```bash
.venv/bin/rootfs-builder -v build -c devices/demo-arm64/device.yaml \
  --rootfs-distribution debian --rootfs-profile base
```

只重建 base rootfs：

```bash
.venv/bin/rootfs-builder -v bootstrap -c devices/demo-arm64/device.yaml \
  --rootfs-distribution debian --rootfs-profile base --force
```

基于已分发的 base 执行定制：

```bash
.venv/bin/rootfs-builder -v customize \
  -c devices/demo-arm64/device.yaml \
  --rootfs-distribution debian --rootfs-profile base \
  --base prebuilt/debian/trixie/base/arm64/rootfs.tar.zst \
  --force
```

只生成 sparse ext4 镜像：

```bash
.venv/bin/rootfs-builder -v image \
  -c devices/demo-arm64/device.yaml \
  --rootfs-distribution debian --rootfs-profile base \
  --rootfs prebuilt/debian/trixie/base/arm64/rootfs.tar.zst \
  -o out/dist/debian-base.img \
  --force
```

开发环境中也可以不安装 CLI，直接运行模块入口：

```bash
PYTHONPATH=src python3 -m builder validate -c devices/demo-arm64/device.yaml
```

## 仓库结构

```text
configs/<dist>/<suite>/   按发行版和 suite 分类的构建配置
devices/<device>/         设备定义、设备私有 overlay 和私有 .deb
hooks/                    pre-overlay、post-overlay、chroot hooks
overlays/lichee/          已拷出的 lichee base/debug/firmware overlay
packages/common/<group>/<arch>/
                          默认本地二进制包源
packages/<dist>-<suite>/<group>/<arch>/
                          指定发行版/suite 的本地二进制包源
prebuilt/<dist>/<suite>/<profile>/<arch>/
                          本地生成的可分发 base rootfs 及 sidecars，Git 忽略
out/dist/                 定制压缩包和 ext4 镜像
out/logs/                 可独立归档的完整构建日志
out/perf/                 构建阶段耗时 JSON
out/work/rootfs-builder/  构建临时工作目录，失败时可保留用于排查
src/builder/              Python 实现
tests/                    单元测试和可选集成测试
```

源码按职责分层：

```text
src/builder/
  cli.py                  命令行入口，console script 仍是 rootfs-builder
  build/                  bootstrap/customize/image/build 编排
  core/                   配置、命令执行、错误和工作目录工具
  inputs/                 device packages、overlay、firmware、hooks
  artifacts/              archive、cache、metadata、perf、ext4 image
  runtime/                宿主能力检查和 chroot worker
```

## Debian arm64 默认目标

`devices/demo-arm64/device.yaml` 的 `debian/base` 当前不是最小 rootfs，而是 Trixie 版本的 lichee base 固件：

- `components` 包含 `main, contrib, non-free, non-free-firmware`
- `packages.base` 包含系统工具、网络、蓝牙、音频、图形、GStreamer 运行环境等基础包
- 禁用 APT recommends/suggests，避免无控制膨胀
- 启用 `allwinner.service`、`awwifibt.service`、`sunxi-debug-tools.service`
- chroot hook `20-lichee-base.sh` 设置 guest/root、sudo、fstab、systemd、lightdm
- 输出目录统一在 `out/` 下，prebuilt 单独在 `prebuilt/`

Trixie 与 bullseye 包集不完全兼容。已剔除或替换的典型项包括 `initscripts`、
`cpufrequtils`、`ntpdate`、`python-setuptools`、`crda` 等。

同目录下还有三个桌面分发配置：

- `xfce.yaml`：在 base 包集上加入 `task-xfce-desktop` 和 `lightdm`
- `gnome3.yaml`：在 base 包集上加入 `task-gnome-desktop` 和 `gdm3`
- `kde.yaml`：在 base 包集上加入 `task-kde-desktop` 和 `sddm`

它们的桌面包放在 `packages.base` 中，执行 `bootstrap` 会生成独立的可分发压缩包，例如
`prebuilt/debian/trixie/xfce/arm64/rootfs.tar.zst`。

## device.yaml

设备文件负责引用 overlay、firmware 和本地包，不再通过 Allwinner XML 间接描述包：

```yaml
version: 1
name: my-board
architectures: [arm64]

rootfs:
  debian:
    default: base
    profiles:
      base: configs/debian/trixie/base.yaml
      xfce: configs/debian/trixie/xfce.yaml
      gnome3: configs/debian/trixie/gnome3.yaml
      kde: configs/debian/trixie/kde.yaml
  ubuntu:
    default: base
    profiles:
      base: configs/ubuntu/noble/base.yaml
      xfce: configs/ubuntu/noble/xfce.yaml
      gnome3: configs/ubuntu/noble/gnome3.yaml
      kde: configs/ubuntu/noble/kde.yaml

overlays:
  layers:
    - path: overlays/lichee/base
      name: lichee-base
    - path: overlays/lichee/debug
      name: lichee-debug

firmware:
  path: overlays/lichee/firmware
  wifi: [PACKAGE_AIC8800_SDIO_FIRMWARE]

packages:
  install_mode: install       # install | unpack
  device: []
  refs:
    - path: xserver/arm64/xserver-xorg-mesa-g57_*.deb
      source: debian-bullseye
      install: first-boot
      priority: 1
      category: xserver
    - path: chromium/arm64/*.deb
      install: first-boot
      priority: 2
      category: chromium
    - path: ethernet/arm64/*.deb
      install: select
      category: ethernet
```

规则：

- `overlays.layers` 按顺序应用，最后应用 `devices/<device>/overlays`
- `architectures` 是设备支持的目标架构；rootfs profile 不再写架构
- `rootfs` 是设备支持的 rootfs 选项；交互模式也会显示未支持的 `configs/` 配置，缺失或未支持的项会标红但仍允许选择
- `firmware.path` 指向 lichee 风格 `overlay-firmware`
- 旧 SDK 的 `firmware.sh` 如存在会被排除，`wifi-firmware/` 不会直接铺到 rootfs
- `firmware.wifi` 选择的固件会复制到 `/lib/firmware`
- `packages.refs[].path` 相对 `packages/<source>/`
- `packages.refs[].source` 默认是 `common`；指定发行版/suite 时使用类似 `debian-bullseye`、`debian-trixie` 的目录名
- 包目录约定是 `packages/<source>/<group>/<architecture>/`，例如 `packages/common/chromium/arm64/`
- `packages.device` 相对 `devices/<device>/packages`

当前从 `docs/lichee-debian/packages/arm64` 拷出的包集放在
`packages/debian-bullseye/<group>/arm64/`。如果后续补 trixie 版 deb，应放到
`packages/debian-trixie/<group>/arm64/`，并在设备 YAML 里把对应条目的 `source` 指向
`debian-trixie`。

本地 `.deb` 会被读取 `Package`、`Version`、`Architecture` 并记录 SHA-256。架构必须是
目标架构或 `all`，同名包不能重复选择。

安装动作：

- `install`：构建期在目标 rootfs chroot 中用 APT 安装，解析依赖并执行 maintainer scripts
- `unpack`：构建期执行 `dpkg --unpack`
- `first-boot`：只复制到 `/packages/first-boot/<priority>/`
- `select`：只复制到 `/packages/select/`

`first-boot` 和 `select` 不会在 PC 构建机上直接安装。它们用于目标机首启脚本或人工选择流程；
如果要构建期安装，应显式改成 `install` 或 `unpack`。

## Overlay 和 hooks

Overlay 以 rootfs `/` 为根复制。例如：

```text
devices/my-board/overlays/usr/local/bin/my-app
```

会生成：

```text
/usr/local/bin/my-app
```

安全限制：

- 拒绝 `..` 逃逸路径
- 拒绝逃逸 rootfs 的符号链接
- 拒绝特殊设备文件
- 拒绝破坏 merged-usr 符号链接的目录写入
- 基础系统中 `/lib` 指向 `/usr/lib` 时，应把文件放到 overlay 的 `usr/lib/`

Pre/post hooks 在宿主 namespace 内运行，环境变量：

```text
ROOTFS
ROOTFS_DISTRIBUTION
ROOTFS_SUITE
ROOTFS_ARCHITECTURE
```

Chroot hooks 在目标架构环境中由 `/bin/sh` 按配置顺序执行。任一 hook 返回非零状态，
整次定制会失败，不发布半成品。

## 输出、日志和缓存

构建日志会实时打印到控制台，同时实时写入 `out/logs/`。构建完成后，同一份日志会复制到
制品旁的 `*.build.log`。bootstrap 阶段会额外 tail mmdebstrap 临时 rootfs 内的
`var/log/dpkg.log`，因此长时间的 arm64 `dpkg --unpack/--configure` 也能看到包级进度。
长时间没有子进程输出时，日志会每 60 秒写入 heartbeat，包含阶段名、已运行时间、空闲
时间和正在生成的输出文件大小。

CLI 自身的 warning/error/info 输出在支持 ANSI 的终端中会自动着色；写入文件的构建
日志保持纯文本，方便归档、diff 和机器解析。设置 `NO_COLOR=1` 可关闭彩色输出。

`out/perf/` 和制品旁的 `*.perf.json` 会记录：

- `mmdebstrap_install`
- `archive_extract`
- `device_overlay`
- `firmware`
- `device_deb_stage`
- `device_deb_install`
- hooks
- `archive_pack`
- `ext4_image`

APT 代理凭据、密码哈希和 SSH key 不会写入有效配置副本；hooks 内容以 SHA-256 记录。

Bootstrap 缓存键包含发行版、架构、suite、镜像、snapshot、keyring 内容、包列表、
压缩参数和构建器版本。并发构建通过文件锁共享缓存，发布制品使用原子重命名。

## 配置要点

设备入口见 `devices/`，rootfs profile 见 `configs/`。设备文件中的 overlay、firmware
和 package refs 相对仓库顶层解析；rootfs profile 中的 hooks/output 等路径相对 profile
YAML 自身所在目录解析。目标架构来自 `device.yaml` 的 `architectures`，不写在
rootfs profile 里。

```yaml
version: 1
name: tina
distribution: debian
suite: trixie
components: [main, contrib, non-free, non-free-firmware]

packages:
  base: [ca-certificates, systemd-sysv]
  additional: []

apt:
  extra_options:
    - APT::Install-Recommends "false"
    - APT::Install-Suggests "false"

output:
  prebuilt_directory: ../../../prebuilt
  directory: ../../../out/dist
  log_directory: ../../../out/logs
  performance_directory: ../../../out/perf
  work_directory: ../../../out/work/rootfs-builder
  cache_directory: ../../../.cache/rootfs-builder
  format: tar.zst
  image:
    enabled: true
    size: auto
    minimum_size: 512MiB
    free_space: 256MiB
    label: tina-rootfs
```

镜像大小为 `auto` 时，会按 rootfs 表观大小、ext4 元数据余量和 `free_space` 估算并对齐
到 MiB。固定大小不足时 `mke2fs` 会失败，产物不会发布。

使用 snapshot 锁定软件源输入：

```yaml
snapshot:
  timestamp: "2026-07-01T00:00:00Z"
  # url: https://internal-mirror.example/archive/{timestamp}/
  check_valid_until: false
```

配置 `output.source_date_epoch` 后，归档时间戳和 ext4 创建时间会使用该固定值。

## 检查和测试

检查 rootfs 压缩包：

```bash
.venv/bin/rootfs-builder inspect prebuilt/debian/trixie/base/arm64/rootfs.tar.zst
.venv/bin/rootfs-builder inspect --json prebuilt/debian/trixie/base/arm64/rootfs.tar.zst
```

运行单元测试：

```bash
make test
```

使用已生成的 arm64 base 运行真实 QEMU/chroot 本地包安装测试：

```bash
make test-integration \
  ROOTFS=prebuilt/debian/trixie/base/arm64/rootfs.tar.zst
```

## 权限与限制

- 仅支持 Linux 构建宿主
- 框架不执行 `sudo`，也不会自动注册 binfmt 或修改 sysctl
- user namespace 需要 `/etc/subuid`、`/etc/subgid` 中至少 65536 个映射 ID
- 跨架构 chroot 要求宿主提前启用对应 QEMU binfmt
- 构建时会实际执行目标 `/bin/true`，避免只检查注册文件造成误判
- Rootless 定制无法创建静态设备节点；目标启动后应由 devtmpfs/udev 提供 `/dev`
- 输出范围是 rootfs 压缩包和 sparse ext4 文件系统镜像，不包含分区表、GPT/MBR、
  bootloader 或内核
