# 真机验证报告：异度神剑 终极版（HarmonyOS NEXT / Maleoon 910）

- **日期**：2026-12-27
- **游戏**：Xenoblade Chronicles: Definitive Edition（`0100FF500E34A000`，Update `1.1.2` / `v196608`，SDK 9.3.1，Monolith 引擎）
- **测试设备**：HUAWEI Pura 70 Pro+（`HBN-AL80`，Kirin 9010 / Maleoon 910 GPU / Vulkan 1.2.309）
- **验证结论**：**无法运行（Blocked — 仅可稳定进入标题画面，进入新游戏开场 3D 场景必闪退）**

---

## 1. 打包与运行概况

| 项 | 实测数据 |
|---|---|
| **数据包产物** | `XenobladeChroniclesDefinitiveEdition.nxpk`（`14.01 GB`，输出至 `H:\packed\`） |
| **可执行模块** | `main`、`subsdk0`、`sdk`（64 位 ARM64；`main+0x6f6758` 已确认应用 Monolith `ml::Memory::Region` 递归互斥锁补丁 `mov w3, #1`） |
| **着色器翻译** | `15,332 / 15,332` 阶段全量翻译为 SPIR-V（`341.5 MB`） |
| **RomFS 资产** | `18,539` 文件，应用内导入与校验通过 |
| **标题画面表现** | 配合 `DM_VK_POLLWAIT=1`、`DM_FPS_TARGET=30`、`DM_OPMODE=0`、`DM_VK_CB_DRAWS=0` 可稳定渲染 3D 标题与 `New Game` 菜单（`14–17 fps`，均帧 `65–78 ms`；开启 `DM_VK_ZEROCOPY=1` 加载期可达 `24–27 fps`） |
| **进入新游戏结果** | **无法运行**：在开场 3D 过场首帧稳定触发 Maleoon 910 GPU 页错误重置（`DMD_HIGPU_PAGE_FAULT` → `VK_ERROR_DEVICE_LOST (-4)`） |

---

## 2. 排查定位的三类叠加问题

### 问题一（已定位原因）：Maleoon 910 硬件命令队列溢出（`DMD_HIGPU_JOB_FAIL`）

- **现象**：默认配置下进入标题或新游戏后，`<HM_GPU>` 连续报错 `cannot get cq entries.aloctd=2219 alocnt=2 rdId=2220`，约 750 ms 后驱动报 `Submit commandlist fail(13)` 并触发 GPU 重置（`DMD_HIGPU_JOB_FAIL` → `vkQueueSubmit: -4`）。
- **原因**：开场单帧包含 `~137` 个 RenderPass（仅 `~205` 次 Draw，`DM_VK_CB_DRAWS=128` 不会按 Pass 拆分），一次性提交填满 Maleoon 910 的 4096 项硬件 CQ 环形队列；若直接调 `vkQueueWaitIdle` 排空又会命中 Maleoon 阻塞等待空转（单帧 `2.5 s`）。
- **实验结论**：实验性按 Pass 分段提交（每 24 个 Pass 分段）+ 时间线信号量轮询等待（`vkGetSemaphoreCounterValue` + `usleep(200)`）可彻底消除 `cannot get cq entries` 与 `DMD_HIGPU_JOB_FAIL`，同时保持标题 `13–16 fps` 不掉速。

### 问题二（已定位原因）：非零拷贝模式下 `mprotect` 写保护与 Monolith 资源加载堆竞态

- **现象**：开启默认 `nvn_dirty_protect` 时，进入新游戏加载阶段会在不同轮次随机触发不同模块的 guest 内存损坏崩溃：
  - `xbrd`（`main+0x7b3774`）：读到损坏计数 `0x64901e03` 越界踩穿 `0xC9400000` 堆边界
  - `anmlib`（`main+0x1cf14`）：读到空指针 `addr=0x18`
  - `game_action_binding.cpp`（`main+0x471c74`）：读到空资源指针 `addr=0x2a`
  - `yvm2.c: vmStringPoolGet`：脚本字符串池断言失败 `pStr->num > no`
  - `main+0x79e678`：读到损坏尺寸 `0x6ac26c60`（1.79 GB）导致 `ml::Memory::alloc` 返回 `NULL`
  - `IDCM` 碰撞网格（`main+0x86aeb4` / `main+0x86e0e0`）：树结构损坏导致 `main+0x86e25c` 无限递归栈溢出
- **原因**：Monolith 将约 `971 MB` 的资源加载堆（`0x5dabdfa000 + 0x3cbd6000`）整体注册为 NVN 内存池；鸿蒙非零拷贝模式下，加载期间对该池并发触发 `3.4–3.8 万` 次 `mprotect(PROT_READ)` 写保护（`[fs] ReadFile ... write-protected again during the read`），与 `DevFileThread` 读写冲突。
- **实验结论**：实验性完全关闭 `nvn_dirty_protect`（`mpBegun=0`）后，两轮完整新游戏加载中 **0 次 guest 内存崩溃**，资源全部加载完成。

### 问题三（核心阻断，未解决）：开场 3D 过场首帧触发 Maleoon 910 GPU 页错误（`DMD_HIGPU_PAGE_FAULT`）

- **现象**：即使同时绕开上述问题一和问题二，游戏在完成新游戏加载、提交开场 3D 过场首帧时，Maleoon 910 仍稳定触发 `Msync do err flow begin` → `DMD_HIGPU_PAGE_FAULT` → GPU 硬件重置 → 下一次 `vkQueueSubmit` / `vk_upload_sync_2d` 返回 `VK_ERROR_DEVICE_LOST (-4)`。
- **面包屑定位（`DM_VK_CRUMBS=1`）**：多轮稳定停在首帧第 `120–126` 个 Pass，涉及带 `SBUF` 存储缓冲绑定的顶点着色器（如 `a707a7fa6f2a22f4 / 6fc1249065f9bc19`、`326774156628bda6 / d56c4e6a76b11e54`、`46891133ab233b7b / 2a8010314ec25844`）。跳过单一着色器后会在紧随其后的同类 `SBUF` 顶点着色器 Pass 再次触发页错误。
- **已排除项**（关闭或开启后仍 100% 复现 `DMD_HIGPU_PAGE_FAULT`）：
  - `DM_VK_NO_BDA=1`、`DM_VK_NO_DESC_IDX=1`
  - `DM_VK_DYN_SSBO=0`、`DM_VK_PERSIST_SET=0`
  - `DM_VK_ROBUST_BUF=1`（开启硬件 `robustBufferAccess`）
  - `DM_VK_CB_DRAWS=0`、`DM_VK_SUBMIT_SPLIT=0`
  - `DM_VK_SETSPLIT=0`、`DM_VK_RT_DUP=0`、`DM_VK_SKIP_COARSE_ZPRE=0`、`DM_VK_RT_SUB_DEPTH=0`、`DM_VK_CS_HOIST=0`、`DM_VK_UBWC=0`
  - `DM_VK_X_BATCHW=0`、`DM_VK_X_NOSETC=1`、`DM_VK_X_NODRVC=1`、`DM_VK_X_FENCES=1`

---

## 3. 后续恢复排查方向

若后续决定继续攻克本作在 Maleoon 910 上的兼容问题，建议按以下顺序推进：

1. **逐 Draw 二分定位 `DMD_HIGPU_PAGE_FAULT`**：对开场首帧第 `120–126` 个 Pass 内的单个 Draw 打印全部绑定缓冲/图像/顶点/索引参数并逐条二分，确认触发 Maleoon 910 MMU 页错误的具体 Vulkan 资源或 SPIR-V 指令模式。
2. **修复鸿蒙 `nvn_dirty` 与 `DevFileThread` 的并发竞态**：定位为何在 HarmonyOS 上 `mprotect(PROT_READ)` 写保护追踪会导致 Monolith 971 MB 内存池数据损坏，避免依赖低速全池拷贝。

> 注：本次排查期间在 `dm/gfx/` 下添加的临时诊断开关均已回滚，主干代码与补丁队列保持干净。
