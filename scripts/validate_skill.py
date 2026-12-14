# -*- coding: utf-8 -*-
"""成事 skill 结构自检脚本。

用法：python scripts/validate_skill.py
检查：frontmatter 合法性、触发词覆盖、全仓交叉引用、规则闭环、文件清单。
新增资产或改动主流程后跑一次；失败时非零退出。

注意：本脚本只验证「结构完整、引用不断、关键规则没被删」，
**不验证 skill 是否真能把事办成**。有效性只能靠真实任务跑出来，
证据规则见 SKILL.md 第 5 节与 references/自检清单.md。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
log = []
ok = True


def check(cond, msg):
    global ok
    log.append(('OK  ' if cond else 'FAIL') + ': ' + msg)
    if not cond:
        ok = False


def main():
    text = open(os.path.join(ROOT, 'SKILL.md'), encoding='utf-8').read()

    m = re.match(r'^---\r?\n(.*?)\r?\n---\r?\n', text, re.S)
    check(bool(m), 'frontmatter 分隔符闭合')
    if not m:
        finish()
        return
    fm = m.group(1)

    name_m = re.search(r'^name:[ \t]*(\S+)', fm, re.M)
    check(bool(name_m), 'name 字段存在')
    if name_m:
        check(name_m.group(1) == 'chengshi', 'name = chengshi（实际 %s）' % name_m.group(1))

    desc_m = re.search(r'^description:[ \t]*>-\s*\n((?:[ \t]+.*\n?)+)', fm, re.M)
    check(bool(desc_m), 'description 折叠块格式')
    desc = desc_m.group(1) if desc_m else ''
    if desc_m:
        check(len(desc.strip().splitlines()) >= 3, 'description 含足够触发语境')
    for kw in ('成事', '@成事', '一口气', '统一评审', '不用于'):
        check(kw in desc, 'description 触发词「%s」' % kw)

    n = len(text.splitlines())
    check(n < 500, '正文 %d 行（<500 约束）' % n)

    allrefs = set()
    for dirpath, _, files in os.walk(ROOT):
        for fn in files:
            if not fn.endswith('.md'):
                continue
            c = open(os.path.join(dirpath, fn), encoding='utf-8').read()
            allrefs |= set(re.findall(r'`((?:references|templates|assets|scripts)/[^`]+?)`', c))
    missing = [r for r in sorted(allrefs) if not os.path.isfile(os.path.join(ROOT, r))]
    check(not missing, '全仓 %d 个文件引用，悬空 %d 个' % (len(allrefs), len(missing)))
    for r in missing:
        log.append('      悬空 -> ' + r)

    must = {
        '铁律1 先对齐': '先对齐，再动手',
        '铁律2 不打断': '确认后一口气跑完',
        '铁律3 不问事实': '能自己查到的，不问用户',
        '铁律4 证据': '没有证据不说',
        '铁律5 3轮上限': '最多 3 轮',
        '破局A 自己找': '自己找',
        '破局B 最小单元': '降为最小可执行单元',
        '破局C 最后问用户': '最后才问用户',
        '独立复核': '另起一个',
        '客观验证': '能跑就跑',
        '自检兜底': '自检清单',
        '成长-决策树归档': '决策树归档',
        '成长-资产回写': '资产回写',
        '复杂度分级': '复杂度分级',
        '三段式对应': '三段式是对用户的协作承诺',
        '能力路由表(环境无关)': '能力路由表（环境无关',
        '发现脚本现查': 'discover.py',
        '按标签不按记忆': '按能力标签找候选，不按记忆报名字',
        '铁律2仲裁-缺口型': '缺口型提问',
        '破局A尽力上限': '同类失败累计 2 次',
        '现场保护协议': '现场保护',
        '续跑点': '续跑点',
        '伙伴先用': '有战略伙伴先用伙伴',
        '伙伴缺席先补装': '先补装',
        '补装三档': 'confirm',
        '补装失败反馈要包': '反馈要包',
        '预检不写盘': '预检（默认不写盘）',
        '绝不装错': '绝不装错',
        '不改名硬装': '不改名硬装',
        '只看主能力': '只把标「主」的当该能力的本职',
        '疑似不路由': '「疑似（仅描述命中）」',
        '实测失败回写': '--fail',
        '替代品不销项': '替代品 ≠ 伙伴在位',
        '只算宿主可加载': '本宿主能加载',
        '置信度非可用': '置信度',
        'roots 配置化': 'roots.txt',
        '交付格式': '结果 → 入口 → 验证范围',
        '不虚构能力': '不虚构能力',
        '真实独立上下文': '真实独立上下文',
    }
    for k, v in must.items():
        check(v in text, '规则「%s」已写入' % k)

    expected = [
        'SKILL.md',
        'references/破局手册.md',
        'references/自检清单.md',
        'references/环境发现清单.md',
        'references/战略伙伴.md',
        'templates/共享理解模板.md',
        'templates/决策树模板.md',
        'templates/登记行模板.md',
        'templates/独立复核模板.md',
        'assets/复用资产台账.md',
        'scripts/validate_skill.py',
        'scripts/discover.py',
        'scripts/provision.py',
    ]
    for e in expected:
        check(os.path.isfile(os.path.join(ROOT, e)), '文件 %s' % e)

    # ---- discover.py 防回归：跨平台的两个硬约束 ----
    dpath = os.path.join(ROOT, 'scripts', 'discover.py')
    if os.path.isfile(dpath):
        dsrc = open(dpath, encoding='utf-8').read()
        check('PARTNERS' in dsrc, '发现脚本含 PARTNERS 伙伴白名单')
        check('Path.cwd() / ".workbuddy" / "skills"' not in dsrc,
              '发现脚本不再扫 cwd 的项目级目录（防误扫回归）')
        check('TRUST_EXTRA' in dsrc, '发现脚本区分 host / extra 两种来源可信度')
        check('"confidence"' in dsrc or "'confidence'" in dsrc, '发现脚本输出置信度而非可用结论')
        # ---- 能力匹配可信度：正文不计分 / 低置信不进主榜 / 主兼区分 / 实测回写 ----
        check('body_hits' in dsrc and '只记账，不给分' in dsrc,
              '正文命中的关键词不计分（写得全 ≠ 干得了）')
        check('"weak"' in dsrc and '疑似' in dsrc, '低置信候选单列「疑似」，不进主榜')
        check('"failed"' in dsrc and '实测失败' in dsrc, '首次调用失败的候选单列，不再当高置信推')
        check('USAGE_FILE' in dsrc and 'usage.jsonl' in dsrc, '调用结果回写文件 usage.jsonl 存在')
        check('--fail' in dsrc and '--ok' in dsrc, '支持 --fail / --ok 回写调用结果')
        check('"primary"' in dsrc and '主能力归属' in dsrc, '每个 skill 只标一个主能力，其余标兼')
        check('META_PAT.search(skill["name"])' in dsrc,
              '调度类判断只看名字，不按描述误伤')
        partner_doc = os.path.join(ROOT, 'references', '战略伙伴.md')
        if os.path.isfile(partner_doc):
            pdoc = open(partner_doc, encoding='utf-8').read()
            for grp in ('mattpocock', 'dabingfy', 'REA'):
                check(grp in pdoc and grp in dsrc, '伙伴归属「%s」在契约与脚本两处一致' % grp)
            for kw, desc in (('身份卡', '契约写明身份卡'),
                             ('拒绝安装', '契约写明装错拒绝'),
                             ('反馈要包', '契约写明补装失败先要包')):
                check(kw in pdoc, desc)

    # ---- 伙伴补装：每条伙伴都要写得出「从哪装、怎么装、装不上怎么办」----
    if 'PARTNERS' in dsrc:
        prov = re.findall(r'"provision"\s*:\s*\{[^}]*\}', dsrc, re.S)
        check(len(prov) >= 7, '七条伙伴都带 provision 补装方案（实际 %d）' % len(prov))
        for mode in ('"auto"', '"confirm"', '"manual"'):
            check(mode in dsrc, '补装档位 %s 已定义' % mode)
        check('"substitutes"' in dsrc, '伙伴区分正式候选与替代品（substitutes 不销项）')
        ident = re.findall(r'"identity"\s*:\s*\{.*?\n        \}', dsrc, re.S)
        check(len(ident) >= 7, '每条伙伴都有 identity 身份卡（实际 %d）' % len(ident))
        check('"accept"' in dsrc and '"markers"' in dsrc, '身份卡含 accept 名与内容特征串')
    ppath = os.path.join(ROOT, 'scripts', 'provision.py')
    check(os.path.isfile(ppath), '补装脚本 provision.py 存在')
    if os.path.isfile(ppath):
        psrc = open(ppath, encoding='utf-8').read()
        check('--confirm' in psrc, '补装脚本对 confirm 档要求显式确认')
        check('SKILL.md' in psrc and 'frontmatter' in psrc, '补装脚本装完校验 name，不成功不算装上')
        check('--from' in psrc and '--install' in psrc,
              '支持用户安装包：默认只预检，显式 --install 才写入')
        check('verify_identity' in psrc, '用户安装包必须过身份核对门禁')
        check('print_request' in psrc, '自动补装失败会打印「要什么包」的反馈模板')
        check('safe_extract' in psrc, '解压挡越界路径 / 符号链接')
        check('--accept-warnings' in psrc, '预检有风险项时必须再确认一次才装')
        check('partner-provenance' in psrc, '每次安装留痕（指纹 / 来源 / 核对项）')

    finish()


def finish():
    print('\n'.join(log))
    print('\n=== RESULT: ' + ('PASS' if ok else 'FAIL') + ' ===')
    print('[说明] 以上只是结构自检（字符串在 / 文件在 / 引用不断），')
    print('       不代表 skill 有效性；有效性靠真实任务 + 质量闸门验证。')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
