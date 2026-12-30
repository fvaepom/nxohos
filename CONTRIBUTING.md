# 贡献指南（Contributing to nxohos）

感谢关注并参与 **nxohos（nx2ohos）**！无论你是鸿蒙原生开发者、Vulkan / 着色器工程师、Switch HLE 研究者，还是使用合法备份做真机测试的玩家，都欢迎以各种方式贡献。

---

## 1. 先了解三层仓库边界（最重要）

本仓库采用 Monorepo + 子模块结构，提 PR 前请先确认你的改动属于哪一层：

| 层级 | 仓库 / 路径 | 职责与贡献规则 |
|---|---|---|
| **外层 Monorepo** | `hashiqi12138/nxohos`（根目录） | 文档（`nx2ohos/docs/ohos/`）、画廊（`docs/gallery/`）、`nx2ohos/porter/`、`ohos-port/`、`scripts/`、`.github/`、子模块指针。**大多数文档、验证报告、工具改进 PR 都提在这里。** |
| **内层子模块** | `hashiqi12138/nxnative`（`nx2ohos/nxnative/`） | 鸿蒙移植层（`dm/ohos/`、`dm/compat/`、`dm/gfx/vk/`）与补丁队列（`dm/ohos/patches/`）。 |
| **上游** | `seedds/nxnative`（只读 `upstream`） | 通用宿主、HLE、工具链与各游戏 profile 来源。**严禁直接 push，严禁在子模块主干随意修改上游共享文件。** |

### 避免上游合并冲突的三条铁律
1. **鸿蒙特有代码优先放增量目录**（`dm/ohos/`、`dm/compat/`、`dm/gfx/vk/`），减少对上游共享文件的侵入。
2. **必须修改上游共享文件时**，通过 `dm/ohos/patches/` 维护补丁队列（由 `dm/tools/test_ohos_patches.py` 守卫）；**单游戏的 OHOS 进展、排查和实验笔记请写在 `nx2ohos/docs/ohos/`，不要直接改 `dm/games/<title_id>/README.md`**。
3. **不要提前 bump 子模块指针**：如果某次改动同时涉及外层和子模块，请先合入子模块变更，再单独更新外层子模块指针，避免 CI 拉不到未合入的提交。

---

## 2. 贡献方式

### A. 真机验证报告（`nx2ohos/docs/ohos/VERIFY-*.md`）
使用自有合法备份完成真机测试后，欢迎提交报告或截图（`docs/gallery/<game>/`）。状态口径严格分为三档：
- **`Verified`**：可进入实机可玩场景，具备实拍截图、稳定帧率采样、连续运行时长与原始日志证据。
- **`Playable / WIP`**：主流程可玩，但仍存在已知缺陷（如偶发花屏、加载波动、依赖未合入的本地修复）。
- **`Diagnosing`**：尚在黑屏/崩溃/异常排查阶段，但已形成有价值的二分定位与日志结论。

每份报告建议包含：
- 测试设备型号、SoC / GPU、HarmonyOS 版本与 API Level、Vulkan / 驱动版本
- HAP 版本与 `versionCode`（若含本地实验改动，请注明改动范围）
- 游戏 `Title ID`、版本（如 `1.5.1 / v524288`）、`main`/`sdk` `build_id`、DLC 情况
- 关键场景帧率、帧时、音频状态与已知问题

### B. 问题反馈与深度定位（Issue）
提交真机问题时请使用 [真机问题模板](.github/ISSUE_TEMPLATE/device-report.yml)，尽可能附带：
- `DiagReport` 导出的 `.nxreport.zip` 或 `D-XXXX` 短码（或 `host.log` / `crash.txt` 关键片段）
- 复现步骤与对照实验结果（如不同 GPU / 版本表现）

### C. 代码与工具 PR
- **一个 PR 只做一件事**：请将纯文档、运行时修复、工具链改进拆分为独立 PR，便于审查与回归定位。
- **回归测试硬规则**：凡修复测试回归、真机逃逸 Bug 或兼容逻辑（如旧格式/旧包兼容），**必须同时补充回归测试（正例 + 负对照）**，优先放到 OHOS 归属目录（`ohos-port/host_tests/`、`dm/ohos/tests/`、`scripts/tests/`、`scripts/nxguards.py`）。
- **提交信息格式**：推荐使用 Conventional Commits，例如 `fix(vk): ...`、`feat(porter): ...`、`docs(ohos): ...`。

---

## 3. 提交前本地检查

在提交 PR 前，请至少运行对应范围的离线门禁：

```powershell
# 1. 不变量守卫（< 1 秒：信号安全、双架构内存预演、NAPI 契约、Watchdog、Schema、合规红线）
python scripts/nxguards.py

# 2. 按本次 diff 自动运行命中的门禁
python scripts/nxeng.py check --changed --fast

# 3. 涉及 dm/ohos/patches/ 或上游共享文件时检查补丁队列
python nx2ohos/nxnative/dm/tools/test_ohos_patches.py

# 4. 涉及 C / Vulkan 宿主改动时运行宿主 C 单测
python ohos-port/host_tests/run_host_c_tests.py
```

> **外部贡献者 CI 说明**：首次向本仓库提交 PR 时，GitHub Actions 会停在 `action_required` 状态，维护者审查后点击 Approve 即可触发完整门禁。

---

## 4. 合规红线（零容忍）

- **严禁提交任何版权素材或密钥**：包括但不限于 ROM（`.nsp` / `.xci` / `.nsz`）、解密模块（`.nso` / `.nro`）、`prod.keys` / `title.keys`、`.nxpk` 数据包、个人未脱敏隐私信息。
- `scripts/nxguards.py` 会在 CI 中强制扫描被追踪的文件，命中红线将直接拒绝合并。
- 所有真机测试与打包均须基于用户自行合法备份的游戏与密钥。

---

## 5. Contributor 致谢与收录机制

我们重视并记录每一份实质性贡献（不限于代码）：
- **代码 / 工具 / 文档 PR 合入**：自动出现在 Git 历史与 GitHub Contributors 列表中。
- **高质量真机验证、深度 Bug 定位、方案设计（Issue / PR）**：经维护者确认后，也会人工收录至 [CONTRIBUTORS.md](CONTRIBUTORS.md) 的对应分类，并在版本发布说明中致谢。
- 如你的信息（ID / 链接 / 贡献描述）需要补充或更正，欢迎直接提 Issue 或 PR 修改 `CONTRIBUTORS.md`。
