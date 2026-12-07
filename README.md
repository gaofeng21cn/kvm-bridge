<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/kvm-bridge-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/kvm-bridge-logo.webp" />
    <img src="assets/branding/kvm-bridge-logo.webp" alt="KVM Bridge Logo" width="128" decoding="async" />
  </picture>
</p>

<p align="center"><a href="./README.en.md">English</a> | <strong>中文</strong></p>

<h1 align="center">KVM Bridge</h1>

<p align="center"><strong>连接 AI Agent、人类操作员、跨品牌物理 IP-KVM 与虚拟机的通用共驾基座。</strong></p>

KVM Bridge 通过屏幕和键鼠操作获准的目标主机，目标机无需安装软件。它可独立用于跨网段隔离主机运维、BIOS 与系统安装、虚拟机自动化，也可为受控内网中的行业智能体提供远程操作底座。 [Med Auto Practice](https://github.com/gaofeng21cn/med-autopractice)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/kvm-bridge-overview-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/kvm-bridge-overview.webp" />
    <img src="assets/branding/kvm-bridge-overview.webp" alt="KVM Bridge 人机共驾架构总览" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## 工作方式

后端驱动把画面和键鼠接到本机共享网关，AI Agent 走 MCP，人类操作员走本地控制台。

- **统一驱动。** GLKVM、PiKVM、JetKVM、NanoKVM、TinyPilot、VNC 和 Mock 通过同一接口提供画面与键鼠操作。
- **本机网关。** 网关仅监听 `127.0.0.1`，用可续期的 60 秒单写入者租约协调 Agent 输入。每次输入绑定新鲜帧，并在动作前重拍比对 `guard_region`（未指定时用观察区域），画面变化超出阈值就拒绝输入。默认 `ocr_only` 只返回本地 OCR 文字和坐标，原始图像不进入模型上下文。
- **人机协同。** 浏览器预览页和原生 macOS `KVM Bridge.app` 共享同一连接，操作员可随时暂停 Agent 或接管键鼠。教学打点可导出经脱敏处理的 OCR 锚点与动作流，输入文字只记录为参数占位。

## 30 秒无硬件快速体验

准备 Git 和 `uv` 后，用内置 `mock` 合成桌面生成设备档案，并检查启动条件。已有档案时，`init` 会保留原档案。继续体验前，请确认 `doctor` 输出的后端为 `mock`。

```bash
git clone https://github.com/gaofeng21cn/kvm-bridge.git
cd kvm-bridge
uv sync
uv run kvm-bridge init --backend mock
uv run kvm-bridge doctor
```

按下节添加 MCP 服务后，调用 `kvm_connect`，打开返回的本地预览链接。试试在预览页暂停 Agent、手动点选页面，再用 `kvm_observe` 读取画面文字。

## 安装与 MCP 接入

**OPL 软件中心。** 如果当前软件源已提供 **KVM Bridge**，可搜索并安装，然后在新对话中使用其 MCP 工具。

**标准 MCP 客户端。** 把下面的配置合并到 Claude Desktop、Gemini CLI 或 Cursor 的 `mcpServers` 配置中。将两个占位路径替换为 `uv` 可执行文件和源码目录的绝对路径，保存后重新加载 MCP。

```json
{
  "mcpServers": {
    "kvm-bridge": {
      "command": "/path/to/uv",
      "args": ["run", "--directory", "/path/to/kvm-bridge", "python", "server.py"]
    }
  }
}
```

Codex 用户可用同一条 stdio 启动命令注册服务。请替换源码目录占位路径。

```bash
codex mcp add kvm-bridge -- uv run --directory /path/to/kvm-bridge python server.py
```

客户端和 CLI 如使用不同的配置环境，可在 MCP 服务的环境变量里设置 `KVM_BRIDGE_PROFILE`，指向 `doctor` 给出的档案绝对路径。

## 支持的后端配置

设备档案保存在 Git 之外，默认位于 `~/.config/kvm-bridge/device.json`，使用 `0600` 文件权限。凭据通过环境变量或私有会话引用。命令中的 `example.test` 是占位域名，实际接入时应填入获准的目标地址。 [后端与档案配置](skills/kvm-control/references/backends-and-setup.md)

| 后端 | 接入方式 | 初始化命令 |
| --- | --- | --- |
| `mock` | 内置合成桌面 | `uv run kvm-bridge init --backend mock` |
| `glkvm` | GLKVM · 证书指纹校验的直连或已授权的云会话 | `uv run kvm-bridge init --backend glkvm --host kvm.example.test` |
| `pikvm` | PiKVM · `kvmd` HTTPS 接口 | `uv run kvm-bridge init --backend pikvm --host https://kvm.example.test` |
| `jetkvm` | JetKVM · `kvmd` HTTPS 接口 | `uv run kvm-bridge init --backend jetkvm --host https://kvm.example.test` |
| `nanokvm` | NanoKVM · `kvmd` HTTPS 接口 | `uv run kvm-bridge init --backend nanokvm --host https://kvm.example.test` |
| `tinypilot` | TinyPilot · `kvmd` HTTPS 接口 | `uv run kvm-bridge init --backend tinypilot --host https://kvm.example.test` |
| `vnc` | 虚拟机或其他标准 VNC/RFB 服务 | `uv run kvm-bridge init --backend vnc --host 127.0.0.1 --port 5900` |

## MCP 工具一览

| 工具 | 职责 |
| --- | --- |
| `kvm_status` | 查询连接、后端、控制权、租约和录制状态，无需先连接设备。 |
| `kvm_connect` / `kvm_disconnect` | 取得 Agent 租约并连接目标，或断开连接、释放按键和租约。 |
| `kvm_preview` | 取回仅在本机访问的预览链接，用于观察、接管和教学打点。 |
| `kvm_observe` / `kvm_locate` | 获取当前帧 ID 和 OCR 文字框，按可见标签定位候选坐标。 |
| `kvm_click_text` / `kvm_click` | 按唯一文字锚点或原始帧的像素坐标点击，动作前核验画面。 |
| `kvm_type_text` / `kvm_keys` | 输入经校验的 ASCII 文本或组合键，异常时释放按键。 |
| `kvm_scroll` / `kvm_drag` / `kvm_wait` | 执行滚动与有界拖拽，或在本地等待文字出现、区域变化或画面稳定。 |
| `kvm_shot` | 将单张截图保存为本机 `0600` 私有文件，返回路径、SHA-256 摘要和可选 OCR。 |
| `kvm_recorder_events` | 读取教学打点生成的 OCR 锚点、区域提示和动作。 |

## 构建原生 macOS 控制台（`KVM Bridge.app`）

在 macOS 上使用 Swift 工具链测试并构建 SwiftUI 与 AppKit 控制台。构建产物位于 `dist/KVM Bridge.app`。

```bash
swift test --package-path macos
./script/build_and_run.sh --build-only
```

## 安全与开源许可

只连接获准操作的设备。设备配置、会话令牌、证书指纹和截图证据保存在仓库外的私有目录。教学事件用于本地回放或适配，分享前应检查 OCR 锚点中的敏感内容。 [安全政策](SECURITY.md)

提交前运行 `python3 scripts/public_release_check.py --clean-caches`。本项目按 Apache-2.0 开源。 [许可证](LICENSE) · [架构](docs/architecture.md)
