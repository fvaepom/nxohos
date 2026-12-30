# 真机验证报告：FINAL FANTASY TACTICS - The Ivalice Chronicles（HarmonyOS NEXT / Maleoon 935）

- **日期**：2026-12-30
- **版本**：通用 Runtime HAP（`v0.8.8` 基线）+ 本地 FFT 运行时修复（r8fix 系列，尚未进补丁队列；见文末“说明”）
- **游戏**：FINAL FANTASY TACTICS - The Ivalice Chronicles（`010038B015560000`，Update 1.5.1 / `v524288`）
- **测试设备**：HUAWEI Mate 80 Pro（Maleoon 935）
- **验证结论**：**可玩（Playable / WIP，非 Verified）** — 标题、存档选择、世界地图、战斗、菜单均可运行；世界地图与普通战斗 60 fps；横屏支持传感器自动旋转。遗留首次进入世界地图偶发下半屏花屏、首次加载黑屏时间波动大、最重战斗受 GPU 限制约 30 fps。

---

## 1. 现状与优势

| 项 | 实测数据 / 说明 |
|---|---|
| 执行方式 | 原生 ARM64 重写执行 |
| 世界地图 | 60 fps（`fps: 60 frames/s, avg 17.0 ms`） |
| 普通战斗 | 60 fps（优化前约 30 fps） |
| 行动菜单 / 移动场景 | 约 45 fps / 约 55 fps |
| 最重战斗 | 约 30 fps；GPU 单帧约 18.6 ms 构成上限 |
| 屏幕旋转 | HAP manifest 使用 `auto_rotation_landscape`：横屏下跟随传感器在左右横屏之间自动旋转（manifest 改动见 `hashiqi12138/nxnative#2`） |
| 解码依赖 | 无宿主解码器：`.tex`、CRI Mana USM 电影、ADX 音频均由游戏自身 guest 代码执行 |

## 2. 已知问题

### 2.1 世界地图首次进入偶发花屏（未解决）

- **现象**：部分冷启动/首次进入世界地图时，地图下半部分显示彩色竖条花屏；返回标题再进世界地图必干净。复现率与时序相关（同一存档多次重启，时好时坏）。
- **数据来源**：3840×2288 BC7 图集（`nvn fmt 0x4d`，`L.size = 9,830,400`）来自 `RomFS/resources_nx/release/master/ui/ffto/worldmap/texture/ui_wm_map_uitx.tex`；`.tex` 72 字节头后的 9,830,400 字节 payload 与一次干净加载的图集内存 dump 逐字节一致。
- **加载链路**（`DM_FSLOG=1` + 页保护探针）：游戏一次 `nn::fs::ReadFile(off=72, len=9,830,400)` 把 payload 读进 256 MB 池中的 staging buffer；随后由 guest worker 线程（`0x100b Thread_0`）在 `main+0x474110` 调用 sdk 的 `memcpy`（`sdk+0x59c600` 顺序拷贝循环）一次性拷贝 9,830,400 字节到纹理池。
- **失败形态**：坏的那几次，地图首次绘制时该拷贝只完成了前 86–290 / 640 个 15 KB unit（1.3–4.5 MB；各次分别观测到 86、110、132、136、254、288/290 等），其余为确定性的池内旧残留（多次失败在 440–446、447+、512+ unit 的有效块计数完全相同），且首绘之后拷贝不再继续。
- **已排除**：页保护探针对图集中部页每帧重加读保护 2 秒，探针页只在 memcpy 经过时被写一次，之后无第二次写入；同一 `memcpy` 的登记/分类不改变结果；阻塞等待（r8fix20）会让主线程冻结且拷贝不推进；首绘改用占位图延迟上传（r8fix21）保持 60 fps 跑 6 秒，图集内容仍不再增长。因此不是宿主上传时机问题，而是 guest 侧这次拷贝本身未完成。
- **影响与绕行**：首次进入世界地图有小概率花屏；返回标题再进世界地图即可恢复干净。根因（该 memcpy 为何中途停止）仍在排查。

### 2.2 加载时间波动大

- 首次进入世界地图可能长时间黑屏（观测几十秒到数分钟），与 CPU 写纹理的页错误/页跟踪开销有关；本地 r8fix 优化已降低大部分，但加载耗时仍不稳定。

### 2.3 最重战斗帧率

- 重场景战斗 GPU 耗时约 18.6 ms/帧，受 Maleoon 935 限制约 30 fps；CPU 侧优化无法突破该上限。

---

## 3. 说明

- 本次随 `hashiqi12138/nxnative#2` 提交的是 HAP manifest 旋转修复（`landscape` → `auto_rotation_landscape`）与游戏 README 的 OHOS 进展说明；上表中的 60 fps 等运行时性能修复目前还在本地构建（`v088-src/nxnative-0.8.8`，r8fix 系列）里，尚未整理进 `dm/ohos/patches/` 补丁队列，待后续提交。
