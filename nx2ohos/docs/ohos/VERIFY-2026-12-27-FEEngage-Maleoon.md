# 真机验证报告：火焰纹章 Engage（HarmonyOS NEXT / Maleoon 910）

- **日期**：2026-12-27
- **版本**：`v0.8.6`
- **游戏**：Fire Emblem Engage（`0100A6301214E000`，Base `1.0.0` / `v0`，Unity 2020.3.18f1 IL2CPP，SDK 12.3.7）
- **测试设备**：HUAWEI Pura 70 Pro+（`HBN-AL80`，Kirin 9010 / Maleoon 910 GPU / HarmonyOS 7.0.0.111 / API 26）
- **验证结论**：**Verified（真机跑通开场过场视频、标题、角色命名与 3D 预览/序章画面）** — 13.28 GB `.nxpk` 导入成功，1080p VP9 开场过场动画达 **60 fps（17 ms）**、色彩精准无蓝屏，标题与 3D 角色界面完整出图，鸿蒙原生软键盘（`nn::swkbd::ShowKeyboard`）打通角色命名与形态选择。

---

## 1. 打包与运行概况

| 项 | 实测数据 |
|---|---|
| **数据包产物** | `FEEngage.nxpk`（`13.28 GB`，统一输出至 `H:\packed\`） |
| **可执行模块** | `main`、`subsdk0`（`NintendoSDK_movie`）、`sdk`（64 位 ARM64） |
| **着色器翻译** | `9,003 / 9,003` 阶段全量翻译为 SPIR-V（`179.2 MB`） |
| **RomFS 资产** | `178,359` 文件，应用内导入与校验通过 |
| **音频表现** | Wwise 48 kHz 立体声正常输出，0 underrun |

---

## 2. 本次联合修复项（`v0.8.6`）

1. **修复 3D 黑屏 / UI 白块（非零拷贝 `CPU_UNCACHED` UBO 池回拷）**：
   - 在 [gfx_vk_core.c](../../nx2ohos/nxnative/dm/gfx/vk/gfx_vk_core.c) 中，`pools_copy_back` 仅跳过 `CPU_NO_ACCESS | VIRTUAL` 内存池，不再跳过 `CPU_UNCACHED`（`0x2`）池。
   - Unity 在同一 `64 KB` 块内混用 CPU 写入与 GPU `UpdateUniformBuffer` / `CopyBufferToBuffer`，此前跳过回拷会导致后续 CPU 写入将 GPU 写入的动态 UBO 覆盖回陈旧零值，造成 3D 场景黑屏与 UI 白块。
2. **修复 VP9 过场动画蓝屏（`Hidden/VideoDecode` UBO 竞态与首帧延迟物化）**：
   - 在 [gfx_vk_core.c](../../nx2ohos/nxnative/dm/gfx/vk/gfx_vk_core.c) 中将 `g_shadow_pools` 提升至 `vk_pool_ensure` 前并在延迟物化时通过原子释放置 `1`，避免首轮提交因 `g_shadow_pools == 0` 跳过 `pools_copy_back`；
   - 将 `vksub_t.gw` 改为动态数组，并在 `sub_gpu_wrote` 中改为**仅合并重叠或直接相邻区间**（不再跨 64 KB 空洞合并），防止未写入空洞内的旧 shadow 数据覆盖并发的 CPU 写入（包括视频解码 UBO）。
3. **落地鸿蒙原生软件键盘（`nn::swkbd::ShowKeyboard`）**：
   - 在 [front_ohos.c](../../nx2ohos/nxnative/dm/ohos/front_ohos.c)、[napi_bridge.c](../../nx2ohos/nxnative/dm/ohos/napi_bridge.c) 与 [Index.ets](../../nx2ohos/nxnative/dm/ohos/hap/entry/src/main/ets/pages/Index.ets) 打通 `front_text_input` ↔ ArkTS 原生 `TextInput` 弹窗，解除主角「Select Form / 命名」界面无响应卡死；
   - 同步适配上游 PR #4519 的 `min_chars` 最小长度参数，输入未达最小字符数时自动禁用「确认」按钮。
4. **同步上游最新提交（`67b5e6d21..febb10b7b`，35 个提交）**：
   - 合入 `movie::Decoder` 在 `Stop` 时重置流尺寸/VPX 色彩空间与 `Configure` 加锁修复、NVN ZCull / `nvn/fill` / buffer texture 内存清理与 HLE 稳定性改进。

---

## 3. 实机帧率读数

| 场景 | 实测帧率 / 帧时 | 备注 |
|---|---|---|
| **开场 VP9 过场动画（`S01F.webm`）** | **`60 fps / 17 ms`** | 1080p 满帧流畅播放，肤色/发色与暗场细节准确，无蓝屏 |
| **标题界面（`PRESS ANY BUTTON`）** | `22–30 fps`（`34.8–49.4 ms`） | 3D 圣地祭坛与光柱、LOGO、字体完整渲染 |
| **3D 角色/职业预览与序章实机** | `12–19 fps`（`56–87 ms`） | 人物、草地、城堡与 UI 完整渲染，零 `[RED]` 图形报错 |

---

## 4. 实拍留证

- 开场 VP9 过场动画实拍（60 fps · 17 ms）：[shot_movie.jpeg](../../../docs/gallery/feengage/shot_movie.jpeg)
- 3D 职业预览（Lord / 迪亚曼德）实拍：[shot_3d.png](../../../docs/gallery/feengage/shot_3d.png)

> 已知待跟进：部分后续剧情/战斗场景中用户反馈偶发建模异常，待实机复现并抓帧定位。
