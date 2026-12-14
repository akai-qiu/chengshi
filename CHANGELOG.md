# 变更记录（Changelog）

按时间倒序，只记能核实的变化。版本 semantic：1.0.0 为开源修复基线，1.1.0 为伙伴包机制版。

## 1.1.0 — 2026-12-10

**伙伴包 + 同名不同物 + 找 skill 伙伴**

- 战略伙伴 `multi-agent`（solo to team）改为「1 入口 + 4 底座 = 5 个 skill」的伙伴包模型：
  - `discover.py` 新增 `bundle_state()` / `identity_check()`，逐个核成员，状态显示「成员 5/5」或「半装（2/5，缺 …）」；
  - `provision.py` 新增 `--member`，多 skill 包不点名即拒绝安装，点名后按成员身份卡逐个核、逐个装；
  - 只装入口不算装齐，必须底座到位。
- 新增「同名不同物」判定：名字对但特征串不齐的（如宿主改版 `find-skills`）单列，不按在位用。
- 新增 P-08 战略伙伴 `find-skills`（`vercel-labs/skills`，confirm 档，撞宿主同名先报明）。
- 战略伙伴规则 8 → 10 条；补装三档增加 confirm 撞名说明；安装门禁 G1 增加「或 `--member` 点名」。
- 文档：`战略伙伴.md` 加 2.1（伙伴包构成）/ 2.2（同名不同物）；`SKILL.md` 加两条纪律与 `skill-find-install` 八段；`环境发现清单.md` 加 `--member` 与同名不同物；台账 A-015。

## 1.0.0 — 2026-12-09

**开源修复基线（从初版重构为环境无关）**

- 去掉硬编码组件名（`skill-vault` / `workbuddy-*` 等），改为**能力标签路由**：标签稳定，具体 skill 名由 `discover.py` 在每台机器现查。
- 新增 `scripts/discover.py`：扫用户级 / 项目级 / 插件缓存 / 内置插件，输出 `capability-map.{md,json}`；
  - 只认 `--workspace`，不误扫 `cwd`；优先级项目级 > 用户级 > 插件 > 内置；
  - 两层半匹配：name +3 / description +1，正文命中只记录不计分；高 / 中进主榜，仅描述命中进「疑似」，实测失败单列；
  - 首次调用失败用 `--fail` 回写 `usage.jsonl` 降权，成功用 `--ok` 清除；发现阶段不实调用。
- 新增 `scripts/provision.py` 与 `references/战略伙伴.md`：8 个战略伙伴白名单、身份卡（accept / files / markers / origin）、
  补装三档（auto / confirm / manual）、G1–G6 安装门禁（zip slip / 符号链接拒绝、GBK 文件名还原、预检默认不写盘、装后复验 + provenance）。
- 铁律 2 与破局 C 的仲裁写清：禁「推进型提问」，允许「缺口型提问」；同类失败累计 2 次转 B/C；长任务中断先写「续跑点」再报告。
- 文档补齐独立复核模板、续跑点、台账剔除说明；`validate_skill.py` 扩展为 97 项结构自检。

## 0.x — 2026-12-07 至 2026-12-08（初版，未发布）

- 建立五条铁律 + 四阶段主流程 + 破局手册 + 自检清单 + 三个模板；沉淀 `validate_skill.py`。
- 该阶段为内部迭代，不作为公开发布版本。
