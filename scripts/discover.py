# -*- coding: utf-8 -*-
"""成事 · 环境能力发现器。

用途：扫描**当前宿主能加载**的 skill，按「能力标签」输出一份 Capability Map，
让「成事」在任何环境都现查路由，而不是照抄作者写死的组件名。

三条纪律（改动本脚本前先读）：
  1. **只把宿主能加载的目录算「在位」**。别的 agent 生态（~/.claude、~/.agents…）
     扫到也调不动——skill 是给模型读的说明书，不是可执行程序。把外部目录算进来
     只会制造「假在场」，和关键词误匹配是同一类错误。
  2. **命中不等于具备能力**。本脚本只给「候选 + 置信度 + 依据」，不给「可用」结论。
     真实验证发生在首次调用；失败就按破局 A→B→C 降级并回写。
  3. **路由绝不写死名字**。想固定搭档，走 PARTNERS 白名单；想扩目录，走 roots 配置，
     不要往代码里加 if。

用法：
  python scripts/discover.py                        # 扫描并打印，同时写 map 文件
  python scripts/discover.py --stdout-only          # 只打印，不写文件
  python scripts/discover.py --workspace /path      # 指定工作区（只扫这个，不再扫 cwd）
  python scripts/discover.py --extra-root /some/dir # 追加自定义 skill 根目录（可多次）
  python scripts/discover.py --config /path/roots.txt  # 追加 roots 配置文件（可多次）
  python scripts/discover.py --fail table:foo --note "报错…"  # 回写首次调用失败
  python scripts/discover.py --ok table:foo          # 回写成功，清掉失败记录

roots 配置文件：每行一个路径，# 开头为注释，支持 ~ 展开。
  默认读 <workspace>/.workbuddy/chengshi/roots.txt 和 ~/.workbuddy/chengshi/roots.txt

输出：
  stdout：人类可读的 capability map（可直接贴给模型当路由用）
  <workspace>/.workbuddy/chengshi/runs/_discovery/capability-map.{json,md}

注意：工具（Tools）、连接器、子代理是会话运行时注入的，文件系统扫不到。
  脚本在这几类留「现场确认」占位，由使用本 skill 的模型按当前会话补齐，
  绝不用快照里的名字冒充在位。
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# 战略伙伴：用户钦定的固定搭档，白名单直通，不靠关键词猜。
# 只声明「角色 + 候选名 + 归属 + 承担哪一段 + 缺席怎么办」，不写死绝对路径。
# **缺席策略：先补装，装不上才降级**（provision 字段）。三种补装方式：
#   auto    —— 纯 skill 目录、公共仓库，可直接装，不问用户
#   confirm —— 装完还需要 CLI / MCP / 系统权限，先报一句再装
#   manual  —— 没有公共来源（用户自建），只能要用户提供分发包
# 新增伙伴改这里 + references/战略伙伴.md，两处保持一致。
# ---------------------------------------------------------------------------
PARTNERS = [
    {
        "role": "岔路盘问",
        "tag": "question-drill",
        "group": "mattpocock/skills",
        "candidates": ["grill-me", "grilling"],
        "identity": {
            "accept": ["grill-me"],
            "files": ["SKILL.md"],
            "markers": ["Call the Skill tool", "grilling"],
            "origin": "mattpocock/skills · skills/productivity/grill-me",
        },
        "source": "github.com/mattpocock/skills @ v1.3.2",
        "duty": "阶段 A：把方案/设计的岔路逐轮问清",
        "fallback": "用户也没包 → 按决策树模板手动逐轮追问",
        "provision": {
            "mode": "auto",
            "repo": "mattpocock/skills",
            "path": "skills/productivity/grill-me",
            "cmd": "npx --yes skills@latest add mattpocock/skills@grill-me -g -y",
            "needs": "纯 skill 目录，无系统依赖",
        },
    },
    {
        "role": "一次性原型",
        "tag": "prototype",
        "group": "mattpocock/skills",
        "candidates": ["prototype"],
        "identity": {
            "accept": ["prototype"],
            "files": ["SKILL.md", "LOGIC.md", "UI.md"],
            "markers": ["throwaway"],
            "origin": "mattpocock/skills · skills/engineering/prototype",
        },
        "source": "github.com/mattpocock/skills @ v1.3.2",
        "duty": "阶段 B 之前：验证状态模型/交互逻辑是否成立，验证完即弃",
        "fallback": "用户也没包 → 直接写最小 HTML/CSS 验证，不上生产栈",
        "provision": {
            "mode": "auto",
            "repo": "mattpocock/skills",
            "path": "skills/engineering/prototype",
            "cmd": "npx --yes skills@latest add mattpocock/skills@prototype -g -y",
            "needs": "纯 skill 目录，无系统依赖",
        },
    },
    {
        "role": "伙伴内部路由",
        "tag": "partner-router",
        "group": "mattpocock/skills",
        "candidates": ["ask-matt"],
        "identity": {
            "accept": ["ask-matt"],
            "files": ["SKILL.md", "PHASE-BOUNDARIES.md"],
            "markers": ["router over the skills", "Ask Matt"],
            "origin": "mattpocock/skills · skills/engineering/ask-matt",
        },
        "source": "github.com/mattpocock/skills @ v1.3.2",
        "duty": "阶段 A：判断该找哪个伙伴、走哪条流程",
        "fallback": "用户也没包 → 用本 skill 能力标签 + 本脚本",
        "provision": {
            "mode": "auto",
            "repo": "mattpocock/skills",
            "path": "skills/engineering/ask-matt",
            "cmd": "npx --yes skills@latest add mattpocock/skills@ask-matt -g -y",
            "needs": "纯 skill 目录，无系统依赖",
        },
    },
    {
        "role": "调研检索",
        "tag": "research",
        "group": "mattpocock/skills",
        "candidates": ["research"],
        "substitutes": ["agent-reach"],
        "identity": {
            "accept": ["research"],
            "files": ["SKILL.md", "agents/openai.yaml"],
            "markers": ["background agent", "primary sources"],
            "origin": "mattpocock/skills · skills/engineering/research",
        },
        "source": "github.com/mattpocock/skills @ v1.3.2",
        "duty": "阶段 A/B：事实类缺口的联网调研与交叉核对",
        "fallback": "用户也没包 → 用会话检索工具（WebSearch/WebFetch），仍查不到转破局 B",
        "provision": {
            "mode": "auto",
            "repo": "mattpocock/skills",
            "path": "skills/engineering/research",
            "cmd": "npx --yes skills@latest add mattpocock/skills@research -g -y",
            "needs": "纯 skill 目录（SKILL.md + agents/openai.yaml），无系统依赖",
        },
    },
    {
        "role": "教学讲解",
        "tag": "teach",
        "group": "mattpocock/skills",
        "candidates": ["teach"],
        "identity": {
            "accept": ["teach"],
            "files": ["SKILL.md", "MISSION-FORMAT.md"],
            "markers": ["Teaching Workspace"],
            "origin": "mattpocock/skills · skills/productivity/teach",
        },
        "source": "github.com/mattpocock/skills @ v1.3.2",
        "duty": "阶段 D：把这次的做法讲成用户下次能自己复用的知识",
        "fallback": "用户也没包 → 在交付说明里写清步骤与判据",
        "provision": {
            "mode": "auto",
            "repo": "mattpocock/skills",
            "path": "skills/productivity/teach",
            "cmd": "npx --yes skills@latest add mattpocock/skills@teach -g -y",
            "needs": "纯 skill 目录，无系统依赖",
        },
    },
    {
        "role": "多助手分工",
        "tag": "multi-agent",
        "group": "dabingfy",
        "candidates": ["solo-to-team-workbuddy"],
        "identity": {
            "accept": ["solo-to-team-workbuddy"],
            "files": ["SKILL.md", "references/roles.zh.md",
                      "references/groups.zh.md", "assets/team.text.zh.json"],
            "markers": ["一人成队", "16 席", "独立审核"],
            "origin": "dabingfy · solo to team（用户自建）",
        },
        "source": "dabingfy · solo to team（用户自建；公开镜像 github.com/dabingfy-dot/solo-to-team-skills）",
        "duty": "L3：真实分工、独立复核、定点退修、交回原会话",
        "fallback": "用户也没包 → 单上下文执行，并如实标「未独立复核」",
        # 用户 2026-12-10 明确：solo to team 是「一个包 + 四个底座」，入口只是壳。
        # 装壳不等于装全，所以把成员列出来逐个核在位，缺哪个报哪个。
        "bundle": {
            "name": "Solo to Team · 一人成队（solo-to-team-skills）",
            "origin": "github.com/dabingfy-dot/solo-to-team-skills",
            "members": [
                {"name": "solo-to-team-workbuddy", "files": ["SKILL.md", "references/roles.zh.md"],
                 "markers": ["一人成队", "16 席"], "duty": "WorkBuddy 平台入口：16 席 / 6 群 + 派单—独审—交回"},
                {"name": "dispatch-accept-verify", "files": ["SKILL.md"],
                 "markers": ["派出去的活要收回来", "已收到成果"], "duty": "派活登记、到点查、三状态验收"},
                {"name": "evidence-before-done", "files": ["SKILL.md"],
                 "markers": ["交活前要有证据"], "duty": "声称完成前的证据核验"},
                {"name": "beginner-ops-writing", "files": ["SKILL.md"],
                 "markers": ["新手操作说明"], "duty": "写成新手跟做一次就成的步骤说明"},
                {"name": "ops-case-notes", "files": ["SKILL.md"],
                 "markers": ["脱敏运营记录"], "duty": "脱敏运营案例（方法级，不是模板）"},
            ],
        },
        "provision": {
            "mode": "manual",
            "repo": "",
            "path": "",
            "cmd": "",
            "needs": "用户自建 skill，需 dabingfy 提供分发包（zip 目录）后解压到 skill 根目录；"
                     "包内有 5 个 skill（1 个 WorkBuddy 入口 + 4 个底座），按 --member 逐个装",
        },
    },
    {
        "role": "逆向拆解",
        "tag": "reverse-engineering",
        "group": "REA",
        "candidates": ["reverse-engineer-anything", "rea"],
        "identity": {
            "accept": ["reverse-engineer-anything"],
            "files": ["SKILL.md"],
            "markers": ["AgentEnv", "REA"],
            "origin": "morluto/rea · .agents/skills/reverse-engineer-anything",
        },
        "source": "github.com/morluto/rea（REA: Reverse Engineer Anything）",
        "duty": "阶段 B 之前：从成品/截图/二进制倒推实现路径",
        "fallback": "用户也没包 → 按证据逐层拆，不猜内部实现",
        "provision": {
            "mode": "confirm",
            "repo": "morluto/rea",
            "path": ".agents/skills/reverse-engineer-anything",
            "cmd": "npx --yes skills@latest add morluto/rea@reverse-engineer-anything -g -y",
            "needs": "skill 只是入口：还需 REA 的 CLI/MCP（npm 包 rea-agents）与本机逆向运行环境，"
                     "属系统级安装，须先向用户报明再装",
        },
    },
    {
        "role": "找 skill / 补装来源",
        "tag": "skill-find-install",
        "group": "vercel-labs/skills",
        "candidates": ["find-skills"],
        # 宿主内置的同名改版（走 SkillHub）能顶一阵，但它不是上游原版，不能算伙伴在位
        "substitutes": ["marketplace-skill-installer"],
        "identity": {
            "accept": ["find-skills"],
            "files": ["SKILL.md"],
            "markers": ["npx skills find", "skills.sh"],
            "origin": "vercel-labs/skills · skills/find-skills（skills.sh/vercel-labs/skills）",
        },
        "source": "github.com/vercel-labs/skills @ v1.7.6（skills.sh/vercel-labs/skills）",
        "variant": "宿主改版：多接 SkillHub 搜索，属上游超集",
        "duty": "阶段 A：能力缺口不知道装什么时，去生态里搜该用哪个 skill、给本 skill 的补装来源",
        "fallback": "用户也没包 → 用宿主内置 skill 搜索（marketplace-skill-installer / SkillHub 改版）代打，"
                    "仍找不到就如实报「生态里没有」，不硬编一个名字",
        "provision": {
            "mode": "confirm",
            "repo": "vercel-labs/skills",
            "path": "skills/find-skills",
            "cmd": "npx --yes skills@latest add vercel-labs/skills@find-skills -g -y",
            "needs": "与宿主内置 find-skills 同名：装到 ~/.workbuddy/skills/find-skills 会遮蔽内置改版，"
                     "先向用户报明再装；身份只认上游原版（含 npx skills find / skills.sh 特征）",
        },
    },
]

# ---------------------------------------------------------------------------
# 能力标签：稳定意图 -> 匹配关键词。命中 skill 的 name/description 只算「候选」。
# 换环境只重跑本脚本；要加新能力只改这里，SKILL.md 引用的是标签不是名字。
# ---------------------------------------------------------------------------
CAPABILITIES = [
    ("table", "表格 xlsx / xls / csv 读写分析",
     ["sheetagent", "excel-generation", "excel-handler", "表格", "xlsx", "spreadsheet"]),
    ("docx", "Word 文档创作 / 排版",
     ["tencent-docx", "docx", "word", "文档排版", "本地文档"]),
    ("pptx", "PPT 演示文稿",
     ["tencent-pptx", "ardot-slides", "pptx", "演示文稿", "幻灯片"]),
    ("dispatch", "派活登记 / 收回 / 三状态验收",
     ["dispatch-accept-verify", "派活", "待收", "三状态", "叫开工"]),
    ("evidence", "交活前证据核验 / 完成才算数",
     ["evidence-before-done", "证据核验", "没有证据不说", "交活前"]),
    ("ops-notes", "脱敏运营案例记录",
     ["ops-case-notes", "脱敏", "运营记录", "运营案例"]),
    ("skill-find-install", "找该用哪个 skill / 装新 skill",
     ["find-skills", "marketplace-skill-installer", "x_skills", "skill-vault", "安装 skill", "找 skill"]),
    ("ui-design", "UI 视觉与设计规范",
     ["ui-ux-pro-max", "apple-hig", "android-design", "design-taste-frontend", "xuan_design", "界面设计", "设计规范"]),
    ("web-publish", "网站发布 / 上线",
     ["sites", "cloudstudio-deploy", "发布为应用", "上线", "deploy"]),
    ("browser", "浏览器自动化 / 截图 / 抓页面",
     ["agent-browser", "浏览器", "截图", "browser"]),
    ("image-gen", "图片生成与处理",
     ["image-generation", "buddy-image-processing", "miora", "图片生成", "生图"]),
    ("video-gen", "视频生成 / 视频特效",
     ["video-generation", "视频特效", "文生视频", "图生视频"]),
    ("finance", "金融 / 股票 / 基金数据",
     ["westock", "neodata", "finance", "股票", "金融数据"]),
    ("doc-convert", "格式转换 / 文档互转",
     ["html-to-docx", "format-extract", "doc-converter", "格式转换", "互转"]),
]

# 会话注入类：文件系统扫不到，留给模型现场确认，不用快照冒充。
RUNTIME_ONLY = [
    ("tools", "工具（WebSearch/Agent/Bash/…）", "看当前会话的工具清单，不要用本脚本快照"),
    ("connectors", "连接器 / MCP", "看会话注入的 connector-status，需用户授权的先出卡片"),
    ("experts", "专家 / 专家团", "用 search_plugins(type=expert) 现查"),
    ("subagents", "子代理 / 独立上下文", "确认当前会话能否开真实独立上下文做独立复核"),
]

# 调度/分发类 skill：它自己不干活，别当成能力候选。
META_PAT = re.compile(r"routing|orchestrat|router|dispatch-routing|分发|调度|编排|总控", re.I)
# 自己不算自己的能力候选。
SELF_NAMES = {"chengshi", "成事"}

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)
NAME_RE = re.compile(r"^name:\s*(.+?)\s*$", re.M)
DESC_RE = re.compile(r"^description:\s*(.*)$", re.M)

TRUST_HOST = "host"    # 宿主保证加载的目录
TRUST_EXTRA = "extra"  # 用户额外指定，宿主未确认

# 首次调用结果回写：发现阶段不实调用，但调用过就留痕，下次不再把失败项当高置信推。
USAGE_FILE = Path.home() / ".workbuddy" / "chengshi" / "usage.jsonl"


def load_usage():
    """读实测记录 → {(skill_lower, tag): {"fails": n, "last": ts, "note": s}}。

    只看最近一次结果：result=ok 清零，result=fail 累加。文件不存在/坏行都跳过。
    """
    rec = {}
    try:
        lines = USAGE_FILE.read_text(encoding="utf-8").splitlines()
    except Exception:
        return rec
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            d = json.loads(ln)
        except Exception:
            continue
        name = (d.get("skill") or "").strip().lower()
        tag = (d.get("tag") or "").strip()
        if not name or not tag:
            continue
        e = rec.setdefault((name, tag), {"fails": 0, "last": "", "note": ""})
        if d.get("result") == "fail":
            e["fails"] += 1
            e["last"] = d.get("ts", "")
            e["note"] = d.get("note", "")
        elif d.get("result") == "ok":
            e["fails"] = 0
    return rec


def record_usage(tag, skill, result, note=""):
    USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": datetime.now().isoformat(timespec="seconds"),
           "tag": tag, "skill": skill, "result": result, "note": note}
    with open(USAGE_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def parse_skill(path):
    """读 SKILL.md：frontmatter(name/description) + 正文头部 + 目录结构线索。"""
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        try:
            text = path.read_text(encoding="gbk", errors="ignore")
        except Exception:
            return None
    m = FRONTMATTER_RE.match(text)
    body = text[m.end():] if m else text
    fm = m.group(1) if m else ""
    name = NAME_RE.search(fm)
    desc = DESC_RE.search(fm)
    name_v = name.group(1).strip().strip("'\"") if name else path.parent.name
    desc_v = ""
    if desc:
        desc_v = desc.group(1).strip()
        if desc_v in (">-", ">", "|", "|-"):
            tail = fm[desc.end():]
            desc_v = " ".join(
                ln.strip() for ln in tail.splitlines()
                if ln.strip() and not ln.strip().startswith(
                    ("name:", "license:", "metadata:", "version:", "platform:", "agent_created:"))
            )
        desc_v = desc_v.strip("'\"")
    # 第二层确认用的静态线索：有没有可执行入口、有没有参考/资产目录
    d = path.parent
    has_exec = any(d.joinpath("scripts").glob("*"))
    has_refs = any(d.joinpath(x).is_dir() for x in ("references", "templates", "assets"))
    body_flat = re.sub(r"\s+", " ", body)
    # MCP 型 skill：能力来自会话注入的 mcp__ 工具，静态扫描看不出强弱，只能标注
    has_mcp = "mcp__" in body_flat or "mcp__" in desc_v
    return {
        "name": name_v,
        "desc": desc_v[:600],
        "body": body_flat[:1500],
        "path": str(path),
        "has_exec": bool(has_exec),
        "has_refs": bool(has_refs),
        "has_mcp": bool(has_mcp),
    }


def read_root_config(paths):
    """读 roots 配置文件：每行一个路径，支持 # 注释与 ~ 展开。"""
    out = []
    for p in paths:
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        for ln in lines:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            out.append(ln)
    return out


def collect_skill_roots(workspace, extra_roots, config_paths):
    """返回 [(label, Path, trust)]。

    顺序即优先级：项目级 > 用户级 > 插件缓存 > 内置插件 > 配置/命令行追加。
    同名 skill 先到先得——所以项目级必须排在最前，否则项目级覆盖不了用户级。
    **不再扫 Path.cwd()**：工作区由 --workspace 决定，扫 cwd 会把无关目录算进来。
    """
    roots = []
    home = Path.home()

    def add(label, p, trust=TRUST_HOST):
        p = Path(p).expanduser()
        if p.is_dir():
            roots.append((label, p, trust))

    add("项目级", workspace / ".workbuddy" / "skills")
    add("用户级", home / ".workbuddy" / "skills")
    add("插件缓存", home / ".workbuddy" / "plugins" / "cache")

    # 内置插件：路径随平台/安装方式变，列常见候选，命中才算；全不命中要明确报未发现。
    builtin_candidates = [
        Path("/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/resources/plugins"),
        home / "AppData" / "Local" / "Programs" / "WorkBuddy" / "resources" / "plugins",
        home / ".local" / "share" / "WorkBuddy" / "resources" / "plugins",
        Path("/opt/WorkBuddy/resources/plugins"),
    ]
    for c in builtin_candidates:
        add("内置插件", c)

    for r in read_root_config(config_paths):
        add("配置(%s)" % Path(r).name, r, TRUST_EXTRA)
    for i, r in enumerate(extra_roots or []):
        add("额外(%d)" % i, r, TRUST_EXTRA)
    return roots


def scan_skills(workspace, extra_roots, config_paths):
    roots = collect_skill_roots(workspace, extra_roots, config_paths)
    skills = []
    seen = {}
    shadowed = 0
    for label, root, trust in roots:
        for f in sorted(root.rglob("SKILL.md")):
            info = parse_skill(f)
            if not info:
                continue
            key = info["name"].lower()
            if key in seen:
                shadowed += 1
                continue
            info.update({"source": label, "trust": trust})
            seen[key] = info
            skills.append(info)
    return skills, roots, shadowed


def is_meta(skill):
    """调度/分发类判断：**只看名字**。

    曾经把 description 也算进来，结果把「一人总控…」的运营记录、正文提到
    `routing-guide.md` 的数据查询 skill 全判成分派器——按描述判断会误伤。
    名字带 router / orchestrator / routing / 编排 的才是真的只分派不干活。
    """
    return bool(META_PAT.search(skill["name"]))


def identity_check(spec, skill):
    """按身份卡核一个同名 skill 是否真是它：必需文件 + 特征串全中才算。

    名字对上只说明「同名」，不说明「同物」——宿主内置改版常沿用上游名字
    （如 find-skills 换成 SkillHub 实现），按名字报「在位」会让模型照上游文档乱调。
    返回 (ok, 不符项说明)。
    """
    root = Path(skill["path"]).parent
    miss_files = [f for f in spec.get("files", []) if not (root / f).exists()]
    try:
        raw = (root / "SKILL.md").read_text(encoding="utf-8", errors="ignore").lower()
    except Exception:
        raw = ""
    miss_markers = [m for m in spec.get("markers", []) if m.lower() not in raw]
    if not miss_files and not miss_markers:
        return True, ""
    bits = []
    if miss_files:
        bits.append("缺 " + "、".join(miss_files))
    if miss_markers:
        bits.append("缺特征 " + "、".join("「%s」" % m for m in miss_markers))
    return False, "；".join(bits)


def bundle_state(p, skills):
    """伙伴是「一个包多个 skill」时逐个核成员：装壳不等于装全。"""
    bundle = p.get("bundle") or {}
    members = bundle.get("members") or []
    if not members:
        return None
    by_name = {s["name"].lower(): s for s in skills}
    rows = []
    for m in members:
        s = by_name.get(m["name"].lower())
        if not s:
            rows.append({"name": m["name"], "duty": m.get("duty", ""), "state": "缺"})
            continue
        ok, why = identity_check(m, s)
        rows.append({"name": m["name"], "duty": m.get("duty", ""),
                     "state": "在位" if ok else "同名不同物（%s）" % why})
    return {"name": bundle.get("name", ""), "origin": bundle.get("origin", ""), "members": rows,
            "present": sum(1 for r in rows if r["state"] == "在位"), "total": len(rows)}


def match_capabilities(skills, partners, usage=None):
    """两层半匹配：候选(关键词) → 确认(可执行入口/MCP/meta降权) → 置信度+依据。

    三条硬规矩（对应「关键词匹配不可靠」的批评）：
      1. **正文命中不给分**。正文提到某个词只说明"写得全"，不说明"干得了"；
         只有 name/description 命中才算候选，正文提及单独记数、不进主榜。
      2. **低置信不进主榜**。主榜只放 高/中；仅描述命中的降为「疑似」，不参与路由。
      3. **一个 skill 只标一个「主」能力**（得分最高者），其余标「兼」，避免看起来
         四个能力都能干。首次调用失败的候选单列，不再当高置信推。

    仍不做第三层「发现阶段实调用」：静态扫描没有执行 skill 的能力，硬做会把秒级
    发现变成分钟级探测。验证挂到首次调用，结果经 record_usage() 回写本函数读取。
    """
    usage = usage or {}
    by_name = {s["name"].lower(): s for s in skills}

    def entry(s, score, conf, basis, partner=False):
        return {
            "name": s["name"], "score": score, "source": s["source"],
            "trust": s["trust"], "confidence": conf, "basis": basis,
            "partner": partner, "has_exec": s["has_exec"],
        }

    result = []
    partner_tags = {}
    mismatches = []
    bundles = {}
    for p in partners:
        hit = None
        for c in p["candidates"]:
            s = by_name.get(c.lower())
            if not s:
                continue
            ok, why = identity_check(p.get("identity") or {}, s)
            if ok:
                hit = s
            else:
                # 同名不同物：单独记账，不能算在位，也不能悄悄当缺席（用户得知道自己装的是改版）
                mismatches.append({"tag": p["tag"], "role": p["role"], "name": s["name"],
                                   "source": s["source"], "why": why})
            break
        partner_tags.setdefault(p["tag"], []).append((p, hit))
        st = bundle_state(p, skills)
        if st:
            bundles[p["tag"]] = st
        if hit:
            result.append({
                "tag": p["tag"], "label": p["role"], "found": [
                    entry(hit, 1000, "high", "战略伙伴·白名单直通（%s）" % p["group"], True)
                ], "weak": [], "failed": [], "is_partner": True,
                "partner_group": p["group"],
            })

    body_only = []
    partner_tag_names = set(partner_tags.keys())
    for tag, label, keywords in CAPABILITIES:
        if tag in partner_tag_names:
            continue  # 该能力已由伙伴声明，避免重复两行
        strong, weak, failed = [], [], []
        for s in skills:
            if s["name"].lower() in SELF_NAMES:
                continue
            name_l = s["name"].lower()
            desc_l = s["desc"].lower()
            body_l = s["body"].lower()
            name_hits, desc_hits, body_hits = [], [], []
            score = 0
            for kw in keywords:
                k = kw.lower()
                if k in name_l:
                    score += 3
                    name_hits.append(kw)
                elif k in desc_l:
                    score += 1
                    desc_hits.append(kw)
                elif k in body_l:
                    body_hits.append(kw)  # 只记账，不给分
            if body_hits and not score:
                body_only.append((tag, s["name"], body_hits))
                continue
            if not score:
                continue

            hist = usage.get((name_l, tag))
            if hist and hist["fails"] > 0:
                failed.append(entry(
                    s, score, "failed",
                    "首次调用失败 %d 次（%s）%s" % (
                        hist["fails"], hist["last"][:10] or "时间未知",
                        "：" + hist["note"] if hist["note"] else "")))
                continue

            meta = is_meta(s)
            if meta:
                score = max(1, int(score * 0.25))
                conf, basis = "low", "调度/分发类，疑似只分派不干活"
            elif name_hits and s["has_exec"]:
                conf, basis = "high", "name 命中·自带可执行入口"
            elif name_hits and s.get("has_mcp"):
                conf, basis = "medium", "name 命中·靠 MCP 工具，可用性看会话注入"
            elif name_hits and s["has_refs"]:
                conf, basis = "medium", "name 命中·有参考无脚本"
            elif name_hits:
                conf, basis = "medium", "name 命中·无脚本，靠模型按说明执行"
            else:
                conf, basis = "low", "仅描述命中·易误匹配"
            hits = name_hits + desc_hits
            if hits:
                basis += "｜命中：" + "、".join(hits[:4])
            e = entry(s, score, conf, basis)
            (strong if conf in ("high", "medium") else weak).append(e)

        strong.sort(key=lambda x: (-x["score"], x["name"]))
        weak.sort(key=lambda x: x["name"])
        result.append({"tag": tag, "label": label, "found": strong[:4],
                       "weak": weak[:6], "failed": failed[:4], "is_partner": False})

    # 主能力归属：每个 skill 只在得分最高的那个能力下标「主」，其余标「兼」
    best = {}
    for c in result:
        for h in c["found"]:
            if h["partner"]:
                h["primary"] = True
                continue
            cur = best.get(h["name"])
            if cur is None or h["score"] > cur[0]:
                best[h["name"]] = (h["score"], c["tag"])
    for c in result:
        for h in c["found"]:
            if not h["partner"]:
                h["primary"] = best.get(h["name"], (0, None))[1] == c["tag"]

    missing = [p for t in partner_tags for (p, h) in partner_tags[t] if not h]
    stats = {"body_only": body_only, "mismatches": mismatches, "bundles": bundles}
    return result, missing, stats


def render_markdown(caps, skills, roots, runtime, partners, missing, stats=None):
    stats = stats or {}
    body_only = stats.get("body_only") or []
    installed = {s["name"].lower() for s in skills}
    lines = []
    lines.append("# 能力地图 · Capability Map\n")
    lines.append("> 由 `scripts/discover.py` 现场生成，**仅代表本机此刻**。换电脑 / 换会话请重跑，不要照抄别人的表。\n")
    lines.append("> 只统计**本宿主能加载**的目录；命中≠可用。主榜只放 高/中：高=名字对且有可执行入口，"
                 "中=名字对但无脚本（靠模型按说明执行或靠会话注入的 MCP 工具）。"
                 "仅描述命中的降为「疑似」，不参与路由；真实可用性以首次调用为准。\n")
    lines.append("\n扫描到 %d 个 skill，来源：" % len(skills))
    lines.append("、".join("%s(%s)" % (l, p) for l, p, _ in roots) or "(无)")
    if body_only:
        lines.append("\n\n> 另有 %d 个 skill 只在**正文**提到相关词，按纪律不计入候选"
                     "（写得全 ≠ 干得了）：%s" % (
                         len(body_only),
                         "、".join("%s→%s" % (t, n) for t, n, _ in body_only[:5])))
    lines.append("\n\n## 一、能力 → 本机候选（伙伴置顶，其余按匹配度；主=该 skill 的主能力）\n")
    lines.append("| 能力标签 | 说明 | 本机候选（来源·置信度·主/兼） | 状态 |\n|---|---|---|---|\n")
    for c in caps:
        def fmt(h):
            if h["partner"]:
                mark = "★伙伴"
            else:
                mark = {"high": "高", "medium": "中", "low": "低"}.get(h["confidence"], "?")
                mark += "·主" if h.get("primary") else "·兼"
            warn = "⚠" if h["trust"] == TRUST_EXTRA else ""
            return "%s(%s·%s)%s" % (h["name"], h["source"], mark, warn)
        names = ", ".join(fmt(h) for h in c["found"])
        if c["found"]:
            state = "在位"
        elif c.get("weak"):
            state = "仅疑似（不路由）"
        else:
            state = "缺失→降级/破局"
        lines.append("| `%s` | %s | %s | %s |\n" % (c["tag"], c["label"], names or "—", state))
    # 疑似与实测失败单列，不混进主榜
    weak_rows = [(c["tag"], c["weak"]) for c in caps if c.get("weak")]
    fail_rows = [(c["tag"], c["failed"]) for c in caps if c.get("failed")]
    if weak_rows:
        lines.append("\n**疑似（仅描述命中，不参与路由；要用先按证据核一遍）**\n")
        for tag, ws in weak_rows:
            lines.append("\n- `%s`：%s" % (tag, "、".join("%s（%s）" % (w["name"], w["basis"]) for w in ws)))
        lines.append("\n")
    if fail_rows:
        lines.append("\n**实测失败（首次调用报过错，别再用；重试成功请 `--ok` 回写）**\n")
        for tag, fs in fail_rows:
            lines.append("\n- `%s`：%s" % (tag, "、".join("%s（%s）" % (f["name"], f["basis"]) for f in fs)))
        lines.append("\n")
    lines.append("\n## 二、战略伙伴（白名单直通，不靠关键词猜）\n")
    lines.append("| 角色 | 归属 | 候选 | 承担哪一段 | 状态 |\n|---|---|---|---|---|\n")
    bundles = stats.get("bundles") or {}
    mismatches = stats.get("mismatches") or []
    for p in partners:
        inst = "缺席"
        for c in caps:
            if c.get("is_partner") and c["tag"] == p["tag"] and c["partner_group"] == p["group"]:
                inst = "在位 · " + c["found"][0]["name"]
        b = bundles.get(p["tag"])
        if inst != "缺席" and b:
            if b["present"] < b["total"]:
                inst = "半装（%d/%d 成员在位，缺：%s）" % (
                    b["present"], b["total"],
                    "、".join(m["name"] for m in b["members"] if m["state"] != "在位"))
            else:
                inst += "（成员 %d/%d）" % (b["present"], b["total"])
        if inst == "缺席" and b and b["present"]:
            inst = "半装（%d/%d 成员在位，入口缺）" % (b["present"], b["total"])
        if inst == "缺席":
            subs = [s for s in p.get("substitutes", []) if s.lower() in installed]
            if subs:
                inst = "缺席（暂由 %s 代打，仍应补装）" % "、".join(subs)
        elif p.get("variant") and inst.startswith("在位"):
            inst += "（%s）" % p["variant"]
        lines.append("| %s | %s | %s | %s | %s |\n" % (
            p["role"], p["group"], " / ".join(p["candidates"]), p["duty"], inst))
    if bundles:
        lines.append("\n**伙伴包成员（装壳 ≠ 装全，逐个核）**\n")
        for p in partners:
            b = bundles.get(p["tag"])
            if not b:
                continue
            cells = []
            for m in b["members"]:
                mark = {"在位": "✓", "缺": "✗"}.get(m["state"], "!")
                cells.append("`%s` %s" % (m["name"], mark))
            lines.append("\n- %s（%s，共 %d 个 skill）：%s" % (
                b["name"], b["origin"], b["total"], " · ".join(cells)))
            gaps = [m for m in b["members"] if m["state"] != "在位"]
            if gaps:
                lines.append("\n  缺/不符：%s。拿到整包后逐个装：`provision.py %s --from <包> "
                             "--member %s --install`（一次一个，不猜）" % (
                                 "、".join("`%s`（%s）" % (m["name"], m["state"]) for m in gaps),
                                 p["tag"], gaps[0]["name"]))
        lines.append("\n")
    if mismatches:
        lines.append("\n**同名不同物（名字对、内容不是声明的那份，不能按在位用）**\n")
        for m in mismatches:
            lines.append("\n- `%s`（%s · 来自 %s）：%s —— 要么按补装流程装回声明来源，"
                         "要么明确按「宿主改版」用并写清差别" % (
                             m["name"], m["role"], m["source"], m["why"]))
        lines.append("\n")
    if missing:
        lines.append("\n**缺席伙伴：先自动补装；失败就反馈要包（不降级），用户明确没包才降级**\n")
        lines.append("| 角色 | 期望 name | 补装方式 | 命令 / 需要什么 | 自动装失败怎么办 | 用户没包时 |\n")
        lines.append("|---|---|---|---|---|---|\n")
        MODE = {"auto": "直接装（不问用户）", "confirm": "先报明再装", "manual": "直接要包"}
        for p in missing:
            pv = p.get("provision", {})
            ident = p.get("identity") or {}
            how = pv.get("cmd") or pv.get("needs", "")
            subs = [s for s in p.get("substitutes", []) if s.lower() in installed]
            if subs:
                how += "（暂可代打：%s）" % "、".join(subs)
            name = " / ".join(ident.get("accept") or p["candidates"][:1])
            lines.append("| %s | `%s` | %s | %s | 打印 `provision.py %s --request` 要包，不装替代品 | %s |\n" % (
                p["role"], name, MODE.get(pv.get("mode"), "未知"), how, p["tag"], p["fallback"]))
        lines.append("\n> 拿到用户给的包：先 `--from <路径>` 预检（不写盘），"
                     "name / 必需文件 / 内容特征全过才 `--install`；不符即拒绝安装。\n")
    lines.append("\n## 三、会话注入类（脚本扫不到，现场确认）\n")
    lines.append("| 类别 | 说明 | 怎么确认 |\n|---|---|---|\n")
    for tag, label, how in runtime:
        lines.append("| `%s` | %s | %s |\n" % (tag, label, how))
    lines.append("\n## 四、使用纪律\n")
    lines.append("- 路由时按「能力标签」找候选；有 ★ 伙伴先用伙伴，不要自己重造。\n")
    lines.append("- 标「主」的才是这个 skill 的本职；标「兼」的能用但别当首选，同一段最多挑 2 个。\n")
    lines.append("- 「疑似」和「实测失败」不当候选用；要用先按证据核，别拿关键词命中当能力。\n")
    lines.append("- 首次调用失败 → `discover.py --fail <tag>:<skill> --note \"报什么错\"` 回写；"
                 "之后成功 → `--ok` 清掉，别让一次偶发失败永久拉黑。\n")
    lines.append("- 缺失能力如实标缺失，别假装调到了；环境里没有真实独立上下文就写「未独立复核」。\n")
    return "".join(lines)


def main():
    ap = argparse.ArgumentParser(description="扫描本机能力，生成成事的能力地图")
    ap.add_argument("--workspace", default=os.environ.get("WORKBUDDY_WORKSPACE", str(Path.cwd())))
    ap.add_argument("--extra-root", action="append", default=[])
    ap.add_argument("--config", action="append", default=[])
    ap.add_argument("--stdout-only", action="store_true")
    ap.add_argument("--fail", metavar="TAG:SKILL", help="回写首次调用失败，如 table:ardot-ui-design")
    ap.add_argument("--ok", metavar="TAG:SKILL", help="回写调用成功，清掉该候选的失败记录")
    ap.add_argument("--note", default="", help="配合 --fail 记录报错摘要")
    args = ap.parse_args()

    for raw, res in ((args.fail, "fail"), (args.ok, "ok")):
        if not raw:
            continue
        if ":" not in raw:
            ap.error("--fail/--ok 需要 <tag>:<skill> 形式，例如 table:ardot-ui-design")
        tag, skill = [x.strip() for x in raw.split(":", 1)]
        record_usage(tag, skill, res, args.note)
        print("[recorded] %s %s → %s（下次生成地图生效）" % (res, skill, tag), file=sys.stderr)
        return

    ws = Path(args.workspace).expanduser()
    config_paths = [ws / ".workbuddy" / "chengshi" / "roots.txt",
                    Path.home() / ".workbuddy" / "chengshi" / "roots.txt"]
    config_paths += [Path(c).expanduser() for c in args.config]

    skills, roots, shadowed = scan_skills(ws, args.extra_root, config_paths)
    caps, missing, stats = match_capabilities(skills, PARTNERS, load_usage())
    md = render_markdown(caps, skills, roots, RUNTIME_ONLY, PARTNERS, missing, stats)

    print(md)
    if shadowed:
        print("[note] %d 个同名 skill 被高优先级目录遮蔽（项目级 > 用户级 > 插件 > 内置）" % shadowed,
              file=sys.stderr)

    if not args.stdout_only:
        outdir = ws / ".workbuddy" / "chengshi" / "runs" / "_discovery"
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "capability-map.md").write_text(md, encoding="utf-8")
        payload = {
            "generated_from": str(ws),
            "roots": [(l, str(p), t) for l, p, t in roots],
            "shadowed": shadowed,
            "skills": skills,
            "capabilities": caps,
            "partners": [dict(p, installed=any(
                c.get("is_partner") and c["tag"] == p["tag"] and c["partner_group"] == p["group"]
                for c in caps)) for p in PARTNERS],
            "missing_partners": [p["role"] for p in missing],
            "partner_bundles": stats.get("bundles") or {},
            "partner_mismatches": stats.get("mismatches") or [],
            "runtime_only": [{"tag": t, "label": l, "how": h} for t, l, h in RUNTIME_ONLY],
        }
        (outdir / "capability-map.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("\n[written] %s" % outdir, file=sys.stderr)


if __name__ == "__main__":
    main()
