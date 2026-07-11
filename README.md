# rootfs-builder

`rootfs-builder` 是一个面向嵌入式固件的 Debian/Ubuntu rootfs 构建框架。它支持
Debian 13（trixie）和 Ubuntu 24.04 LTS（noble），目标架构为 arm64 与
riscv64，构建过程本身不会调用 `sudo`。

框架提供三个相互独立的产物阶段：

```text
mmdebstrap bootstrap
        │
        ▼
prebuilt/<distribution>/<suite>/<arch>/*.tar.zst ──► namespace + chroot + overlay + hooks
                                                        │
                                                        ├──► out/dist/*-custom.tar.zst
                                                        └──► out/dist/*-custom.img (sparse ext4)
```

每个制品都会生成 SHA-256、JSON manifest、构建日志；压缩包还会生成软件包版本
清单和脱敏后的有效配置副本。

## 快速开始

安装 Ubuntu/Debian 宿主依赖：

```bash
bash scripts/install-host-deps.sh
```

等价的核心安装命令是：

```bash
sudo apt update
sudo apt install -y \
  mmdebstrap uidmap qemu-user-static binfmt-support \
  debian-archive-keyring ubuntu-keyring \
  zstd xz-utils e2fsprogs python3 python3-venv python3-yaml
sudo update-binfmts --enable qemu-aarch64
sudo update-binfmts --enable qemu-riscv64
```

Ubuntu 24.04 默认可能通过 AppArmor 禁止未受约束程序创建 user namespace。在专用
构建机或 VM 上，可以临时放开并在重启时自动恢复：

```bash
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
```

该设置影响整台宿主机的安全边界；共享服务器应配置专用 AppArmor profile，而不是
永久关闭限制。

安装 CLI 并检查环境：

```bash
make install
.venv/bin/rootfs-builder doctor -c configs/debian-arm64.yaml
.venv/bin/rootfs-builder validate -c configs/debian-arm64.yaml
```

完整构建 Debian arm64：

```bash
.venv/bin/rootfs-builder -v build -c configs/debian-arm64.yaml
```

完整构建 Ubuntu riscv64：

```bash
.venv/bin/rootfs-builder -v build -c configs/ubuntu-riscv64.yaml
```

## 两阶段构建

只生成可复用的预编译 rootfs：

```bash
.venv/bin/rootfs-builder -v bootstrap -c configs/debian-arm64.yaml
```

默认输出：

```text
prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst
prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst.manifest.json
prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst.sha256
prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst.packages.txt
prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst.config.yaml
```

基于预编译包执行 chroot 定制：

```bash
.venv/bin/rootfs-builder -v customize \
  -c configs/debian-arm64.yaml \
  --base prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst
```

默认同时输出定制压缩包和 sparse ext4 镜像。可用 `--no-image` 仅生成压缩包，或用
`--image-output path/to/rootfs.img` 指定镜像路径。

也可以把已有的、经过验证的 rootfs 压缩包单独转为镜像：

```bash
.venv/bin/rootfs-builder -v image \
  -c configs/debian-arm64.yaml \
  --rootfs prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst \
  -o out/dist/debian-base.img
```

第三方可信压缩包没有本框架的 manifest/checksum 时，必须显式增加
`--allow-unverified-rootfs`；定制命令对应参数为 `--allow-unverified-base`。

## 设备、overlay 和本地 Debian 包

```text
configs/                  YAML 构建配置
prebuilt/<dist>/<suite>/<arch>/
                          第一阶段的预编译 rootfs
out/dist/                 定制压缩包和 ext4 镜像
out/logs/                 可独立归档的完整构建日志
out/perf/                 各构建/安装阶段的结构化耗时
packages/
  <group>/arm64/          可由 device.yaml refs 直接引用的板级/平台包
devices/<device>/
  device.yaml             设备能力和包选择
  overlays/               直接复制到 rootfs /
  packages/               设备私有 .deb
hooks/pre-overlay/        overlay 前、宿主 namespace 内执行
hooks/post-overlay/       overlay 后、宿主 namespace 内执行
hooks/chroot/             目标 rootfs 的 chroot 内执行
```

源码按构建阶段和职责分层：

```text
src/builder/
  cli.py                  命令行入口
  build/                  bootstrap/customize/image/build 编排
  core/                   配置、命令执行、错误和工作目录工具
  inputs/                 device packages、overlay、firmware、hooks
  artifacts/              archive、cache、metadata、perf、ext4 image
  runtime/                宿主能力检查和 chroot worker
```

每个构建配置选择一个设备：

```yaml
device:
  root: ../devices
  name: my-board
```

设备默认 overlay 不再按发行版或架构分层，`devices/my-board/overlays` 的内容直接以
rootfs `/` 为根复制。例如：

```text
devices/my-board/overlays/usr/local/bin/my-app
```

会生成 `/usr/local/bin/my-app`。框架拒绝 `..` 逃逸路径、逃逸 rootfs 的符号链接、
特殊设备文件，以及会破坏 merged-usr 符号链接的目录写入。若基础系统中 `/lib` 指向
`/usr/lib`，设备应将文件放到 overlay 的 `usr/lib/`。

`device.yaml` 决定设备支持范围以及具体安装哪些公共包和私有包：

```yaml
version: 1
name: my-board
architectures: [arm64]
distributions: [debian, ubuntu]

overlays:
  layers:
    - ../../board-overlays/common
    - path: ../../board-overlays/debug
      name: debug

firmware:
  directory: ../../board-overlays/overlay-firmware
  wifi: [PACKAGE_AIC8800_SDIO_FIRMWARE]

packages:
  install_mode: install       # install | unpack
  device: [board-daemon_*.deb]
  refs:
    - path: chromium/arm64/*.deb
      install: first-boot
      priority: 2
      category: chromium
    - path: ethernet/arm64/*.deb
      install: select
      category: ethernet
    - path: xserver/arm64/xserver-xorg-mesa-g57_*.deb
      install: first-boot
      priority: 1
      category: xserver
```

`overlays.layers` 按顺序应用，最后仍会应用 `devices/<device>/overlays`。`firmware`
用于 lichee 风格的 `overlay-firmware`：普通系统文件会作为 overlay 应用，`firmware.sh`
和 `wifi-firmware/` 不会直接复制到 rootfs；`wifi` 中选择的固件会复制到
`/lib/firmware`。

选择器是相对对应包目录的文件名或 glob，每个选择器都必须至少匹配一个 `.deb`。
`device` 相对 `devices/<device>/packages`，`refs` 相对顶层 `packages/`。旧的
`common.wifi|vendor|debug` 选择器仍兼容，但新配置建议通过 `firmware` 和 `refs`
表达。安装前会读取并记录 Package、Version、Architecture、
分类和 SHA-256；架构必须是目标架构或 `all`，同名包不能重复选择。`install` 使用
chroot 内的 APT 完成解包、依赖解析和配置；`unpack` 只执行 `dpkg --unpack`。
`first-boot` 会复制到 `/packages/first-boot/<priority>/`，`select` 会复制到
`/packages/select/`，供 overlay 中的一次性启动脚本或人工流程处理。框架会在 bootstrap
中强制包含 `apt`，保证 Debian 与 Ubuntu 的行为一致。

Pre/post hooks 在 namespace 内运行，并获得：

```text
ROOTFS
ROOTFS_DISTRIBUTION
ROOTFS_SUITE
ROOTFS_ARCHITECTURE
```

Chroot hooks 在目标架构环境中由 `/bin/sh` 按配置顺序执行。任一 hook 返回非零状态，
整次定制立即失败且不会发布半成品。

## 配置要点

完整示例见 `configs/`。所有相对路径都相对于 YAML 文件自身所在目录解析。

```yaml
version: 1
name: my-product
distribution: debian       # debian | ubuntu
suite: trixie              # Debian: trixie; Ubuntu: noble
architecture: arm64        # arm64 | riscv64

packages:
  base: [ca-certificates]  # bootstrap 阶段
  additional: [locales]    # customize/chroot 阶段

device:
  root: ../devices
  name: my-board

output:
  prebuilt_directory: ../prebuilt
  directory: ../out/dist
  log_directory: ../out/logs
  performance_directory: ../out/perf
  format: tar.zst
  image:
    enabled: true
    size: auto             # 也可写 2GiB
    minimum_size: 512MiB
    free_space: 256MiB
    label: rootfs
    block_size: 4096
    reserved_percent: 0
```

自动镜像大小按 rootfs 表观大小、ext4 元数据余量和 `free_space` 估算，再对齐到 MiB。
固定大小不足时，`mke2fs` 会失败且制品不会发布。镜像通过 `truncate` 创建并由
`mke2fs -d` 填充，因此未使用区域保留为空洞。验证稀疏效果：

```bash
du -h out/dist/*.img
du -h --apparent-size out/dist/*.img
```

第一条是实际占用空间，第二条是镜像逻辑容量。

使用 snapshot 锁定软件源输入：

```yaml
snapshot:
  timestamp: "2026-07-01T00:00:00Z"
  # url: https://internal-mirror.example/archive/{timestamp}/
  check_valid_until: false
```

不指定 `url` 时，Debian 与 Ubuntu 分别使用官方 snapshot URL。普通镜像仍是默认值。
若配置 `output.source_date_epoch`，归档时间戳和 ext4 创建时间会使用该固定值。

## 日志、perf、缓存和检查

日志同时放在制品旁的 `*.build.log` 与 `out/logs/`。APT 代理凭据、密码哈希和 SSH key
不会写入有效配置副本；实际 hook 内容以 SHA-256 记录。

每个制品旁和 `out/perf/` 中都会生成 `*.perf.json`，记录 `mmdebstrap_install`、
`apt_update`、`repository_package_install`、`device_deb_install`、overlay、各类 hook、
归档和 ext4 镜像耗时。本地 `.deb` 保持一个 APT 事务以保证依赖正确，perf 事件中会
列出该事务包含的每个包及其版本和分类。

Bootstrap 缓存键包含发行版、架构、suite、镜像、snapshot、keyring 内容、包列表、
压缩参数和构建器版本。并发构建通过文件锁共享缓存，发布制品使用原子重命名。

检查压缩包：

```bash
.venv/bin/rootfs-builder inspect prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst
.venv/bin/rootfs-builder inspect --json prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst
```

运行测试：

```bash
make test
```

使用已生成的 arm64 base 运行真实 QEMU/chroot 本地包安装测试：

```bash
make test-integration \
  ROOTFS=prebuilt/debian/trixie/arm64/tina-debian-trixie-arm64-base.tar.zst
```

## 权限与限制

- 仅支持 Linux 构建宿主。
- 框架不执行 `sudo`，也不会自动注册 binfmt 或修改 sysctl。
- user namespace 需要 `/etc/subuid`、`/etc/subgid` 中至少 65536 个映射 ID。
- Rootless 定制无法创建静态设备节点；构建时绑定 `/dev`，定制制品不携带这些节点，
  目标启动后应由 devtmpfs/udev 提供 `/dev`。
- 跨架构 chroot 要求宿主提前启用对应 QEMU binfmt；构建时还会实际执行目标
  `/bin/true`，避免只检查注册文件造成误判。
- 输出范围是 rootfs 压缩包和 sparse ext4 文件系统镜像，不包含分区表、GPT/MBR、
  bootloader 或内核。
