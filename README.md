<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/kvm-bridge-logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/kvm-bridge-logo.png" />
    <img src="assets/branding/kvm-bridge-logo.png" alt="KVM Bridge Logo" width="128" />
  </picture>
</p>

<p align="center"><a href="./README.en.md">English</a> | <strong>中文</strong></p>

<h1 align="center">KVM Bridge</h1>

<p align="center"><strong>面向 AI Agent 与人类操作员的跨品牌 IP-KVM 及虚拟机通用共驾基座。</strong></p>

KVM Bridge 为物理隔离主机、工业/科研内网终端与虚拟机提供**零目标机侵入、低上下文开销、人类随时毫秒级接管**的统一控制桥。一套共享回环网关与 MCP 工具同时兼容 **GLKVM（GL-RM10 / Comet）、PiKVM（v3/v4）、JetKVM、NanoKVM、TinyPilot、标准 VNC/RFB 虚拟机** 以及零硬件开箱体验的 **Mock 合成桌面**。

## 核心特性

- **多硬件与虚拟机插件底座**：统一 `KVMBackend` 契约，不绑定单一厂商硬件；没有物理 KVM 盒子也能直接用 `mock` 或 `vnc` 跑通完整链路。
- **OCR 优先、极省上下文成本**：观察（`kvm_observe`）、定位（`kvm_locate`）、等待（`kvm_wait`）与输入动作默认仅返回本地 OCR 文字及坐标框，图片字节不塞入对话上下文。
- **动作前重拍防变与单写入者租约**：每次点击/按键前自动重拍并比对 `guard_region`（像素变化超过 0.5% 立即拒发输入）；Agent 持有 60 秒自动续期独占租约，杜绝多任务并发乱点。
- **出站视觉隐私硬护栏（`vision_policy`）**：默认 `ocr_only` 模式物理阻断原始截图流向云端模型，需要留痕时通过 `kvm_shot` 存入本机 `0600` 私有文件并返回摘要。
- **原生控制台与人工教学打点（Teaching Tap）**：浏览器预览页与原生 macOS 应用 `KVM Bridge.app` 共享同一连接，支持一键暂停 Agent、人工键鼠接管，以及开启**教学打点录制**自动导出脱敏 OCR 锚点事件流（供 [Med Auto Practice](https://github.com/gaofeng21cn/med-autopractice) 等上层智能体零手写生成声明式 Playbook）。

## 30 秒无硬件快速体验

无需连接任何真实硬件，使用内置 `mock` 合成桌面即可体验完整服务、预览与 MCP 调用：

```bash
uv sync
uv run kvm-bridge init --backend mock
uv run kvm-bridge doctor
uv run pytest -q
```

安装到本机运行环境并挂载 MCP 服务：

```bash
python3 install.py --init-mock
```

## 支持的后端配置

设备档案默认存放在仓库外的 `~/.config/kvm-bridge/device.json`（权限 `0600`，绝不写入明文密码）：

| 后端标识 | 适用硬件 / 虚拟化平台 | 初始化命令示例 |
| --- | --- | --- |
| `mock` | 内置合成交互工作站（零硬件体验与 CI） | `kvm-bridge init --backend mock` |
| `glkvm` | GL.iNet GL-RM10 / Comet（证书指纹直连或云端会话） | `kvm-bridge init --backend glkvm --host kvm-example.local` |
| `pikvm` | PiKVM v3 / v4（`kvmd` HTTPS 接口） | `kvm-bridge init --backend pikvm --host https://pikvm-example.local` |
| `jetkvm` / `nanokvm` / `tinypilot` | 兼容 `kvmd` 接口的便携 IP-KVM | `kvm-bridge init --backend jetkvm --host https://jetkvm-example.local` |
| `vnc` | QEMU / Proxmox / VMware / Linux VNC（RFB 3.8） | `kvm-bridge init --backend vnc --host 127.0.0.1 --port 5900` |

## MCP 工具一览

| 工具名 | 职责说明 |
| --- | --- |
| `kvm_status` | 只读查询连接、设备类型、控制权归属、租约状态与录制计数（不自动连接） |
| `kvm_connect` / `kvm_disconnect` | 获取租约连接目标设备，或释放所有按键与控制锁交还人工 |
| `kvm_preview` | 获取仅监听 `127.0.0.1` 的实时预览与人工暂停/教学录制页面链接 |
| `kvm_observe` / `kvm_locate` | 获取新鲜 `frame_id` 与本地 OCR 文字包围盒，定位可见标签中心坐标 |
| `kvm_click_text` / `kvm_click` | 按唯一可见文字锚点或原始像素执行受 `guard_region` 保护的点击 |
| `kvm_type_text` / `kvm_keys` | 发送经校验的 ASCII 文本或组合快捷键（自动校验 Caps Lock 并保证异常释放） |
| `kvm_scroll` / `kvm_drag` / `kvm_wait` | 滚轮、有界拖拽与本地条件轮询等待（文字出现 / 画面变化 / 画面稳定） |
| `kvm_shot` | 将单张证据画面保存为本机 `0600` 私有文件并返回路径与 SHA-256 摘要 |
| `kvm_recorder_events` | 读取人工在预览台开启“教学打点录制”后生成的脱敏 OCR 锚点步骤流 |

## 原生 macOS 控制台（`KVM Bridge.app`）

仓库 `macos/` 提供原生 SwiftUI + AppKit 桌面控制台，默认通用构建不硬编码任何本机用户路径：

```bash
swift test --package-path macos
./script/build_and_run.sh --build-only
```

## 安全与开源许可

设备配置、会话令牌、证书指纹与截图证据严格保存在仓库外受控目录。提交前请运行 `python3 scripts/public_release_check.py --clean-caches`。本项目采用 [Apache-2.0 许可证](LICENSE) 开源。

[Architecture](docs/architecture.md)
