## 概要

<!-- 简要说明这个 PR 解决了什么问题、做了哪些改动，以及关联的 Issue（如 `Closes #123` / `Refs #8`）。 -->

## 改动类型

- [ ] Bug 修复（`fix`）
- [ ] 新功能（`feat`）
- [ ] 性能优化（`perf`）
- [ ] 文档 / 真机验证报告（`docs`）
- [ ] 工具 / 构建 / 测试 / CI（`chore` / `test` / `ci`）

## 仓库范围与合规自检

- [ ] **未越界修改上游共享文件**（鸿蒙特有代码落在 `dm/ohos/`、`dm/compat/`、`dm/gfx/vk/`；必需共享改动已走 `dm/ohos/patches/`；单游戏 OHOS 文档放在 `nx2ohos/docs/ohos/` 而非 `dm/games/*/README.md`）
- [ ] **未提前 bump 未合入的子模块指针**
- [ ] **一个 PR 只聚焦一件事**（没有混入无关的格式化或实验代码）
- [ ] **零版权素材 / 隐私信息**（不含 ROM / NSO / NRO / `prod.keys` / `.nxpk` / 未脱敏日志）

## 验证与回归测试

<!-- 勾选并填写已执行的命令与结果（纯文档 PR 可在未涉及项注明 N/A）。 -->

- [ ] `python scripts/nxguards.py`
- [ ] `python scripts/nxeng.py check --changed --fast`
- [ ] `python nx2ohos/nxnative/dm/tools/test_ohos_patches.py`（改动补丁队列或共享文件时）
- [ ] `python ohos-port/host_tests/run_host_c_tests.py`（改动 C / Vulkan 代码时）
- [ ] 若为 Bug 修复或兼容逻辑，已补充对应回归测试（正例 + 负对照）

## 真机验证信息（文档报告 / 运行时改动可选填）

| 项 | 填写 |
|---|---|
| 结论口径 | `Verified` / `Playable (WIP)` / `Diagnosing` / N/A |
| 设备 / SoC / GPU | 如 `Mate 80 Pro (SGT-AL00) / Maleoon 935` |
| 系统 / Vulkan 驱动 | 如 `HarmonyOS 7.0.0.130 (API 26) / driver ...` |
| HAP 版本 / `versionCode` | 如 `v0.8.8 / 2099951141`（如有本地实验补丁请说明） |
| 游戏 / 版本 / `build_id` | 如 `010038B015560000 / 1.5.1 (v524288) / main=...` |
| 关键现象 / 帧率 / 截图 | 贴出实测数据、截图或日志摘要 |
