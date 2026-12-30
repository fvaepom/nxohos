# 真机验证报告：Mario Party Superstars（HarmonyOS NEXT / Maleoon 910）

- **日期**：2026-12-30
- **版本**：通用 Runtime HAP（`v0.8.8` / `versionCode 2099951141`，含性能优化，基线包 `2099951120`）
- **游戏**：Mario Party Superstars（`01006FE013472000`，NintendoWare Bezel Engine 1.55，SDK `11.4.3`）
- **测试设备**：HUAWEI Pura 70 Pro+（`HBN-AL80`，Kirin 9010 / Maleoon 910 GPU / HarmonyOS `7.0.0.130` / API 26）
- **验证结论**：**Verified（真机直通 3D 蘑菇村广场，经多轮优化后稳态 25–45 fps）** — `6.0 GB`（`6,445,240,400` 字节）`.nxpk` 应用内导入成功，动态加载 `nro83` 通过，82,789 个着色器全量命中（`no program 0`）；初始基线菜单 **13–26 fps（中位 `21 fps`）** / 3D 广场 **1–5 fps（中位 `2 fps`）**（连续运行 19.4 分钟 / `2,259+` 帧零崩溃）；优化后菜单 **39–40 fps**、3D 蘑菇村广场 **25–45 fps（稳态 38–45 fps，avg `22.8–27.5 ms`，0 慢帧）**，提速超 **20×**。完整调优与根因复盘见 [POSTMORTEM-2026-12-30-MPS-FpsAndProfileCompat.md](./POSTMORTEM-2026-12-30-MPS-FpsAndProfileCompat.md)。

---

## 1. 打包与运行概况

| 项 | 实测数据 |
|---|---|
| **数据包产物** | `MarioPartySuperstars.nxpk`（`6,445,240,400` 字节 / 约 `6.0 GB`，位于 `H:\packed\`） |
| **游戏版本** | `01006FE013472000`（`nx2a-data.json` 标识 `1.0.0`，主程序 `build_id: 084917768038664585112f702c59dada`） |
| **可执行模块** | `main`、`subsdk0`、`subsdk1`、`sdk`（64 位 ARM64）+ `126` 个 NRO（实测动态加载 `nro83` 初始化正常） |
| **着色器翻译** | `82,789` 个着色器打包为 `shaders.dmsv`（`3,284.5 MB`），真机运行 `no program 0` |
| **RomFS 资产** | `1,730` 文件（`6,443,920,459` 字节），应用内导入校验通过 |
| **显示与内存** | `2844×1260` 设备屏幕 / `1920×1080` Window Texture（`fmt 43`），`footprint` 约 `1,401 MiB` |
| **音频表现** | 48 kHz 立体声正常输出（累计 `232,000` 次回调，每次 `240` 帧，平均队列 `4.0` blocks；`116 / 116` 采样窗口 **0 underrun**） |

---

## 2. 实机帧率读数

### 2.1 优化后实测（Round 14，`versionCode 2099951140` / 最终干净包 `2099951141`）

| 场景 | 优化前基线 | 优化后实测 | 关键指标 / 备注 |
|---|---:|---:|---|
| **启动与前期加载 / 菜单** | `13–26 fps`（中位 `21 fps`） | **`39–40 fps`**（`25.9 ms`） | 提交合并将 passes 从 `4,215 → 1,814` |
| **3D 蘑菇村广场（Village Square）** | `1–5 fps`（中位 `2 fps`） | **`25–45 fps`（峰值 `45 fps / 22.8 ms`）** | `frame 3900` 窗口：`p50 24.86 ms / p95 33.04 ms / GPU p50 19.46 ms`，稳态段 `0 slow (>33.3 ms)`；同步量从 `631–702 MB → 0.6–1.4 MB / 100 subs`；画面完整准确、零 `[RED]` / `FATAL` |

### 2.2 优化前长稳基线（`pid 17058`，连续 19.4 分钟）

采样进程：`pid 17058`，连续运行约 **19.4 分钟**（`host.log` `[204.667]` – `[1370.996]`，共 `771` 次每秒 `[vk] fps` 采样，零崩溃）：

| 场景 | 实测帧率 | 采样数 / 备注 |
|---|---|---|
| **启动与前期加载 / 菜单** | **`13–26 fps`（中位 `21 fps`）** | `37` 次采样 |
| **3D 蘑菇村广场（Data House 对话）** | **`1–5 fps`（中位 `2 fps`）** | `656` 次采样；奇诺比奥、奇诺比珂、诺库诺库、害羞幽灵、卡梅克、水管、水面及 UI/字体渲染完整准确，无花屏或偏色 |

---

## 3. 性能特征与优化摘要

- **基线瓶颈**：3D 广场单帧整帧 `1549.7 ms`（`submit+present 815.9 ms`，GPU `46.3 ms`），每 100 次提交同步 `copied pools 626.6–702 MB`；此外还存在 `vk_seen_buffer()` 非缓存 WC 显存逐字读、`NVN queue repla` / `dm-vk-complete` / `guest-main` 全部被调度在 `cpu0–3` 小核，以及 `mtl_wait(g_fence)` 53.3% 串行等待。
- **已落地优化**（详见 [复盘文档](./POSTMORTEM-2026-12-30-MPS-FpsAndProfileCompat.md)）：
  1. `DM_VK_SUB_COALESCE=1` 提交合并；
  2. `DM_VK_POOL_CACHED=1` + 4 KB 页级 `hot[]` / 64 KB `hot_cnt[]` + 懒分配普通 CPU DRAM `hot_ref[]` + ARM64 NEON `page_equal()`（`cool_after=200`）；
  3. `vk_seen_buffer()` 改 `HOST_CACHED` + 按帧节流 + `uint64_t` 扫描；
  4. `dm_perf_pin_fast()` 将 `vk-replay`、`vk-complete`、`guest-main` 绑定至 `cpu4–11`；
  5. `DM_VK_STAGED_SYNC=1`（`s->up` + `vkCmdCopyBuffer` 仅中转 ~7 KB 脏页），解除 CPU/GPU 串行等待。
- **优化后特征**：
  - `copied pools` 从 `631–702 MB` 降至 `0.6–1.4 MB / 100 subs`（实际每次仅 `6–14 KB`）；
  - `frame 3900` 统计：整帧 `p50 24.86 ms / p95 33.04 ms / max 39.35 ms`，`submit+present p50 19.72 ms`，GPU `p50 19.46 ms`；
  - 过场动画淡入淡出阶段仍偶见约 `500 ms` 游戏自身等待停顿（`acquire thread` 间隔 `260–330 ms`），进入可玩广场后消失。
- **基线阶段曾观察到的非致命 `[RED]` 日志**：
  - `[dm] [RED] audio: cannot listen for the default output device (status -1)`（1 次，未影响音频持续零欠载输出）；
  - `[dm] [vk] [RED] memory pool 0x5e8a640000 +0x400000 could not be zero-copy (-4): a GPU copy is refreshed before each submission (slow)`（1 次，4 MB 内存池回退 GPU 刷新）。

---

## 4. 实拍留证

- **优化后 3D 蘑菇村广场（HUD `45 FPS | 23 ms`）**：[shot_village_45fps.jpeg](../../../docs/gallery/mps/shot_village_45fps.jpeg)
- 优化前基线（Data House 对话场景）：[shot_village.jpeg](../../../docs/gallery/mps/shot_village.jpeg)
