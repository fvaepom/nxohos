# 复盘：Mario Party Superstars 性能 20×+ 优化（1–2 → 25–45 FPS）与旧 `.nxpk` `title_id` 兼容漏测分析

- **日期**：2026-12-29 ~ 2026-12-30
- **涉及游戏**：Mario Party Superstars（`01006FE013472000`，NintendoWare Bezel Engine 1.55，SDK 11.4.3，`6.0 GB` `.nxpk`，`82,789` shaders）
- **测试设备**：HUAWEI Pura 70 Pro+（`HBN-AL80`，Kirin 9010，12 逻辑核 `cpu0-11`，Maleoon 910 GPU，HarmonyOS `7.0.0.130` / API 26）
- **最终包版本**：`versionCode 2099951141`（`dmhost-signed.hap`）
- **核心改动文件**：
  - `nx2ohos/nxnative/dm/gfx/vk/gfx_vk.h`
  - `nx2ohos/nxnative/dm/gfx/vk/gfx_vk_core.c`
  - `nx2ohos/nxnative/dm/gfx/vk/gfx_vk_shader.c`
  - `nx2ohos/nxnative/dm/ohos/perf_ohos.c`
  - `nx2ohos/nxnative/dm/ohos/napi_bridge.c`
  - `nx2ohos/nxnative/dm/host/game_profile.c` & `dm/ohos/patches/host/game_profile.c.patch`
- **新增回归测试与规范**：
  - `ohos-port/host_tests/t_ohos_host_units.c`
  - `nx2ohos/nxnative/dm/tools/test_game_profile.py`
  - `AGENTS.md`（第 5.0 节新增"测试回归与漏测补齐硬规则"）
- **关联验证文档**：[VERIFY-2026-12-30-MPS-Maleoon.md](./VERIFY-2026-12-30-MPS-Maleoon.md)

---

## 1. 总结

本次会话定位并解决了两类独立但极具代表性的问题：

1. **性能问题**：3D 广场基线仅 **1–2 FPS（`whole frame 1549.7 ms` / `submit+present 815.9 ms`）**，而 GPU 实际耗时仅 `34–46 ms`（并解除串行等待后降至 `19.5 ms`）。经过 14 轮单变量 A/B 实测与逐段耗时拆解，逐一打掉 5 个真实瓶颈，最终稳态达到 **25–45 FPS（可玩广场峰值 `45 FPS / 22.8–27.5 ms`，`0 slow (>33.3 ms)`）**，画面完全正常，零 `[RED]` / `FATAL`。
2. **上游合入兼容回归**：合并上游 `532970aab` 后，所有旧 `.nxpk`（`profile.tsv` 不含 `title_id`）在真机启动即报 `FATAL missing or invalid game_profile.tsv`，而离线门禁全绿。复盘查清了 3 处测试盲区，并补齐了正例 + 负对照 C/Python 回归测试和工程规范。

---

## 2. 性能优化：从 1–2 FPS 到 25–45 FPS 的完整实测路径

### 2.1 逐轮量化对比

| 阶段 | 关键变量 / 改动 | 3D 广场帧率 | `whole frame` / `submit+present` | 同步量 / 100 subs | 关键观察与结论 |
|---|---|---:|---:|---:|---|
| 基线 | 原始实现 | 1–2 FPS | `1549.7 / 815.9 ms` | `631.2 MB` | 每节点单独提交 Vulkan；菜单 21 FPS / 4215 passes |
| Round 1 | `DM_VK_SUB_COALESCE=1` 提交合并 | 4–5 FPS | `202–321 / 160–297 ms` | `631.2 MB` | 菜单升至 `39–40 FPS`（passes `4215 → 1814`）；消除 850 ms 尖峰 |
| Round 2 | `DM_VK_POOL_CACHED=1`（`memType[1]`） | 4–5 FPS | `140–331 ms` (`sub+pres`) | `688–702 MB` | 确认 `memType[0]=0x7` (WC coherent)，`memType[1]=0xb` (`HOST_CACHED`, non-coherent) |
| Round 3 | `DM_VK_SYNC_CMP=1`（4 KB `memcmp` 诊断） | — | — | 实际变更仅 `0.4 MB` | **证伪热点假设**：`702 MB` 热块里仅 **0.05%** 真有修改 |
| Round 4 | `DM_VK_HOT=0`（关闭热页常驻） | 2–4 FPS | 含 `800–880 ms` 尖峰 | `5.8–10.6 MB` | **反面结论**：缺页风暴（600 帧 `31,599` 次 fault）拖垮 guest 线程 |
| Round 5 | 4 KB 页级 `hot[]` + 64 KB `hot_cnt[]` | 6–7 FPS | `171–234 / 170–208 ms` | `95.7 MB` | 保留热点页免保护，同时避免 64 KB 误伤 15 个干净页；消除缺页风暴 |
| Round 6 | `vk_seen_buffer()` 改 `HOST_CACHED` + 按帧节流 + `uint64_t` 扫描 | 7–8 FPS | `151–174 ms` | `95.9 MB` | **消除 357 ms/100 subs 神秘黑洞**（未归因耗时 `357 → 19 ms`） |
| Round 7 | 热页自适应 `memcmp` + `cool_after=34` | 10–13 FPS | `84.7–120 / 97–122 ms` | `2.2–3.3 MB` | `hot=168 dirty=557 skip=18523`，同步量暴降 30×+ |
| Round 8 | `cool_after=200` + `cmp/prot/cpy` 细分 | 8–10 FPS | `119–149 ms` | `0.5–1.3 MB` | 查清 `sync 1.48 ms/sub` = **`cmp 0.97` + `prot 0.01` + `cpy 0.00`** |
| Round 9 | `cool_after=6`（激进冷却） | 3–5 FPS | `gap 1327–1797 ms` | `4.1–5.3 MB` | **反面结论**：把每帧写一次的页反复保护，再次引发 guest 缺页风暴 |
| Round 10 | ARM64 NEON 64B/步 `page_equal()` + `cool_after=200` | 8–10 FPS | `116–147 ms` | `0.5–1.2 MB` | **证伪 musl `memcmp` 慢**：`cmp` 仍 `1.02 ms/sub`，证实是 `memType[1]` 读慢（~1.9 GB/s） |
| Round 11 | 懒分配普通 CPU DRAM `hot_ref[]`（~1 MB） | 10–12 FPS（偶发 **17.5**） | `85–122 ms`（偶发 `57 ms`） | `0.6–1.3 MB` | 偶发跳到大核时：`cmp 1.05→0.24`、`replay 139→51`、`qsub 103→40` |
| Round 12 | `dm_perf_pin_fast()` 绑定 `vk-replay`/`vk-complete` 至 `cpu4–11` | 8–10 FPS | `gap 180–211 ms` | `0.4–1.2 MB` | `replay` 腰斩（`140→75 ms`），但暴露 `0x1001 main thr` 仍钉在 `cpu3` 小核 |
| Round 13 | 同时绑定 `guest-main`（及子线程）至 `cpu4–11` | 12–14 FPS | `80.5–95.9 ms` | `0.7–1.4 MB` | `gap` 骤降 `200→47 ms`；此时 **`wait`（`mtl_wait(g_fence)`）占 53.3%（271.9 ms）** |
| **Round 14（最终）** | **`DM_VK_STAGED_SYNC=1`（`s->up` + `vkCmdCopyBuffer` 仅中转 ~7 KB 脏页）** | **25–45 FPS** | **`22.8–44.0 / 19–28 ms`** | **`0.6–1.4 MB`** | **解除 CPU/GPU 串行等待，GPU p50 降至 `19.5 ms`，稳态 0 慢帧** |

### 2.2 本次踩坑与反证（最宝贵的经验）

1. **先打点对齐"墙钟时间"，不要只看现有 Profiler**：
   - Round 5 结束时，`replay (125) + qsub (127) + sync (131) + wait (~240) = 623 ms`，但 100 次提交的**实际墙钟时间是 `1180 ms`**——直接漏掉了 **`550 ms` 未归因耗时**。
   - 在 `mtl_sub_begin` / `mtl_sub_commit` 补上 4 段 `[sub100]`（`gap / beg / wait / end`）后，立刻抓出 `357 ms` 藏在 `vk_exec_reset()` 里的 `vk_seen_poll()`。
2. **警惕 Write-Combine（非缓存）显存上的任何 CPU 读操作**：
   - `vk_seen_buffer()` 刻意避开了 `HOST_CACHED`（`avoid = DEVICE_LOCAL | HOST_CACHED`），而 `vk_seen_poll()` 每次提交逐字读 `16,384 × uint32_t`（64 KB），在 Kirin 9010 上单次就要 ~3.6 ms（~57 ms/帧）。
   - **更反直觉的发现**：即便是 `memType[1]`（`DEVICE_LOCAL | HOST_VISIBLE | HOST_CACHED`），在 Maleoon 910 上 CPU 读带宽也只有 **~1.9 GB/s**（用 ARM64 NEON 64B/步 `page_equal()` 依然卡在 `1.02 ms/sub`）。因此，**凡是需要频繁被 CPU 比对/读取的镜像缓冲，必须放进普通 `malloc` CPU DRAM（如仅 ~1 MB 的 `hot_ref[]`）**。
3. **脏页保护（`mprotect` + `SIGSEGV`）存在"冷却阈值甜点"**：
   - 关闭热页保护（`DM_VK_HOT=0`）或冷却太激进（`cool_after=6`），会把**每帧写入 1 次**的页面反复重新保护 → 在 guest 线程制造缺页风暴，`gap` 飙升至 `1.3–1.8 s`。
   - 用 `cool_after=200` + `hot_ref[]` + NEON `page_equal()`，既零缺页风暴又几乎零无效拷贝。
   - **诊断要点**：`gap` 变大但 `prot`/`replay`/`submit+present` 都不高时，优先怀疑 guest 线程被缺页信号或阻塞拖慢。
4. **不要相信"系统调度器会自动把重线程放到大核"**：
   - `ps -o tid,psr,pcpu,time,comm -T` 实测抓现行：53.6% CPU 的 `NVN queue repla` 长期被钉在 `cpu0`，`dm-vk-complete` 在 `cpu3`，`0x1001 main thr` 在 `cpu2`，而 `cpu4–11` 几乎空闲。
   - 对 Kirin 9010（`cpu0–3` 比 `cpu4–11` 慢约 4.4×），即使 `cpufreq` 不可读，也要通过 `dm_perf_pin_fast()` 将 `vk-replay`、`vk-complete`、`guest-main` 移出小核。
   - 注意只绑 `vk-replay` 不绑 `guest-main` 会造成"重放快了、等游戏线程反而慢了"（`gap` 升到 `200 ms`），必须成组绑核。
5. **解除 `mtl_wait(g_fence)` 串行等待是突破 15 FPS 的决定性杠杆**：
   - 只要在 `mtl_sub_begin()` 无条件等 `g_fence`，CPU 与 GPU 就永远只能乒乓串行（理论上限 `1 / (CPU + GPU)`）。
   - 当每提交脏数据压到 **~7 KB** 后，用现有 `s->up` + `vk_scratch()`（coherent）走 `vkCmdCopyBuffer` 中转写入 `p->buf`，仅对真正发生过 GPU 写入回拷（`s->ngw > 0`）的池等 `g_last_gw_fence`，CPU/GPU 才真正并行。
   - 顺带验证了一个隐藏红利：解除串行气泡后，GPU 不再在提交间频繁掉频/空转，GPU p50 本身也从 `35–46 ms` 降到了 **`19.5 ms`**。

### 2.3 遗留环境变量开关（便于后续其他游戏 A/B 对比）

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `DM_VK_SUB_COALESCE` | `1`（开） | 合并连续无阻塞的 `NQ_COMMANDS` 提交 |
| `DM_VK_POOL_CACHED` | `1`（开） | 拷贝池优先使用 `HOST_CACHED` 显存 |
| `DM_VK_HOT` | `1`（开） | 4 KB 页级热页追踪 + 64 KB `hot_cnt[]` 快速跳过 |
| `DM_VK_HOT_CMP` | `1`（开） | 对热页用 `page_equal()`（ARM64 NEON）与 `hot_ref[]` 比对跳过无变化页 |
| `DM_VK_HOT_COOL` | `200` | 连续多少次无变化后将热页冷却回写保护状态 |
| `DM_VK_STAGED_SYNC` | `1`（开） | 通过 `s->up` + `vkCmdCopyBuffer` 中转脏页，解除无条件 `mtl_wait(g_fence)` |
| `DM_PIN_REPLAY` | 自动（`n>=10` 绑 `4..n-1`） | 显式指定核列表（如 `"4-11"`）或 `"0"` 关闭绑核 |

### 2.4 剩余待观察项
- 过场动画淡入淡出阶段（如 Koopa 介绍转场黑屏）仍偶见约 `500 ms` 周期性停顿，此时 `submit+present` 仅 `17–35 ms`、`GPU` 仅 `17–26 ms`，表现为游戏侧 `acquire thread` 间隔超过 `260–330 ms`，进入可玩广场后消失（`25–45 FPS`，GPU p50 `19.5 ms`）。
- 如需进一步压低 `sync` 的 `0.4–0.6 ms/sub`，下一步可将 `p->hot_cnt` 扩展为按池/块位图，减少 `g_npool` 上 `nvn_dirty_since_span()` 的线性扫描。
- `gfx_vk_core.c:586` 存在一处原有未定义行为告警：`*POOL_AT(i) = *POOL_AT(--g_npool)`（multiple unsequenced modifications to `g_npool`），后续顺手改为 `--g_npool; *POOL_AT(i) = *POOL_AT(g_npool);`。

---

## 3. 上游合入 `title_id` 拒绝旧 `.nxpk` 的复盘与漏测修复

### 3.1 根因与排查弯路
- 上游 `532970aab` 将 `title_id` 设为 `game_profile.c` 的必填校验字段。
- OHOS 通过 `front_ohos.c` 设置 `DM_GAME_PROFILE=<root>/profile.tsv` 直接走 `dm/host/game_profile.c`，导致所有在该提交前打包的旧 `.nxpk` 在启动时因 `missing required field(s): title_id` 触发 `FATAL`。
- **排查弯路**：最初未先读 `log.txt` 实锤错误行，误以为是 `DM_GAME_RT` 宏未保护 `dm_game_init` 而改了 `main.c`（实际上 OHOS 并未定义 `DM_GAME_RT`）。读取 `log.txt` 后一次命中根因，随即撤销 `main.c` 多余改动并在 `game_profile.c` 添加 `title_id` 回退至 `id` 的兼容逻辑。

### 3.2 为什么三道离线测试全没拦住
1. **`ohos-port/host_tests/run_host_c_tests.py`** 每次运行前都现调用 `game.py profile` 生成新格式 `profile.tsv`，**从未测过旧 `.nxpk` 存量格式**（缺 `title_id`、`program\t0` 表头、tab 分隔 `modules`）。
2. **上游 `dm/host/tests/t_game_profile.c`** 针对 Mac/iOS 新包断言"缺 `title_id` 必须失败"，且不在 OHOS 默认门禁内。
3. **`dm/tools/test_game_profile.py`** 只检查 `('id', 'name', 'program_id', 'modules')`，未包含 `title_id`，也未验证 C 层解析器的向后兼容。

### 3.3 固化防回归措施
- 在 OHOS 归属目录 [t_ohos_host_units.c](file:///f:/新建文件夹/ohos-port/host_tests/t_ohos_host_units.c)（零新增上游补丁）补充：
  - **正例 `test_legacy_profile_compat()`**：覆盖缺 `title_id` 的 `[program 0]`、旧版 `program\t0` + tab 分隔 `modules` + 缺 `title_id`、以及多 program 旧包缺 `title_id`（验证 `program 1` 回退到自身 `id`，`DM_GAME_APP_TITLE_ID` 保持 `program 0` 的 `id`）。
  - **负对照 `test_negative_profile_rejection()`**：覆盖同时缺 `id` 与 `title_id`、显式非法 `title_id\tSHORT`（禁止被合法 `id` 掩盖）、缺 `modules`、以及非法 `id\tNOT_HEX` 且缺 `title_id`。
- 在 [test_game_profile.py](file:///f:/新建文件夹/nx2ohos/nxnative/dm/tools/test_game_profile.py) 中补入 `'title_id'` 必填校验。
- 在 [AGENTS.md](file:///f:/新建文件夹/AGENTS.md) 第 5.0 节固化硬规则：凡发现测试回归、真机逃逸 bug 或漏测场景（含旧包兼容），修复代码的同时必须补充对应回归测试（正例 + 负对照），优先放入 OHOS 归属测试目录。

---

## 4. 通用排查与验证清单

以后遇到 OHOS / Maleoon 910 游戏帧率低或启动崩溃，按此顺序执行：

1. **崩溃/启动失败**：先拉沙箱 `log.txt` / `host.log` 看第一条 `[RED]` 或 `FATAL`，绝不凭直觉先改上游共享文件。
2. **帧率低**：
   - 先对齐**墙钟总时间**与各阶段耗时之和，确保没有未归因黑洞（尤其警惕非缓存 WC 显存上的 CPU 读取）。
   - 用 `ps -o tid,psr,pcpu,time,comm -T` 确认 `NVN queue repla`、`dm-vk-complete`、`guest main` 是否被调度在小核 `cpu0–3`。
   - 核对 `copied pools` 中的同步量、`hot/dirty/skip` 与 `sub-begin wait`；若每提交脏数据已压到 KB 级但 `wait` 仍占大头，检查 `DM_VK_STAGED_SYNC=1` 是否生效。
   - 若 `gap` 大而 `submit+present` 小，排查 guest 缺页风暴（`write-protection faults` 与 `cool_after`）或游戏自身同步等待。
3. **验证门禁**：
   ```powershell
   python ohos-port\host_tests\run_host_c_tests.py      # 基线: 39 passed, 0 failed (+ vk 32, upstream gfx 3)
   python nx2ohos\nxnative\dm\tools\test_game_profile.py  # 基线: 844 program(s), 0 differences
   python nx2ohos\nxnative\dm\tools\test_ohos_patches.py  # 基线: 26 patches, 0 failures
   python scripts\nxguards.py                           # 基线: 6/6 passed
   ```
   真机编译前加 `--check-patches` 并通过 `mkhap.py` 构建签名（严禁直接调用 `hvigorw`）。
