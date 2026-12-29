# Android `scrcpy` 低延迟后端（`HIRO_DEVICE=scrcpy`）

使用官方 `scrcpy-server`（v5.0.1，Apache-2.0）在 Android 真机上建立持久 H.265 视频流与控制通道：

- **默认创建独立虚拟屏**（`new_display=720x1280/320`），无需开启开发者选项「模拟辅助显示设备」，也不依赖 `screencap -d`；
- **免安装 APK**（推单个 `scrcpy-server` 到 `/data/local/tmp/` 用 `app_process` 运行）；
- **自动唤醒与单会话复用**：
  - 启动时先建立虚拟屏（`KEYCODE_WAKEUP`、`power_on=true`、`stay_awake=true`、`SET_DISPLAY_POWER`），再在虚拟屏内拉起游戏；
  - 同一任务链（`collect-all`、`prepare_start`、`play_game`、`hiro service` 任务）或包在 `scrcpy_session()` 内的同进程多次 `open_device()` 自动复用同一后台会话，不会重复起虚拟屏；
  - 桌面育成会话独立持有：任务完成、出错、暂停、停止或后台服务退出均不关闭应用与虚拟屏；只有明确关闭游戏才释放。独立命令行任务链仅在正常完成时释放临时会话，出错或异常中断时同样保留现场。
- `screenshot()` 直接读内存最新解码帧（< 1 ms），`tap()` / `swipe()` 走持久控制 socket（~5–15 ms）。

## 模拟器不要用 scrcpy（MuMu 等）

scrcpy 后端只给**安卓真机 / 平板**用。2026-12-09 在 Windows MuMu 12 上实测（N294）：虚拟屏截图整屏白图，扫描全部失败；
虚拟屏模式开头会先关掉游戏再拉到虚拟屏，结束时又关掉游戏，主屏只剩安卓桌面，要手动重新打开游戏。

所以连到模拟器时，`HIRO_DEVICE=scrcpy` 在建虚拟屏、关游戏之前就停下，并提示改用对应的 ADB 后端：

| 模拟器 | 用这个 |
| --- | --- |
| MuMu 12 | `HIRO_DEVICE=mumu`（多开再设 `HIRO_EMULATOR_INSTANCE`） |
| 雷电 | `HIRO_DEVICE=leidian` |
| 其它（夜神、BlueStacks 等） | `HIRO_DEVICE=adb` + `HIRO_ADB` |

判断依据：adb 序列号是 `emulator-N` 或本机地址（`127.0.0.1:端口`，模拟器都这样连），或系统属性里有 `ro.kernel.qemu=1`、
MuMu / BlueStacks 等模拟器自有属性、模拟器的硬件名或品牌名、`ro.build.hv.platform`（虚拟化平台），或 CPU 是 x86（`ro.product.cpu.abi`）。
MuMu 12 会把品牌型号装成华为等真机（2026-12-09 实测 HUAWEI DCO-AL00），靠的是后两条。
经本机端口转发连接的真机、x86 的安卓设备（x86 Chromebook 的 ARC、Intel 平板等）会被误认，这时设 `HIRO_SCRCPY_EMULATOR_OK=1`。
`HIRO_SCRCPY_DISPLAY=main`（主屏模式，不建虚拟屏、不挪游戏）不受这条限制，但在模拟器上没有实测过。
`hiro doctor`（设置页「检测连接」）在这种情况下也直接给出上面的提示。

## 桌面实时预览与接管

以 `HIRO_DEVICE=scrcpy` 启动桌面客户端后，「运行状态」及对话侧栏直接显示同一 scrcpy 会话的视频，
不再等待自动操作触发截图事件。预览最多 30 fps，切换页面、任务结束、出错、暂停、停止或窗口隐藏均不会停止串流。
HTTP 预览断开时，桌面保留最后一帧并重新订阅。若底层 scrcpy 视频断开，持久会话的 Hub 会在后台另行重建视频和控制通道，保留会话地址，不会强停或重新启动游戏。
如果旧虚拟屏被 Android 释放，虚拟屏参数 `vd_destroy_content=false` 会保留应用进程并让系统尝试将其移回主屏；重连后新虚拟屏有画面不代表游戏界面已自动迁回。

「停止串流」只停止桌面接收画面，「开始串流」可恢复，不影响游戏或自动任务。命令行 `--session stop` 则先尝试关闭游戏，再结束整个 scrcpy 会话；如果游戏未能关闭，命令会报错。只想释放虚拟屏可用 `--session stop --no-close-app`。

点「手动接管」后，自动操作先停到检查点。随后可直接在预览内点击和拖动；点「继续」后，自动操作会重新识别手动操作后的页面。
任务已经出错或结束时，预览继续更新；点预览下的「接管游戏」即可操作，点「结束接管」回到只读预览。接管不会改写已结束任务的结果；如果任务结束后自动关闭游戏或助手的操作尚未执行，接管后会跳过这次自动关闭。需要恢复自动运行时启动续打任务，新任务会先收回手动控制。
横屏视频按比例完整显示，两侧或上下的留白不接受输入；画面转向后，旧尺寸的操作会被拒绝，需在新画面上重新操作。
预览和输入仅通过现有的本机认证服务访问，不开放局域网端口。

## 显式管理持久化会话（可选）

如果需要在多条独立命令行之间手工复用同一个虚拟屏（而不是每次自动启动与关闭）：

```bash
python -m hiro.devices.scrcpy --session start
python -m hiro.devices.scrcpy --session status
python -m hiro.devices.scrcpy --session stop   # 先关闭应用，再关闭虚拟屏
```

## 安装依赖

安装 Android SDK Platform-Tools，把 `platform-tools` 目录加入 `PATH`，确保终端能运行 `adb`。
在手机的开发者选项中开启 USB 调试，连接电脑后在手机上允许这台电脑调试。
运行 `--probe` 前先用 `adb devices` 确认目标设备的状态是 `device`；若显示 `unauthorized`，请解锁手机并完成授权。

```bash
pip install -e ".[scrcpy]"
# 或（普通安装时可用 HIRO_SCRCPY_SERVER 指向下载好的绝对路径）：uv pip install av
python tools/assets/scrcpy_server.py
```

## 快速实机测速（含唤醒 + 虚拟屏 + 样本帧）

默认虚拟屏测速会将游戏启动到测试虚拟屏；如果游戏已经打开，会先关闭它。要保留当前游戏现场，请使用助手的「检测连接」。

macOS / Linux（bash / zsh）：

```bash
export HIRO_DEVICE=scrcpy
# 多台设备时指定序列号或 ip:port
# export HIRO_ADB='<serial>'
python -m hiro.devices.scrcpy --probe --wait 10 --out cache/scrcpy-probe.png
```

Windows PowerShell：

```powershell
$env:HIRO_DEVICE = 'scrcpy'
# 多台设备时指定序列号或 ip:port
# $env:HIRO_ADB = '<serial>'
python -m hiro.devices.scrcpy --probe --wait 10 --out cache/scrcpy-probe.png
```

若需要直接操作主屏（例如无头平板需要跑在主屏或对比画质），设 `HIRO_SCRCPY_DISPLAY=main`；也可指定已有显示 ID（数字）。若老旧设备不支持 H.265 硬编，可设 `HIRO_SCRCPY_CODEC=h264`。

## 可选环境变量

| 环境变量 | 缺省值 | 说明 |
| --- | --- | --- |
| `HIRO_ADB` | 自动选唯一在线设备 | 设备序列号或 `ip:port` |
| `HIRO_SCRCPY_SERVER` | `cache/scrcpy/scrcpy-server-v5.0.1` | 本地 `scrcpy-server` 路径 |
| `HIRO_SCRCPY_DISPLAY` | `virtual` | `virtual`（自建虚拟屏）/ `main`（主屏 0）/ 数字显示 ID |
| `HIRO_SCRCPY_NEW_DISPLAY` | `720x1280/320` | 自建虚拟屏分辨率与 DPI |
| `HIRO_SCRCPY_CODEC` | `h265` | 视频编码：`h265`（HEVC，缺省）或 `h264` |
| `HIRO_SCRCPY_BITRATE` | `16000000` | 视频码率（bps），高码率减少小字 OCR 压缩损失 |
| `HIRO_SCRCPY_FPS` | `30` | 最大帧率 |
| `HIRO_SCRCPY_WAKE` | `1` | `1` = 连接前唤醒并保持亮屏，`0` = 关闭 |
| `HIRO_SCRCPY_START_APP` | `1` | `1` = 虚拟屏自动拉起未运行的游戏，`0` = 不自动启动 |
| `HIRO_SCRCPY_EMULATOR_OK` | 不设 | `1` = 认成模拟器也照样开虚拟屏（只给经本机端口转发连接的真机用，见上文「模拟器不要用 scrcpy」） |

游戏已在其他屏幕运行时不会自动重启；请在桌面助手点击「连接游戏」并确认重建。
