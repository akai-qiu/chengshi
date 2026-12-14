# -*- coding: utf-8 -*-
"""成事 · 战略伙伴补装器（含「装不上要包 → 预检 → 才安装」闭环）。

策略（用户定的）：
  1. 伙伴缺席 → 先自动补装（npx / GitHub 直拉）。
  2. 自动补装失败 → **不降级、不找替代品**，打印「需要安装包」的反馈，等用户给包。
  3. 用户给包 → **默认只预检，不写盘**；身份核对全过，加 --install 才真正安装。
  4. 用户明确没有包 → 才降级（这一步由调用方按契约写清）。

用法：
  python scripts/provision.py --list                     # 谁在位、谁缺席、怎么补
  python scripts/provision.py research                    # 自动补装
  python scripts/provision.py --all-auto                  # 补齐所有 auto 档
  python scripts/provision.py rea --confirm               # confirm 档必须显式确认
  python scripts/provision.py research --request          # 只打印「要什么包」的模板
  python scripts/provision.py research --from ~/Downloads/research.zip
                                                          # 预检（不写入）
  python scripts/provision.py research --from ~/Downloads/research.zip --install
                                                          # 预检通过才安装
  python scripts/provision.py research --from ~/Downloads/research.zip --install --accept-warnings
                                                          # 预检有风险项，确认后仍要装

防止装错（硬门禁，任一不过就拒绝，绝不"凑合装"）：
  G1 包里只能有一个能确定的 skill 根；多个 SKILL.md 且 name 无法唯一命中 → 拒绝
  G2 frontmatter 的 name 必须精确等于身份卡的 accept（不做模糊、不改名）
  G3 身份卡要求的文件必须齐全
  G4 SKILL.md 必须命中身份卡全部特征串（防同名不同物）
  G5 目标目录已有同名但内容不同 → 必须 --replace，且先备份
  G6 预检出现系统级文件 / 多个 SKILL.md 等风险项 → 必须 --accept-warnings 才装

退出码：0 成功/预检通过 · 1 补装失败 · 2 用法/找不到 · 3 confirm 未确认
        4 身份核对拒绝 · 5 目标已存在冲突 · 6 有未确认的风险项
"""
import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from discover import PARTNERS, parse_skill  # noqa: E402

HOME = os.path.expanduser("~")
USER_SKILLS = os.path.join(HOME, ".workbuddy", "skills")
AGENTS_SKILLS = os.path.join(HOME, ".agents", "skills")
GITHUB_API = "https://api.github.com/repos/%s/contents/%s"
STATE_DIR = os.path.join(HOME, ".workbuddy", "chengshi")
PROVENANCE = os.path.join(STATE_DIR, "partner-provenance.json")
BACKUP_DIR = os.path.join(STATE_DIR, "backups")
JUNK = {"__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini"}
BINARY_EXT = {".exe", ".dll", ".so", ".dylib", ".node", ".pkg", ".msi", ".bin", ".app"}


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------
def installed_names():
    names = set()
    for root in (USER_SKILLS, os.path.join(HOME, ".workbuddy", "plugins", "cache")):
        if not os.path.isdir(root):
            continue
        for dirpath, _, files in os.walk(root):
            if "SKILL.md" in files:
                names.add(os.path.basename(dirpath).lower())
                info = parse_skill(Path(dirpath) / "SKILL.md")
                if info:
                    names.add(info["name"].lower())
    return names


def identity_of(p):
    return p.get("identity") or {}


def accept_names(p):
    ident = identity_of(p)
    return ident.get("accept") or p["candidates"][:1]


def find_partner(q):
    q = q.lower()
    for p in PARTNERS:
        pool = [p["tag"], p["role"]] + p["candidates"] + accept_names(p)
        if q in [x.lower() for x in pool]:
            return p
    for p in PARTNERS:
        if q in " ".join(p["candidates"]).lower():
            return p
    return None


def partner_installed(p, names):
    return any(c.lower() in names for c in p["candidates"])


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_sha256(root):
    """目录内容指纹：排序后的 相对路径 + 文件内容，忽略 junk。"""
    h = hashlib.sha256()
    for dirpath, _, files in os.walk(root):
        for fn in sorted(files):
            if fn in JUNK:
                continue
            p = os.path.join(dirpath, fn)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            h.update(rel.encode("utf-8"))
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
    return h.hexdigest()


def fingerprint(src):
    if os.path.isfile(src) and src.lower().endswith(".zip"):
        return "zip", sha256_file(src)
    if os.path.isdir(src):
        return "dir", tree_sha256(src)
    return None, None


# ---------------------------------------------------------------------------
# 解包
# ---------------------------------------------------------------------------
def _fix_zip_name(raw):
    """Windows 中文 zip 常是 GBK 且无 UTF-8 标志位，按 cp437 误读；这里还原。"""
    if raw.isascii():
        return raw
    try:
        return raw.encode("cp437").decode("gbk")
    except Exception:
        return raw


def safe_extract(zf, dest):
    """解压并挡 zip slip / 绝对路径 / 符号链接。"""
    for info in zf.infolist():
        name = _fix_zip_name(info.filename).replace("\\", "/")
        parts = [x for x in name.split("/") if x not in ("", ".")]
        if name.startswith("/") or ".." in parts:
            raise ValueError("压缩包含越界路径，拒绝解压：%s" % info.filename)
        if info.is_dir():
            continue
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError("压缩包含符号链接，拒绝解压：%s" % name)
        target = os.path.join(dest, *parts)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zf.open(info) as f, open(target, "wb") as out:
            shutil.copyfileobj(f, out)


def copy_dir(src, dest):
    def ignore(d, names):
        return [n for n in names if n in JUNK]
    shutil.copytree(src, dest, dirs_exist_ok=True, ignore=ignore, symlinks=False)


# ---------------------------------------------------------------------------
# 定位 + 身份核对
# ---------------------------------------------------------------------------
def skill_roots(tmp):
    """找包里所有「可能是一个 skill 根」的目录（深度 ≤ 2，避免把示例文件当 skill）。"""
    found = []
    for cur, dirs, files in os.walk(tmp):
        rel = os.path.relpath(cur, tmp)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = [d for d in dirs if d not in JUNK]
        if depth > 2:
            dirs[:] = []
            continue
        if "SKILL.md" in files:
            found.append(cur)
    found.sort(key=lambda x: len(x))
    pruned = []
    for f in found:
        if not any(f.startswith(q + os.sep) for q in pruned):
            pruned.append(f)
    return pruned


def pick_root(tmp, p, member=None):
    roots = skill_roots(tmp)
    if not roots:
        return None, "包里找不到 SKILL.md"
    if member:
        # 明确点名成员：只认 frontmatter name 精确等于的那一个，绝不"看着像"就装
        for r in roots:
            info = parse_skill(Path(r) / "SKILL.md") or {}
            if (info.get("name") or "").lower() == member.lower():
                return r, "按 --member %s 精确命中（包内共 %d 个 skill）" % (member, len(roots))
        listed = ", ".join(sorted({(parse_skill(Path(r) / "SKILL.md") or {}).get("name", "?") for r in roots}))
        return None, "包里没有 name=%s 的 skill（包内有：%s）" % (member, listed)
    if len(roots) == 1:
        return roots[0], ""
    accepted = {a.lower() for a in accept_names(p)}
    hits = []
    for r in roots:
        info = parse_skill(Path(r) / "SKILL.md")
        nm = (info or {}).get("name", "").lower()
        if nm in accepted:
            hits.append((r, nm))
    if len(hits) == 1:
        return hits[0][0], "包里有 %d 个 skill，按 name 唯一命中挑选" % len(roots)
    listed = ", ".join(sorted({(parse_skill(Path(r) / "SKILL.md") or {}).get("name", "?") for r in roots}))
    return None, "包里有 %d 个 skill（%s），无法唯一确定，请只给一个" % (len(roots), listed)


def resolve_identity(p, member=None):
    """返回 (ident, accepts)。装「一包多 skill」里的某个成员时，用成员自己的身份卡。"""
    if member:
        members = (p.get("bundle") or {}).get("members") or []
        for m in members:
            if m["name"].lower() == member.lower():
                ident = dict(m)
                ident.setdefault("origin", (p.get("bundle") or {}).get("origin", p.get("source", "")))
                ident.setdefault("files", ["SKILL.md"])
                return ident, [m["name"]]
        return None, []
    return identity_of(p), accept_names(p)


def verify_identity(root, p, member=None):
    """返回 [(level, text)]，level: ok / warn / bad。"""
    checks = []
    ident, accepts = resolve_identity(p, member)
    if ident is None:
        return [("bad", "身份卡里没有成员 %s —— 拒绝" % member)]
    skill_md = os.path.join(root, "SKILL.md")
    if not os.path.isfile(skill_md):
        return [("bad", "缺少 SKILL.md")]

    raw = open(skill_md, "rb").read().decode("utf-8", "ignore")
    info = parse_skill(Path(skill_md))
    got = (info or {}).get("name", "")
    if not info:
        checks.append(("bad", "frontmatter 解析失败，无法确认身份"))
    elif got.lower() in [a.lower() for a in accepts]:
        checks.append(("ok", "name = %s（与身份卡一致）" % got))
    else:
        checks.append(("bad", "name = %s，身份卡要求 %s —— 名字不符，拒绝" % (got or "?", " / ".join(accepts))))

    desc = ((info or {}).get("desc") or "").strip().replace("\n", " ")
    checks.append(("ok", "description: %s" % (desc[:110] + ("…" if len(desc) > 110 else ""))))

    for rel in ident.get("files", []):
        ok = os.path.isfile(os.path.join(root, *rel.split("/")))
        checks.append(("ok" if ok else "bad", "必需文件 %s %s" % (rel, "存在" if ok else "缺失")))

    low = raw.lower()
    for m in ident.get("markers", []):
        ok = m.lower() in low
        checks.append(("ok" if ok else "bad", "特征串「%s」%s" % (m, "命中" if ok else "未命中")))

    risky = []
    for dirpath, _, files in os.walk(root):
        for fn in files:
            if os.path.splitext(fn)[1].lower() in BINARY_EXT or fn in ("install.sh", "install.ps1"):
                risky.append(os.path.relpath(os.path.join(dirpath, fn), root))
    if risky:
        checks.append(("warn", "包含系统级文件：%s —— 确认来源可信再装" % ", ".join(risky[:5])))

    nested = 0
    for dirpath, _, files in os.walk(root):
        if "SKILL.md" in files:
            nested += 1
    if nested > 1:
        checks.append(("warn", "目录里有 %d 个 SKILL.md，可能夹带了别的 skill" % nested))
    return checks


def file_inventory(root, limit=18):
    items = []
    for dirpath, _, files in os.walk(root):
        for fn in sorted(files):
            if fn in JUNK:
                continue
            p = os.path.join(dirpath, fn)
            items.append((os.path.relpath(p, root).replace(os.sep, "/"), os.path.getsize(p)))
    items.sort()
    total = len(items)
    shown = ["%s (%s)" % (n, _human(s)) for n, s in items[:limit]]
    if total > limit:
        shown.append("… 共 %d 个文件" % total)
    return shown, total


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d%s" % (n, unit)) if unit == "B" else ("%.1f%s" % (n, unit))
        n /= 1024.0


# ---------------------------------------------------------------------------
# 记录 + 索取模板
# ---------------------------------------------------------------------------
def record_provenance(p, name, fp_kind, fp_hash, origin, source_kind, dest, checks):
    os.makedirs(STATE_DIR, exist_ok=True)
    data = []
    if os.path.isfile(PROVENANCE):
        try:
            data = json.load(open(PROVENANCE, encoding="utf-8"))
        except Exception:
            data = []
    data.append({
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "role": p["role"], "tag": p["tag"], "name": name,
        "fingerprint_kind": fp_kind, "sha256": fp_hash,
        "origin": origin, "source": source_kind, "dest": dest,
        "identity_checks": [t for lv, t in checks if lv == "ok"],
    })
    with open(PROVENANCE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def print_request(p):
    ident = identity_of(p)
    pv = p.get("provision", {})
    bundle = p.get("bundle") or {}
    members = bundle.get("members") or []
    print("")
    print("=" * 66)
    print("【需要你提供安装包】%s（%s）" % (p["role"], p["group"]))
    print("=" * 66)
    print("本机缺这个伙伴，自动补装没成功。给我安装包就行，我来装。")
    print("")
    print("要什么：")
    print("  skill 名（frontmatter 必须精确等于）：%s" % " / ".join(accept_names(p)))
    print("  来源：%s" % (ident.get("origin") or p.get("source", "?")))
    if pv.get("repo"):
        print("  仓库：%s → %s" % (pv.get("repo"), pv.get("path", "")))
    print("  必须包含：%s" % "、".join(ident.get("files", ["SKILL.md"])))
    print("  内容特征：%s" % "、".join("「%s」" % m for m in ident.get("markers", [])))
    if members:
        print("")
        print("这是一个**伙伴包**（%s，共 %d 个 skill），装壳不等于装全：" % (
            bundle.get("name", ""), len(members)))
        for i, m in enumerate(members, 1):
            print("  %d. %s —— %s" % (i, m["name"], m.get("duty", "")))
        print("  整包给我最省事（zip 里每个 skill 一个目录）；缺哪个我按 --member 单个装，不猜。")
    print("")
    print("怎么给（任选一种）：")
    print("  A. 压缩包：.zip，解压后顶层是 %s/ 或直接是 SKILL.md" % accept_names(p)[0])
    print("  B. 目录：本机任意路径，例如 ~/Downloads/%s" % accept_names(p)[0])
    print("")
    print("拿到后我会先**预检不写入**，把这些摊给你看：包指纹、name、文件清单、特征命中情况。")
    print("任一项不符我会**拒绝安装**并列出差异，不会改名硬装、不会拿同名不同来源的包顶替。")
    print("放好后把路径发我即可。")
    print("=" * 66)


# ---------------------------------------------------------------------------
# 自动补装（网络）
# ---------------------------------------------------------------------------
def try_npx(p):
    cmd = p.get("provision", {}).get("cmd")
    if not cmd:
        return False, "无 npx 命令"
    if not shutil.which("npx"):
        return False, "本机没有 npx"
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return False, "npx 超时（180s）"
    out = ((r.stdout or "") + (r.stderr or "")).replace("\r", "\n")
    if r.returncode != 0:
        tail = [ln for ln in out.splitlines() if ln.strip()][-3:]
        return False, "npx 退出 %d: %s" % (r.returncode, " / ".join(tail)[:300])
    return True, "npx 安装成功"


def gh_get(repo, path):
    req = urllib.request.Request(GITHUB_API % (repo, path), headers={
        "User-Agent": "chengshi-provision", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def gh_pull(repo, path, dest):
    n = 0
    items = gh_get(repo, path)
    if isinstance(items, dict):
        items = [items]
    for it in items:
        if it["type"] == "dir":
            n += gh_pull(repo, it["path"], os.path.join(dest, it["name"]))
        elif it["type"] == "file":
            data = gh_get(repo, it["path"])
            raw = base64.b64decode(data["content"])
            target = os.path.join(dest, "SKILL.md") if it["name"] == "SKILL.md" \
                else os.path.join(dest, it["name"])
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(raw)
            n += 1
    return n


def provision(p, dest_root, confirm=False):
    pv = p.get("provision", {})
    mode = pv.get("mode", "manual")
    name = accept_names(p)[0]
    dest = os.path.join(dest_root, name)

    subs = [s for s in p.get("substitutes", []) if s.lower() in installed_names()]
    if subs:
        print("[note] 本机有替代品 %s —— 只算代打，不销项，正式伙伴仍要装。" % "、".join(subs))

    if mode == "manual":
        print("[manual] %s 没有公共来源，自动装不了。" % p["role"])
        print_request(p)
        return 2
    if mode == "confirm" and not confirm:
        print("[confirm] %s 属于系统级安装，必须先向用户报明再加 --confirm。" % p["role"])
        print("          命令：%s" % pv.get("cmd"))
        print("          额外需要：%s" % pv.get("needs", ""))
        return 3

    print("[1/3] 尝试官方安装器 ...")
    ok, msg = try_npx(p)
    print("      " + msg)
    src_kind = "npx"
    if not ok:
        src = os.path.join(AGENTS_SKILLS, name)
        if os.path.isdir(src):
            copy_dir(src, dest)
            print("[2/3] 从 ~/.agents/skills 复制到 %s" % dest)
            src_kind = "agents-copy"
        else:
            repo, path = pv.get("repo"), pv.get("path")
            if not repo or not path:
                print("[2/3] 无 GitHub 回退信息，补装失败")
                print_request(p)
                return 1
            try:
                n = gh_pull(repo, path, dest)
                print("[2/3] GitHub 直拉 %d 个文件到 %s" % (n, dest))
                src_kind = "github-pull"
            except Exception as e:
                print("[2/3] GitHub 直拉失败：%s" % e)
                print_request(p)
                return 1
    else:
        src = os.path.join(AGENTS_SKILLS, name)
        if os.path.isdir(src) and not os.path.isdir(dest):
            copy_dir(src, dest)
            print("[2/3] 已复制到 WorkBuddy skill 目录")

    # 3. 校验（与安装包同一套身份门禁）
    checks = verify_identity(dest, p)
    bad = [t for lv, t in checks if lv == "bad"]
    for lv, t in checks:
        print("      [%s] %s" % ({"ok": "✓", "warn": "!", "bad": "✗"}[lv], t))
    if bad:
        print("[3/3] 校验不通过，拒绝记为在位：%s" % "；".join(bad))
        return 4
    record_provenance(p, name, "dir", tree_sha256(dest), p.get("source", ""), src_kind, dest, checks)
    print("[3/3] 校验通过，已记录来源指纹。")
    print("\n装好了。新装的 skill 可能要**新开会话**才出现在可用列表；在此之前直接读 SKILL.md 执行。")
    print("接着重跑 discover.py 确认伙伴在位。")
    return 0


# ---------------------------------------------------------------------------
# 从用户给的包安装（预检 → 安装）
# ---------------------------------------------------------------------------
def install_from(p, src, dest_root, do_install=False, replace=False,
                 accept_warnings=False, member=None):
    ident, accepts = resolve_identity(p, member)
    if ident is None:
        print("✗ 身份卡里没有成员 %s，拒绝。用 --list 看伙伴包里的成员名。" % member)
        return 4
    name = accepts[0]
    dest = os.path.join(dest_root, name)
    kind, fp = fingerprint(src)
    members = (p.get("bundle") or {}).get("members") or []
    if members and not member:
        # 一包多 skill：不点名就装，等于默认"装个壳就算装完了"——这是最容易装错的场景
        print("=" * 66)
        print("伙伴：%s（%s）是一个**伙伴包**，包内有 %d 个 skill" % (p["role"], p["group"], len(members)))
        print("=" * 66)
        for i, m in enumerate(members, 1):
            print("  %d. %s —— %s" % (i, m["name"], m.get("duty", "")))
        print("")
        print("✗ 未指定 --member，**已拒绝安装**：装壳不等于装全，也不替你从 5 个里挑。")
        print("  用法：python scripts/provision.py %s --from \"%s\" --member %s"
              % (p["tag"], src, members[0]["name"]))
        return 4
    print("=" * 66)
    print("伙伴：%s（%s）· 期望 name：%s" % (p["role"], p["group"], " / ".join(accepts)))
    if member:
        print("成员：%s（%s）" % (member, ident.get("duty", "")))
    print("安装包：%s" % src)
    if not kind:
        print("✗ 既不是 .zip 也不是目录，无法识别。")
        return 2
    print("指纹：%s · sha256=%s" % (kind, fp))
    print("=" * 66)

    tmp = tempfile.mkdtemp(prefix="chengshi-pkg-")
    try:
        if kind == "zip":
            try:
                with zipfile.ZipFile(src) as zf:
                    safe_extract(zf, tmp)
            except Exception as e:
                print("✗ 解压失败：%s" % e)
                return 4
        else:
            copy_dir(src, tmp)

        root, note = pick_root(tmp, p, member)
        if not root:
            print("✗ %s" % note)
            print("  已拒绝安装。请只给单个 skill 的包（顶层就是 SKILL.md 或一层同名目录）。")
            return 4
        if note:
            print("  说明：%s" % note)

        checks = verify_identity(root, p, member)
        print("\n-- 身份核对 --")
        for lv, t in checks:
            print("  [%s] %s" % ({"ok": "✓", "warn": "!", "bad": "✗"}[lv], t))
        bad = [t for lv, t in checks if lv == "bad"]
        warns = [t for lv, t in checks if lv == "warn"]

        names, total = file_inventory(root)
        print("\n-- 文件清单（%d 个）--" % total)
        for line in names:
            print("  " + line)

        if bad:
            print("\n✗ 身份核对不通过，**已拒绝安装**：")
            for t in bad:
                print("   - " + t)
            print("  不会改名硬装，也不会拿同名不同来源的包顶替。请核对来源后重新给我。")
            return 4

        existed = os.path.isdir(dest)
        if existed:
            same = tree_sha256(dest) == tree_sha256(root)
            if same:
                print("\n= 目标已存在且内容一致（%s），无需安装。" % dest)
                return 0
            if not replace:
                print("\n✗ 目标已存在且内容不同：%s" % dest)
                print("  若确认要用这个包覆盖，加 --replace（会先备份到 %s）。" % BACKUP_DIR)
                return 5

        if not do_install:
            print("\n-- 预检通过，未写入 --")
            if warns:
                print("  有 %d 条提醒，装之前先确认。" % len(warns))
            print("  目标位置：%s" % dest)
            print("  确认无误后执行：python scripts/provision.py %s --from \"%s\"%s --install%s%s"
                  % (p["tag"], src, " --member %s" % name if member else "",
                     " --replace" if existed else "",
                     " --accept-warnings" if warns else ""))
            return 0

        if warns and not accept_warnings:
            print("\n✗ 预检有 %d 条需要人工确认的提醒，**未安装**：" % len(warns))
            for t in warns:
                print("   - " + t)
            print("  确认来源可信、内容可接受后，再加 --accept-warnings 安装。")
            return 6

        if existed:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            backup = os.path.join(BACKUP_DIR, "%s-%s" % (name, time.strftime("%Y%m%d-%H%M%S")))
            shutil.copytree(dest, backup)
            print("\n旧版本已备份：%s" % backup)
            shutil.rmtree(dest)

        os.makedirs(os.path.dirname(dest), exist_ok=True)
        copy_dir(root, dest)

        post = verify_identity(dest, p, member)
        post_bad = [t for lv, t in post if lv == "bad"]
        if post_bad:
            print("✗ 写入后复验失败（异常）：%s" % "；".join(post_bad))
            return 4

        record_provenance(p, name, kind, fp, p.get("source", ""), "user-package", dest, checks)
        print("\n✓ 安装完成：%s" % dest)
        print("  已验证 name=%s · 文件 %d 个 · 来源指纹 %s" % (name, total, fp[:16]))
        print("  记录：%s" % PROVENANCE)
        print("  下一步：重跑 discover.py 确认在位；新 skill 可能需新开会话。")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="补装缺席的战略伙伴（含安装包预检）")
    ap.add_argument("target", nargs="?", help="伙伴 tag / 角色名 / 候选名")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--all-auto", action="store_true")
    ap.add_argument("--confirm", action="store_true")
    ap.add_argument("--request", action="store_true", help="只打印「需要什么安装包」")
    ap.add_argument("--from", dest="src", help="用户提供的安装包：.zip 或目录")
    ap.add_argument("--install", action="store_true", help="预检通过后真正写入（不加则只预检）")
    ap.add_argument("--replace", action="store_true", help="目标已存在时覆盖（先备份）")
    ap.add_argument("--accept-warnings", action="store_true",
                    help="预检有系统级文件/多 SKILL.md 等提醒时，确认后仍要安装")
    ap.add_argument("--member", help="伙伴包里要装哪一个成员（solo to team 一包 5 个 skill，必填）")
    ap.add_argument("--dest", default=USER_SKILLS)
    args = ap.parse_args()

    names = installed_names()

    if args.list or (not args.target and not args.all_auto):
        print("| 角色 | 归属 | 状态 | 补装方式 | 期望 name | 必需文件 | 包内成员 |")
        print("|---|---|---|---|---|---|---|")
        MODE = {"auto": "直接装", "confirm": "先报明再装", "manual": "要分发包"}
        for p in PARTNERS:
            st = "在位 · " + next((c for c in p["candidates"] if c.lower() in names), "?") \
                if partner_installed(p, names) else "缺席"
            pv, ident = p.get("provision", {}), identity_of(p)
            members = (p.get("bundle") or {}).get("members") or []
            extra = ""
            if members:
                got = [m["name"] for m in members if m["name"].lower() in names]
                st += "（成员 %d/%d）" % (len(got), len(members))
                extra = " / ".join(m["name"] for m in members)
            print("| %s | %s | %s | %s | %s | %s | %s |" % (
                p["role"], p["group"], st, MODE.get(pv.get("mode"), "?"),
                " / ".join(accept_names(p)), "、".join(ident.get("files", [])), extra))
        return 0

    if args.all_auto:
        todo = [p for p in PARTNERS
                if p.get("provision", {}).get("mode") == "auto" and not partner_installed(p, names)]
        if not todo:
            print("auto 类伙伴都已在位，无需补装。")
            return 0
        rc = 0
        for p in todo:
            print("\n=== %s ===" % p["role"])
            rc = provision(p, args.dest, args.confirm) or rc
        return rc

    p = find_partner(args.target)
    if not p:
        print("找不到伙伴：%s。用 --list 看清单。" % args.target)
        return 2

    if args.request:
        print_request(p)
        return 0

    if args.src:
        if not os.path.exists(args.src):
            print("路径不存在：%s" % args.src)
            return 2
        return install_from(p, os.path.expanduser(args.src), args.dest,
                            do_install=args.install, replace=args.replace,
                            accept_warnings=args.accept_warnings, member=args.member)

    if partner_installed(p, names):
        print("%s 已在位（%s），无需补装。" % (p["role"], p["group"]))
        return 0
    return provision(p, args.dest, args.confirm)


if __name__ == "__main__":
    sys.exit(main())
