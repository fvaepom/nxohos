# Postmortem: BotW 橙色竖条纹穿透根因与 G-buffer 延迟重排修复

- **日期**：2026-12-30
- **游戏**：*The Legend of Zelda: Breath of the Wild*（`01007EF00011E000`, v1.9.0）
- **设备 / 驱动**：HBN-AL80（Maleoon 910，驱动 `0x4916ea83`）
- **相关提交 / 产物**：
  - `nested`（`nx2ohos/nxnative`）：基线 `26e633428`，已合入 `upstream/main` 至 `019aff00f`（merge `a6d712329`）
  - 新增纯分类器：[gfx_vk_gbuf_defer.h](../../nxnative/dm/gfx/vk/gfx_vk_gbuf_defer.h)
  - 接入实现：[gfx_vk_exec.c](../../nxnative/dm/gfx/vk/gfx_vk_exec.c)（开关 `DM_VK_GBUF_DEFER`，默认 `1`）
  - 回归单测：[t_ohos_vk_units.c](../../../ohos-port/host_tests/t_ohos_vk_units.c)、[run_host_c_tests.py](../../../ohos-port/host_tests/run_host_c_tests.py)
  - 预编签名包：HAP `versionCode=2099951153`（`dmhost-signed.hap`, `6,922,434` bytes）
- **当前状态**：离线根因闭环、代码实现、单测与门禁全部通过；**待真机完成 `DM_VK_GBUF_DEFER=0/1` 同机位 A/B 验收与双架构回归**。

---

## 1. 现象与背景

在初始台地存档（`12/30/2026 02:28 Great Plateau Autosave`）面向前景草坡与远景希卡塔方向时，草坡表面出现一条**垂直橙黄色虚线穿透**（`2844×1260` 屏幕坐标下 `y ≈ 927..1058`，对应 `1280×720` G-buffer 约 `y = 529..603`）。

- 早前将 Maleoon 驱动 `>= 0x4916ea83` 的 `g_skip_coarse_zpre` 默认改回 `0` 后，**下半段穿透（`y = 1058..1260`）已消失**（由粗地形深度预通道 `362679b14007e5cc` 拦截）。
- 但**上半段虚线穿透**仍会在大多数冷启动/机位下复现（例如 `ab2_base.jpeg`、`c3_clean.jpeg`、`s_world2.jpeg`、`botw_1151_4.jpeg`、`g5_world2.jpeg`），且呈虚线状（被草叶预通道局部遮挡后剩余的空隙像素透出）。

---

## 2. 参考排查结论

按 `AGENTS.md §5.0` 优先级核查：

1. **上游 `seedds/nxnative`**：
   - `dm/gfx/nvn/nvn_mtl.m:20791-20798`：明确记录 Maxwell SPH `omap` 语义——FS 未声明的附件槽必须将写掩码置 `0` 并关闭混合，**保留目标原有 texel**。因此必须保持 `DM_VK_FS_OUT_MASK=1`。
   - `dm/gfx/nvn/nvn_mtl.m:13695`：BotW G-buffer `c1=c2` / `c3=c4` MRT 别名（`rt_dup_omit`）语义已对齐。
   - `docs/reference/rendering.md` 与 `dm/games/01007EF00011E000/README.md`：**均无** BotW `3626` 粗深度预通道、`0056/d967` emissive 穿透或 pass 内按 `out_locs` 重排的已知补丁。
   - `docs/reference/rendering.md:1566` 虽有 `Depth clamp applied before depth bias`，但后文深度 dump 证实 `3626` 在穿透带根本没有三角形光栅化，非 bias 问题。
   - 本次合并的 `upstream/main` 新提交 `94bb0371e..019aff00f`（`a656c80b3`、`019aff00f`）仅新增 2 个游戏 profile，无渲染改动。
2. **外部模拟器与 Maxwell 硬件文档（Ryujinx / Yuzu / Cemu）**：
   - 针对未写入颜色槽（`omap`），社区共识一致：NVIDIA 保留旧 texel，Vulkan/Metal 若不屏蔽会出现未定义/NaN；**不会**强行向未声明槽位填 `0`。
   - 针对 BotW `0x2b` emissive 穿透 `0xb` 前景地形，未检索到标准现成方案。

---

## 3. 排除矩阵（已证伪假设）

| 类别 | 检查项 | 验证方式与关键数据 | 结论 |
|---|---|---|---|
| 后端优化开关 | `STAGED_SYNC`, `HOT`, `SUB_COALESCE`, `SPLIT_POOL`, `PERSIST_SET`, `UBWC` 全关 + `FORCE_D24S8=1` | 单次干净重启 `s_world2.jpeg`（日志确认 `depth format 129` / `UBWC off` / `0 coalesced`），仍出现 `orange_px=163`（`x=1292..1300, y=912..977`，阈值 `R>200, R-G>10, R-B>80`） | 排除 |
| MRT 别名 | `DM_VK_RT_DUP=0 / 2 / 8` | 严格追加 `ctl.txt` 的 `c2_*` A/B（三种模式完全一致；`SKIPVS=0056aaeb8765f13b` 后 `0 px`） | 排除 |
| 未声明输出屏蔽 | `DM_VK_FS_OUT_MASK=0 / 1` | `ab3_fs0.jpeg` 仍复现相同橙色竖条纹（FS SPIR-V 本身未声明 `Location 5`） | 排除 |
| 粗预通道开关 | `DM_VK_SKIP_COARSE_ZPRE=0 / 1` | `0` 仅消除下半段，上半段仍存在 | 不足以修复上半段 |
| 高度图与 VS | `0x06`→`R16_UNORM`、高度图 `0x15103895`（`1024×1024` 8 层 4 mip）、`vk_upload_sync_2d`、`spv_clip_depth`、全部 15 个地形 VS | 均包含 `Fma(height, 800.0, -1.0)` 与 `view_z * vp_c1[0].y`（`-0.005`） | 排除 |
| `pofs` 偏移 | `3626` 的 `bias` 参数 | `gbuf_sum.txt` 实测 `bias=1(30,0,0)`（`units=0`, `clamp=0`, `factor=30`） | 排除 |
| 缺失管线跳过 | `no pipeline` 计数 | `host_gbuf2647.log` 在 `present 4800..7200` 稳定在 `527`，0 新增跳过 | 排除 |
| 源头确认 | `DM_VK_X_SKIPVS=0056aaeb8765f13b` | `c2_no0056.jpeg` 中穿透完全消失（`0 px`） | 确认写入源为远景希卡塔 `0056aaeb8765f13b` / `2cf97aa354e7e440` |

---

## 4. 关键突破：两次完整 G-buffer pass 实抓对照

临时注入 `DM_VK_GBUF_SUM=1`（修复提交前已彻底移除），在 `1280×720`, `ncol=6`, `dfmt=126`, `cfmts=37,43,0,37,0,122`, `dup_omit=0x14` 的 G-buffer pass 中抓取全部 draw run（按状态归并）：

### 4.1 两帧直接对照

| 指标 | `gbuf_sum.txt` / `g_world3.jpeg` | `gbuf_sum5.txt` / `g5_world2.jpeg` |
|---|---|---|
| Pass / 总量 | `pass 27`，`159` runs，`2,662` draws | `pass 155`，`181` runs，`2,755` draws |
| `out=0x1`（预通道，`wmask=0`, `d=1/1/2`） | `171` draws | `253` draws |
| `out=0xb` 不透明（`d=1/1/4`, `bl=0`, `cm5=f`, `wm5=0`） | `2,345` draws | `2,266` draws |
| `out=0xb` 贴花（`d=1/0/3 EQUAL`, `bl=0`, `cm5=f`, `wm5=0`） | `89` draws（`355`, `1989..2014`, `2084..2145`） | `172` draws（`417`, `2071..2103`, `2130..2267`） |
| `out=0x2b`（`d=1/1/4`, `bl=0`, `cm5=f`, `wm5=f`） | `57` draws（跨度 `178..2078`） | `64` draws（跨度 `264..2069`） |
| 其它类别 | `0` | `0` |
| `0056 / 2cf9` draw 序号 | **`1636`**（`2df9` `1637..1639`, `cfbe` `2073..2078`） | **`528`**（`2df9` `626..627`, `cfbe` `1998..2001`） |
| `d967 / a331` draw 序号 | **`645..674`**（`1051` `675..992`） | **`944..976`**（`1051` `977..1192`） |
| 相对顺序 | **`d967` 先，`0056` 后** | **`0056` 先，`d967` 后** |
| 橙色竖条纹 | **无（`0` 像素）** | **明显出现（`x≈1720, y≈940..980`）** |

> 补充对照：`ab2_base.jpeg`（`orange_px=102`, `x=1043..1054, y=928..1044`）与 `c3_clean.jpeg`（`orange_px=57`, `x=994..1006, y=936..1029`）中 `0056/2cf9` 同样排在 `d967/a331` 之前（分别为 `401 < 920` 与 `1180 < 1399`）。且 `d967` 自身不同 FS 在两帧中的排列顺序也完全不同（说明游戏按动态指针/加载/哈希顺序提交，并不保证 `0xb` 先于 `0x2b`）。

### 4.2 深度空隙实测（`x=426`，`ab_pass_00.f32` / `ab_nod9_d.f32` / `ab_nod9_no36.f32`）

| `y`（`1280×720`） | `full`（含 `d967`） | `nod9`（含 `3626` 与草叶） | `nod9_no36`（无 `3626`） | 说明 |
|---:|---:|---:|---:|---|
| `446` | `0.999361` | — | — | 天空/远景 |
| `447` | `0.928476` | — | — | `d967` 草坡顶沿起点 |
| `502` | — | — | — | `3626` 在 `x=426` 首个稀疏命中像素 |
| `530` | `0.875645` | `0.875931` | `0.875355` | `5f1b` 草叶预通道遮挡 |
| `545` | `0.864616` | `0.958138` | `0.865586` | 草叶缝隙（透到 `0.958` 远景） |
| `617` | — | `0.902277` | `0.952679` | `3626` 粗地形连续表面起点 |
| `620` | `0.838953` | `0.900774` | `0.952484` | `3626` 已覆盖 |
| `635` | `0.815907` | `0.818734` | `0.951539` | `3626` 已覆盖 |

### 4.3 完整因果链

```mermaid
flowchart TD
    A["clear passes: 清空 target 0/1/3/5 (slot 5 = R11G11B10F emissive = 0)"] --> B["3626 粗地形预通道 (height*800-1.0, bias=30)"]
    B --> C["草坡顶沿 y=447..617 无粗预通道覆盖，仅 5f1b 草叶零散遮挡"]
    C --> D{"0056/2cf9 (out=0x2b, d≈0.998) 与 d967/a331 (out=0xb, d≈0.85..0.88) 顺序"}
    D -->|"0056 先于 d967 (如 g5_world2: 528 < 944)"| E["0056 在草叶缝隙通过 LEQUAL，写入橙色到 slot 5"]
    E --> F["d967 通过 LEQUAL 覆盖 target 0/1/3 与深度，按 Maxwell omap 保留 slot 5"]
    F --> G["延迟光照叠加 slot 5 → 前景草坡出现垂直橙色虚线"]
    D -->|"d967 先于 0056 (如 g_world3: 645 < 1636)"| H["d967 先写入深度 0.85..0.88，0056 随后 LEQUAL 失败 → 0 像素泄漏"]
```

---

## 5. 修复方案取舍

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| 关闭 `DM_VK_FS_OUT_MASK` | — | 违背 Maxwell `omap` 语义，破坏 SM3DW 等混合 pass，且在 Maleoon 上仍不能清零 `slot 5` | 拒绝 |
| 按 hash 跳过 `0056` | — | 破坏真实希卡塔渲染，属于作弊补丁 | 拒绝 |
| 改写所有 `0xb` FS SPIR-V 输出 `slot 5 = 0` | 直接清零 | 增加全部 `2,345` draw 的 MRT 写带宽（不利 TBDR），若其他游戏预填 `slot 5` 再用 `LEQUAL` 叠写 `0xb` 会破坏 `omap` 语义 | 拒绝 |
| **pass 内延迟重排覆盖全 `active_mask` 的不透明写深度 draw（采用）** | 零 shader hash、零 SPIR-V 修改、保留 `DM_VK_FS_OUT_MASK=1`、零额外带宽（且利于 TBDR early-Z）；仅缓冲 `~57..64` draw（约 `2%`） | 需要小心维护 hazard flush 与状态快照；若某游戏在同深度 coplanar 叠写 `0x2b`+`0xb` 或 `0x2b` 自身带 `EQUAL` 贴花，需关注回归 | **采用** |

---

## 6. 实现设计

### 6.1 纯分类器 [gfx_vk_gbuf_defer.h](../../nxnative/dm/gfx/vk/gfx_vk_gbuf_defer.h)
无 Vulkan 依赖，供宿主与单测共用：

- **`active_mask`**：已附着、未被 `RT_SUB_DEPTH` 隐藏且 `chmask != 0` 的颜色槽位掩码（BotW G-buffer 为 `0x2b`）。
- **`wm_slots`**：经 `FS_OUT_MASK` 过滤后 `k.wmask[i] != 0` 的槽位掩码（BotW `0xb` 为 `0xb`，`0056` 为 `0x2b`）。
- **`vk_gd_classify` 核心规则**：
  - 仅在 `ncol >= 4`、`has_depth`、`popcount(active_mask) >= 3`、深度测试/写深度开启、深度比较方向一致（支持正 Z `LESS/LEQUAL` 与反 Z `GREATER/GEQUAL`）、无 `blend/logic/dual/stencil/depth_repl/raster_discard/mem_write/indirect/TF/debug` 时参与。
  - 若 `active_mask & ~wm_slots != 0`（如 `0xb` 省略了 `slot 5`），记录 `omit_mask` 并立即绘制。
  - 若 `wm_slots == active_mask`、无 `partial_wmask` 且 `((omit_mask | hint_omit_mask) & active_mask) != 0`（如 `0x2b`），返回 `VK_GD_ACT_DEFER` 延迟至 pass 末尾按原 FIFO 顺序回放。
  - 非写深度 `EQUAL` 子集 overlay（`dt=1, dw=0, df=3` 且不碰 `omit_mask`，如 BotW `417`、`2071..2103`、`2130..2267`）**不触发 flush**；若 `EQUAL` draw 触碰了 `omit_mask` 则先 flush。
  - `VK_GD_HINT_CAP = 8` 槽的 pass 签名 hint 缓存（键：`w, h, ncol, dfmt, cfmt[8], dup_omit, active_mask`），解决第 2 帧起 `0x2b` 早于首个 `0xb` 出现的情况。
  - `VK_GD_MAX = 512`，满额或遇到任意 hazard 时返回 `VK_GD_ACT_FLUSH_PASS` 先 flush 队列。

### 6.2 [gfx_vk_exec.c](../../nxnative/dm/gfx/vk/gfx_vk_exec.c) 接入
- 新增实时开关 `DM_VK_GBUF_DEFER`（默认 `1`，置 `0` 可在运行中 A/B 对比）。
- 捕获阶段不调用 `vkCmdBind*`、不污染 `g_bc` 与 `S.bound_pipe`；动态偏移写入可扩展数组 `g_gd_dofs`；直接 draw 复用 `vbuf_bound_cap`（不提前 emit `vkCmdBindVertexBuffers`），`prim == 7` / `quad_strip` / `u8->u16` 在捕获时完成展开。
- Flush 挂点：`vk_end_pass()`（`vkCmdEndRenderPass` / `vkCmdEndRendering` 之前）、`clear_masked`、`clear_color` / `clear_ds`（`vkCmdClearAttachments` 之前）、`RT_SUB_DEPTH` 隐藏掩码变化前，以及任意 `VK_GD_ACT_FLUSH_PASS`。
- 已完整移除临时诊断 `DM_VK_GBUF_SUM`。

### 6.3 已知边界
- 若被延迟的 `0x2b` 物体（如前景可见部分）自身拥有 `d=1/0/3 EQUAL` 贴花且被更近物体部分遮挡，贴花仍只针对 `0xb` 阶段已写入深度做 `EQUAL` 测试；BotW 远景塔本身无该问题，后续在双架构回归中重点留意。
- 若单一 pass 内 `0x2b` 物体超过 `512` 个，会在第 `513` 个处提前 flush。

---

## 7. 回归测试与离线验证

- 新增单测（[t_ohos_vk_units.c](../../../ohos-port/host_tests/t_ohos_vk_units.c) `test_gbuf_defer_classifier`，[run_host_c_tests.py](../../../ohos-port/host_tests/run_host_c_tests.py) 拷贝 `gfx_vk_gbuf_defer.h`）：
  - 正例：BotW `0x1` z-prepass、`0xb` 记录 `omit_mask=0x20`、`0x2b` 延迟、`EQUAL 0xb` 不 flush、8 槽 hint 跨帧命中、反 Z `GEQUAL` 一致通过。
  - 负对照：`blend`（SM3DW）、`stencil`、`depth_repl`、`may_write_mem`、`indirect`、`TF`、`debug`、`partial_wmask`、`DM_VK_GBUF_DEFER=0`、深度方向翻转、队列满、`EQUAL` 写入 `omit_mask`、深度预通道出现在延迟后均正确 flush；`ncol < 4` 或 `omit_mask == 0` 绝不延迟；源码守卫校验 `DM_VK_GBUF_DEFER` 已接入且无残留 `DM_VK_GBUF_SUM`。
- 执行结果：
  - `host_c_tests`: **`45 passed, 0 failed`**
  - `vk_c_tests`: **`85 passed, 0 failed`**
  - `upstream_gfx_c_tests`: **`3 suites passed`**（`t_hmap`, `t_tex_layout`, `t_yaz0`）
  - `nxguards.py`: **`6/6 passed, 0 failed`**
  - `nxeng.py check --changed`: **`6 passed, 0 failed, 0 skipped`**（`seal 92d55e2371ea1507...`，`patch_guard` `26/26`、`profile_parity` `847`）
  - `build_ohos.py --lib --check-patches`: **`compiled 337 sources, 0 failed`**
  - `mkhap.py`（`DM_VERSION_CODE=2099951153`）: **`dmhost-signed.hap` (`6,922,434` bytes)**
  - 合并 `upstream/main`（`019aff00f`）后复核：`nxguards.py` `6/6`（`816` profile：`723` S1 / `93` S2），`test_game_profile.py` `849 program(s) checked, 0 with differences`。

---

## 8. 调试踩坑备忘

- **`DM_CTL`（`ctl.txt`）有内部读取偏移 `off`**（`hle_hid.c:322`）：用更短或等长内容覆盖会静默跳过新指令。必须读取旧内容后**严格追加**，并通过 `hilog -x -T dmhost | Select-String 'DM_CTL:'` 确认生效。
- **`DM_VK_TRACE_PASS=-2`** 才是输出全 pass 列表（`-1` 为关闭）。
- **PowerShell `>` 默认写 UTF-16LE**：解析导出文本前先检测 BOM。
- **`host.log` 上限 4 MB**：超出后不再追加，但 `OH_LOG_INFO` 仍持续写入 `hilog -T dmhost`。
- **`OHOS_SDK` 路径**：本机 `build_ohos.py` 使用 `D:\dev-echo\open-sdk\20`，`hdc.exe` 使用 `E:\Program Files\Huawei\DevEco Studio\sdk\default\openharmony\toolchains\hdc.exe`。
- **隐私清理**：一次切出游戏后的截图（`g5_no0056.jpeg`）已在本地与设备 `/data/local/tmp/` 双侧立即删除。

---

## 9. 待完成的真机验收清单

- [ ] 安装 HAP `2099951153`（注：已合并 `upstream/main` `019aff00f`，如要同步最新 profile 可按需重编，图形代码无差异）。
- [ ] 在 BotW 初始台地同一存档做 `DM_VK_GBUF_DEFER=0` vs `DM_VK_GBUF_DEFER=1` 同机位对比，并核对 `hilog` 中 `GBUF_DEFER flushed` 数量（预期 `~57..64`）。
- [ ] 验证山脊上方**可见**的希卡塔（如 `botw_walk4` 视角）发光正常、无裁剪，且岩壁无黑块回归。
- [ ] 验证其它代表游戏（尤其含 `0xb`/`0x2b` 或混合 G-buffer 的游戏）及 `python scripts/nxeng.py regress --suite dual-arch`。
- [ ] 验收完成后恢复设备 `env.txt`（`# porter env for BotW\nDM_LANG=en-US\n`）与空 `ctl.txt`，提交前视情况还原 `mkhap.py` 自动刷新的 `CHANGELOG.md` / `changelog.json`，并清理 `.tmp/` 临时文件。
