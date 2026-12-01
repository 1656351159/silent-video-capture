# silent-video-capture

> **并发静默浏览器视频归档工具链 & Antigravity Skill**（已授权 1× 正常播放采集 · 系统级虚拟声卡防漏音硬门禁 · 无损重封装 · 5 项自动化质检 · 公私配置分离）
>
> *Concurrent silent browser video archival toolkit & Antigravity Skill for Windows — authorized 1.0× capture, fail-closed OS virtual-sink audio routing, lossless H.264 remux, and 5-point automated QC.*

---

## 合规与使用边界 / Compliance Notice

- 本项目**仅用于个人合法已授权课程/回放视频的本地离线备份**（在用户本人已登录的桌面 Chrome 会话中按 **1.0× 正常倍速**录制）。
- **严禁**用于绕过 DRM、付费墙、账号权限控制或超倍速爬虫抓取；脚本内置 `1.0×` 锁速与授权过期自动中止检测。

---

## 核心特性

1. **公私配置严格分离**：`config.example.json` 为公开模板；本机路径、允许的 CORS 域名、禁写路径护栏（`forbidden_path_segments`）与按域名映射的虚拟声卡 `origin_sink_ids` 统一放在被 `.gitignore` 忽略的 `config.local.json` 中，做到**本机开箱即用、GitHub 零敏感信息**。
2. **双层防漏音硬门禁（Fail-Closed）**：
   - `scripts/xgplayer_init.js` 预注入包装 `AudioContext`，构造时立即 `suspend()`，直到绑定非默认系统虚拟声卡（如 VB-Audio Virtual Cable / BlackHole / UU 虚拟声卡）成功后才 `resume()`；失败则自动静音并暂停媒体元素。
   - `scripts/video_recorder_inject.js` 在 `video.play()` 前强制校验非空、非 `"default"`/`"communications"` 虚拟声卡，绑定失败直接中止播放。
3. **并发平铺 + 零 Token 事件驱动轮转**：
   - Win32 Per-Monitor-V2 DPI 感知窗口平铺器（`scripts/window_manager.py` + `scripts/tile_windows.ps1`），支持 6 窗（3×2）/ 4 窗（2×2）零重叠防休眠节流。
   - LPT（最长任务优先）断点续传队列（`scripts/init_queue.py`，支持省略 `duration_sec` 自动回退页面时长）。
   - `scripts/wait_next_event.py` 本地零 Token 轮询，仅在完成、卡顿、黑屏/掉帧冻结、登录过期或磁盘告急时唤醒。
4. **无损重封装 + 5 项自动质检 + 磁盘溢出保护**（`scripts/finish_video.py`）：
   - 视频流 `-c:v copy` 无损封装 + 音频转 AAC 128k + `+faststart`；自动探测 `FFmpeg`（`FFMPEG_PATH` → `imageio-ffmpeg` → `PATH`）。
   - 5 项硬质检：分辨率匹配（短边 ≥360）、时长误差 ≤2%、音频响度 > −60 dB、多点抽帧防黑屏/防冻结 + 帧数连续性、最小文件体积阈值。
   - 主盘空间不足自动切换至 `overflow_root`（未配置溢出盘则安全失败并保留原始 `.webm` 绝不误删）。

---

## 架构概览

```mermaid
graph LR
    CFG["config.local.json (gitignored)"] -.-> PY["Python Pipeline"]
    subgraph "Desktop Chrome (chrome-devtools MCP / DevTools)"
        T["window_manager.py + tile_windows.ps1"] --> XG["xgplayer_init.js (fail-closed)"] --> REC["video_recorder_inject.js"]
    end
    subgraph "Local Server & QC"
        IQ["init_queue.py (LPT)"] --> SRV["capture_server.py"]
        REC -->|chunks / heartbeat / done| SRV
        SRV -->|async finalize| FV["finish_video.py (remux + 5-point QC)"]
        WN["wait_next_event.py + ops.py"] <--> SRV
    end
```

---

## 环境依赖

- **系统**：核心服务、重封装/质检与 JS 注入器跨平台；`window_manager.py`、`tile_windows.ps1`、`keep_awake.py` 为 **Windows 专用**。
- **软件**：Python 3.11+、Node.js（仅单测需要）、Google Chrome（≥110，支持 `AudioContext.setSinkId`）、一款系统级虚拟声卡驱动（如 [VB-Audio Virtual Cable](https://vb-audio.com/Cable/)，保持物理扬声器为系统默认输出）。

```powershell
pip install -r requirements.txt
```

---

## 快速开始

### 方式 A：作为 Antigravity / AI Agent 本地 Skill 使用（推荐）

将本仓库直接克隆到全局 Skill 目录即可生效（需同时启用 `chrome-devtools` MCP 连接本机桌面 Chrome）：

```powershell
git clone https://github.com/1656351159/silent-video-capture.git "$HOME\.agents\skills\silent-video-capture"
cd "$HOME\.agents\skills\silent-video-capture"
pip install -r requirements.txt
Copy-Item config.example.json config.local.json
```

编辑 `config.local.json`（已被 `.gitignore` 忽略，永不上传）填入你的输出目录、允许的站点 Origin 与虚拟声卡配置，然后按 `SKILL.md` 执行即可。

### 方式 B：独立命令行 + 手工 DevTools 控制台使用

1. **配置个人参数**（仅留本机）：
   ```powershell
   Copy-Item config.example.json config.local.json
   ```
   将课程清单放入 `local/lessons.json`（格式参考 `examples/lessons.example.json`，`duration_sec` 可选）。
2. **初始化队列并启动服务**：
   ```powershell
   python scripts/init_queue.py --input local/lessons.json --max-slots 6
   python scripts/capture_server.py
   python scripts/keep_awake.py stop.flag 43200
   ```
3. **首次在新域名探测虚拟声卡 `deviceId`**（Chromium 按域名加盐且未授权时返回空标签，在目标页面 DevTools Console 执行一次并点击允许）：
   ```js
   (async () => {
     const s = await navigator.mediaDevices.getUserMedia({ audio: true });
     s.getTracks().forEach(t => t.stop());
     console.table((await navigator.mediaDevices.enumerateDevices())
       .filter(d => d.kind === "audiooutput")
       .map(d => ({ label: d.label, deviceId: d.deviceId })));
   })();
   ```
4. **分配槽位并在页面 Console 注入录制**：
   ```powershell
   python scripts/ops.py assign 1 course_a_L01
   ```
   在课程页面执行 `scripts/video_recorder_inject.js` 后调用 `window.__startVideoCapture({ slot: 1, lessonKey: "course_a_L01", serverUrl: "http://127.0.0.1:18765", stagingPath: "<ops.py 输出的完整路径>", sinkId: "<上一步获取的虚拟声卡ID>" })`。
5. **查看状态与收尾**：
   ```powershell
   python scripts/ops.py status
   python scripts/wait_next_event.py --max-wait 1800
   # 全部完成后恢复系统休眠策略：
   New-Item -Path stop.flag -ItemType File -Force
   ```

---

## 配置优先级说明（`scripts/config_loader.py`）

优先级从高到低：**CLI 参数 > `CAPTURE_*` 环境变量 > `--config` / `CAPTURE_CONFIG` / 仓库根目录 `config.local.json` > 安全默认值**。

关键配置项见 `config.example.json`：
- `primary_root` / `overflow_root` / `video_subdir`：主归档盘、可选溢出盘与课程子目录。
- `staging_dir` / `allowed_roots`：原始 `.webm` 暂存目录（建议与紧凑归档盘分盘存放）。
- `forbidden_path_segments`：绝对禁止写入的路径段黑名单（大小写不敏感）。
- `cors_origins`：允许访问本地接收服务的浏览器页面 `Origin` 列表（无末尾斜杠）。
- `sink_pattern` / `origin_sink_ids`：虚拟声卡匹配正则与按域名保存的 `deviceId`。

---

## 运行自动化测试

全部测试均使用合成数据（FFmpeg `lavfi` 实时生成测试视频 + Node.js 沙箱模拟浏览器 API），不依赖任何外部个人文件：

```powershell
pytest -v
```

---

## License

[MIT](./LICENSE) © 2026 `1656351159`
