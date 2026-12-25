#!/usr/bin/env python3
"""Labor Econ Watch 采集与累积更新脚本（劳动经济学领域全量收录）。

收录策略:
  - NBER Working Papers: 遍历 RePEc 完整最新目录 + 官方 RSS 最新一期，收录其中所有劳动经济学相关论文
  - IZA Discussion Papers: 遍历 RePEc 完整最新目录，收录其中所有劳动经济学相关论文
  - arXiv econ.GN / econ.EM: 按劳动经济学关键词筛选的补充预印本
劳动经济学判定:
  - 原文 JEL 码含 J 类（J00–J88）→ 直接判定为劳动经济学
  - 否则标题命中劳动强关键词，或摘要命中 ≥2 个不同劳动强关键词 → 判定为劳动经济学
标签策略:
  - JEL / 摘要优先使用 RePEc 原文元数据；缺失时按主题词映射推定
  - NBER 日期取官方论文页 citation_publication_date（精确到日）
  - IZA 原文仅给到月份，保留 YYYY-MM，不编造具体日期
  - MANUAL_OVERRIDES 保存人工复核结果，更新时自动重新应用
"""
import re, html, json, datetime, concurrent.futures
from pathlib import Path
import xml.etree.ElementTree as ET
from collections import Counter
import urllib.request

BASE = Path(__file__).resolve().parent
TODAY = datetime.date.today().isoformat()
CACHE_FILE = BASE / '.fetch_cache.json'

TOPIC_RULES = {
    'AI 与就业': ['artificial intelligence', 'generative ai', 'chatgpt', 'automation', 'robot', 'ai-exposed', 'algorithm', 'task'],
    '最低工资': ['minimum wage', 'living wage', 'wage floor'],
    '工资与收入': ['wage', 'earnings', 'income', 'pay gap', 'salary', 'compensation', 'payroll'],
    '失业与搜寻': ['unemployment', 'job search', 'matching', 'vacancy', 'job loss', 'employment', 'hiring', 'job finding'],
    '移民与流动': ['immigration', 'immigrant', 'migration', 'refugee', 'migrant', 'mobility'],
    '教育与技能': ['education', 'schooling', 'skill', 'training', 'college', 'student', 'teacher', 'human capital', 'apprentice'],
    '性别与歧视': ['gender', 'women', 'female', 'discrimination', 'racial', 'minority', 'race'],
    '家庭与生育': ['fertility', 'family', 'childcare', 'child', 'parent', 'mother', 'father', 'household', 'marriage'],
    '健康与劳动': ['health', 'disability', 'sick', 'mental', 'mortality', 'wellbeing', 'well-being', 'sleep', 'pollution'],
    '养老金与退休': ['pension', 'retirement', 'aging', 'ageing', 'social security', 'elderly'],
    '工会与制度': ['union', 'collective bargaining', 'labor law', 'labour law', 'regulation', 'institution'],
    '平台与零工': ['gig', 'platform', 'freelance', 'self-employment', 'remote work', 'flexible work', 'contract'],
    '企业与雇佣': ['firm', 'employer', 'management', 'productivity', 'turnover', 'early-career', 'career', 'entrepreneur'],
    '贫困与社保': ['poverty', 'welfare', 'tanf', 'social assistance', 'unemployment insurance', 'safety net', 'transfer'],
    '犯罪与司法': ['incarceration', 'criminal', 'prison', 'police', 'indigent defense', 'justice'],
    '环境与气候': ['climate', 'pollution', 'green', 'environment', 'carbon', 'heat'],
    '政治与公共政策': ['voting', 'democracy', 'tax', 'policy', 'public sector', 'election'],
    '宏观经济': ['inflation', 'monetary', 'gdp', 'recession', 'macroeconomic', 'fiscal', 'interest rate'],
    '科技与创新': ['innovation', 'technology', 'patent', 'science'],
}
METHOD_RULES = {
    'DID / 事件研究': ['difference-in-differences', 'difference in differences', 'event study'],
    '工具变量 IV': ['instrumental variable', 'instrument', '2sls'],
    '断点回归 RDD': ['regression discontinuity', 'rdd'],
    '随机实验 RCT': ['randomized', 'randomised', 'field experiment', 'experiment', 'rct'],
    '合成控制': ['synthetic control'],
    '结构模型': ['structural model', 'structural estimation', 'dynamic model', 'general equilibrium', 'life-cycle', 'lifetime outcomes'],
    '面板 / 固定效应': ['panel', 'fixed effects', 'longitudinal'],
    '预测 / 机器学习': ['machine learning', 'prediction', 'forecast', 'imputation', 'validation'],
    '理论模型': ['theoretical', 'theory', 'model of', 'framework'],
}
DATA_RULES = {
    '美国 CPS / PSID': ['cps', 'current population survey', 'psid', 'nlsy', 'acs', 'american community survey'],
    '行政数据': ['administrative', 'register', 'tax record', 'tax return', 'social security data', 'linked employer'],
    '中国数据': ['china', 'chinese', 'cfps', 'chip', 'hukou'],
    '欧洲数据': ['germany', 'german', 'sweden', 'swedish', 'switzerland', 'swiss', 'denmark', 'norway', 'france', 'uk', 'british', 'european'],
    '调查数据': ['survey', 'questionnaire', 'panel data'],
}
JEL_BY_TOPIC = {
    'AI 与就业': 'J23', '最低工资': 'J38', '工资与收入': 'J30', '失业与搜寻': 'J64',
    '移民与流动': 'J61', '教育与技能': 'J24', '性别与歧视': 'J16', '家庭与生育': 'J13',
    '健康与劳动': 'I14', '养老金与退休': 'J26', '工会与制度': 'J50', '平台与零工': 'J49',
    '企业与雇佣': 'J23', '贫困与社保': 'I38', '犯罪与司法': 'K42', '环境与气候': 'J79',
    '政治与公共政策': 'H55', '宏观经济': 'E00', '科技与创新': 'O30',
}
ARXIV_LABOR_HINT = ['labor', 'labour', 'worker', 'employment', 'unemploy', 'wage', 'earnings',
                    'job search', 'job loss', 'hiring', 'career', 'income', 'human capital',
                    'education', 'schooling', 'migration', 'immigrant', 'pension', 'retire',
                    'union', 'gender gap', 'minimum wage', 'fertility', 'childcare', 'gig',
                    'platform work', 'discrimination', 'training', 'labor supply', 'labor market']
# 劳动经济学强关键词（用于没有 J 类 JEL 时的文本判定）
LABOR_STRONG = [
    'labor market', 'labour market', 'labor supply', 'labour supply', 'labor demand',
    'wage', 'wages', 'earnings', 'employment', 'unemployment', 'unemployed', 'worker', 'workers',
    'job search', 'job loss', 'job displacement', 'job mobility', 'hiring', 'vacancy', 'vacancies',
    'human capital', 'schooling', 'education', 'skill', 'skills', 'training', 'apprentice',
    'migration', 'immigrant', 'immigrants', 'migrant', 'pension', 'retirement', 'social security',
    'union', 'collective bargaining', 'minimum wage', 'gender gap', 'discrimination', 'fertility',
    'childcare', 'parental', 'maternity', 'labor force', 'labour force', 'labor participation',
    'occupational', 'occupation', 'career', 'promotion', 'wage gap', 'pay gap', 'income inequality',
    'working hours', 'work hours', 'remote work', 'working from home', 'gig economy', 'platform work',
    'self-employment', 'entrepreneur', 'productivity', 'time allocation', 'commuting', 'commute',
    'unemployment insurance', 'welfare', 'eitc', 'tanf', 'poverty', 'social assistance',
    'disability', 'sick leave', 'absenteeism', 'employee', 'employees', 'employer', 'employers',
    'layoff', 'layoffs', 'worker mobility', 'job polarization', 'task content', 'automation',
]
MANUAL_OVERRIDES = {
    'nberw36153': {'topics': ['失业与搜寻', '工资与收入', '企业与雇佣'], 'methods': ['结构模型', '理论模型'], 'jel': ['J23', 'J30', 'J64'], 'data': ['行政数据']},
    'nberw36155': {'topics': ['教育与技能', '失业与搜寻'], 'methods': ['DID / 事件研究'], 'jel': ['J24', 'J64'], 'data': []},
    'nberw36157': {'topics': ['家庭与生育', '失业与搜寻', '工资与收入', '贫困与社保'], 'methods': ['实证分析'], 'jel': ['J13', 'J22', 'J64'], 'data': []},
    'nberw36158': {'topics': ['企业与雇佣', '家庭与生育'], 'methods': ['实证分析'], 'jel': ['J23', 'J24'], 'data': ['行政数据']},
    'nberw36159': {'topics': ['教育与技能', '家庭与生育'], 'methods': ['随机实验 RCT'], 'jel': ['J24', 'J13'], 'data': []},
    'nberw36166': {'topics': ['AI 与就业', '教育与技能', '工资与收入'], 'methods': ['理论模型'], 'jel': ['J23', 'J24'], 'data': []},
}

def get(url, timeout=18, retry=1):
    last = None
    for _ in range(retry + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36'})
            return urllib.request.urlopen(req, timeout=timeout).read().decode('utf-8', 'ignore')
        except Exception as e:
            last = e
    raise last

def meta_content(s, name):
    m = re.search(r'<META\s+NAME="' + re.escape(name) + r'"\s+CONTENT="(.*?)"\s*/?>', s, re.I | re.S)
    if not m: return ''
    return html.unescape(m.group(1).replace("\\'", "'")).strip()

def match(text, rules):
    t = ' ' + text.lower() + ' '
    return [k for k, ws in rules.items() if any(w in t for w in ws)]

def labor_signal(title, summary, jel_raw):
    """返回 (是否劳动经济学相关, 判定依据)。J 类 JEL 优先，其次强关键词。"""
    jels = [j.strip().upper() for j in re.split(r'[;,]', jel_raw or '') if j.strip()]
    j_codes = [j for j in jels if j.startswith('J')]
    if j_codes:
        return True, 'JEL ' + '/'.join(j_codes[:3])
    t = title.lower()
    s = summary.lower()
    title_hits = [w for w in LABOR_STRONG if w in t]
    abs_hits = {w for w in LABOR_STRONG if w in s}
    if title_hits:
        return True, '标题关键词: ' + '/'.join(title_hits[:2])
    if len(abs_hits) >= 2:
        return True, '摘要关键词: ' + '/'.join(sorted(abs_hits)[:3])
    return False, ''

def zh_hint(title):
    pairs = [('generative ai', '生成式 AI'), ('artificial intelligence', '人工智能'), ('chatgpt', 'ChatGPT'),
             ('automation', '自动化'), ('unemployment', '失业'), ('minimum wage', '最低工资'),
             ('immigration', '移民'), ('immigrant', '移民'), ('education', '教育'), ('skill', '技能'),
             ('gender', '性别'), ('women', '女性'), ('retirement', '退休'), ('pension', '养老金'),
             ('union', '工会'), ('gig', '零工'), ('platform', '平台'), ('wage', '工资'),
             ('earnings', '收入'), ('fertility', '生育'), ('childcare', '托育'), ('firm', '企业'),
             ('job search', '求职'), ('matching', '匹配'), ('poverty', '贫困'), ('welfare', '社会救助'),
             ('health', '健康'), ('discrimination', '歧视'), ('training', '培训'), ('career', '职业生涯'),
             ('contract', '合同'), ('productivity', '生产率'), ('migration', '人口流动'),
             ('remote work', '远程工作'), ('self-employment', '自雇'), ('tax', '税收'),
             ('criminal', '犯罪'), ('incarceration', '监禁'), ('pollution', '污染'), ('climate', '气候'),
             ('school shutdown', '学校停课'), ('entrepreneur', '创业'), ('student', '学生'),
             ('inflation', '通胀'), ('monetary', '货币政策'), ('election', '选举'),
             ('innovation', '创新'), ('patent', '专利'), ('unionization', '工会化')]
    seen, u = set(), []
    for en, zh in pairs:
        if en in title.lower() and zh not in seen:
            seen.add(zh); u.append(zh)
    return ('聚焦' + '、'.join(u[:4]) + '等劳动经济学议题，具体识别策略与结论见原文。') if u else '劳动经济学相关研究，具体内容与识别策略见原文。'

def enrich(title, authors, summary='', jel_raw='', key=''):
    text = title + ' ' + summary + ' ' + authors
    topics = match(text, TOPIC_RULES) or ['劳动市场综合']
    jels = [j.strip() for j in re.split(r'[;,]', jel_raw or '') if j.strip()]
    result = {
        'jel': jels[:4] if jels else (sorted({JEL_BY_TOPIC[t] for t in topics if t in JEL_BY_TOPIC})[:3] or ['J00']),
        'jelSource': 'RePEc 原文 JEL' if jels else '按主题映射推定',
        'topics': topics[:4],
        'methods': match(text, METHOD_RULES)[:3] or ['实证分析'],
        'data': match(text, DATA_RULES)[:2],
        'note': zh_hint(title),
    }
    if key in MANUAL_OVERRIDES:
        ov = MANUAL_OVERRIDES[key]
        for k, v in ov.items():
            if k == 'jel' and jels:
                continue
            result[k] = v
    return result

def parse_repec_list(url):
    h = get(url, timeout=30)
    pat = re.compile(r'<LI class="list-group-item[^"]*">\s*<B>\s*(\d+)\s*<A HREF="([^"]+)">(.*?)</A></B>(?:\s*<BR>\s*<I>by</I>\s*(.*?))?(?=\s*<LI|\s*</UL>)', re.S | re.I)
    out = []
    for m in pat.finditer(h):
        num, href, title, authors = m.group(1), m.group(2), m.group(3), m.group(4) or ''
        title = html.unescape(re.sub(r'<[^>]+>', '', title)).strip()
        authors = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', authors))).strip()
        out.append((num, href, title, authors))
    return out

cache = {}
if CACHE_FILE.exists():
    try:
        cache = json.loads(CACHE_FILE.read_text(encoding='utf-8'))
    except Exception:
        cache = {}

def fetch_repec_detail(href):
    key = 'repec|' + href
    if key in cache and cache[key].get('abstract'):
        return cache[key]
    try:
        s = get('https://ideas.repec.org' + href, timeout=15, retry=0)
        det = {
            'abstract': meta_content(s, 'citation_abstract')[:420],
            'jel': meta_content(s, 'jel_code'),
            'pubDate': meta_content(s, 'citation_publication_date'),
        }
        if det['abstract']:
            cache[key] = det
        return det
    except Exception:
        return {'abstract': '', 'jel': '', 'pubDate': ''}

def fetch_nber_date(wp):
    key = 'nberdate|' + wp
    if key in cache:
        return wp, cache[key]
    dt = ''
    try:
        s = get('https://www.nber.org/papers/' + wp, timeout=15, retry=0)
        m = re.search(r'citation_publication_date"\s+content="(\d{4})/(\d{2})/(\d{2})"', s, re.I)
        if m: dt = m.group(1) + '-' + m.group(2) + '-' + m.group(3)
    except Exception:
        pass
    if dt:
        cache[key] = dt
    return wp, dt

def basekey(p):
    return re.sub(r'v\d+$', '', p['id']) if p['id'].startswith('arxiv') else p['id']

s_old = (BASE / 'data.js').read_text(encoding='utf-8')
data = json.loads(s_old[s_old.index('{'):s_old.rindex('}') + 1])
papers = data['papers']
index = {basekey(p): p for p in papers}
old_count = len(papers)
added = 0
refreshed = 0
report = {}
skipped = []

# ---------- 1. IZA Discussion Papers：完整目录 + 劳动经济学筛选 ----------
try:
    iza_list = parse_repec_list('https://ideas.repec.org/s/iza/izadps.html')
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        details = list(ex.map(lambda x: fetch_repec_detail(x[1]), iza_list))
    n = 0
    kept = 0
    for (num, href, title, authors), det in zip(iza_list, details):
        ok, why = labor_signal(title, det['abstract'], det['jel'])
        if not ok:
            skipped.append(('IZA', num, title))
            continue
        kept += 1
        key = 'iza' + num
        pub = det['pubDate'].replace('/', '-')[:7] or '2026'
        authors_list = [a.strip() for a in re.split(r'[&;]', authors) if a.strip()][:8]
        p = {'id': key, 'title': title, 'authors': authors_list,
             'date': pub, 'dateNote': 'IZA DP ' + num, 'dateBasis': 'RePEc 月份（IZA 目录未给逐篇日期）',
             'sortKey': int(num), 'source': 'IZA Discussion Papers', 'sourceType': '工作论文',
             'url': 'https://ideas.repec.org' + href, 'pdf': 'https://docs.iza.org/dp' + num + '.pdf',
             'abstract': det['abstract'], 'matchReason': why,
             'recommended': False, 'pickReason': '', 'replicable': False, 'firstSeen': TODAY}
        p.update(enrich(title, authors, det['abstract'], det['jel'], key))
        if key in index:
            oldp = index[key]
            for k, v in p.items():
                if k in ('recommended', 'pickReason', 'replicable', 'firstSeen'): continue
                if k == 'abstract' and oldp.get('abstract') and not v: continue
                oldp[k] = v
            refreshed += 1
        else:
            papers.append(p); index[key] = p; added += 1; n += 1
    report['IZA'] = {'catalog': len(iza_list), 'labor_econ': kept, 'new': n, 'skipped': len(iza_list) - kept}
except Exception as e:
    report['IZA'] = 'failed: ' + repr(e)

# ---------- 2. NBER Working Papers：完整目录 + RSS + 劳动经济学筛选 ----------
try:
    nber_list = parse_repec_list('https://ideas.repec.org/s/nbr/nberwo.html')
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        details = list(ex.map(lambda x: fetch_repec_detail(x[1]), nber_list))
    existing_nums = {x[0] for x in nber_list}
    rss = get('https://www.nber.org/rss/new.xml', timeout=25)
    rss_items = re.findall(r'<item>(.*?)</item>', rss, re.S)
    rss_map = {}
    for it in rss_items:
        t = re.search(r'<title>(.*?)</title>', it, re.S)
        d = re.search(r'<description>(.*?)</description>', it, re.S)
        l = re.search(r'<link>(.*?)</link>', it, re.S)
        if not (t and d and l): continue
        url = l.group(1).split('#')[0].strip()
        mm = re.search(r'/papers/(w\d+)$', url)
        if mm:
            num = mm.group(1).lstrip('w')
            rss_map[num] = (html.unescape(re.sub(r'<[^>]+>', '', t.group(1))).strip(),
                            html.unescape(re.sub(r'<[^>]+>', '', d.group(1))).strip(), url)
    for num, (raw_title, summary, url) in rss_map.items():
        if num not in existing_nums:
            nber_list.append((num, '', raw_title, ''))
            details.append({'abstract': summary[:420], 'jel': '', 'pubDate': ''})
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        dates = dict(ex.map(fetch_nber_date, [x[0] for x in nber_list]))
    n = 0
    kept = 0
    for (num, href, title, authors), det in zip(nber_list, details):
        wp = 'w' + num
        key = 'nber' + wp
        if href:
            title_clean = title
            authors_list = [a.strip() for a in re.split(r'[&;]', authors) if a.strip()][:8]
            url = 'https://www.nber.org/papers/' + wp
            summary = det['abstract']
        else:
            raw_title, _, author_str = rss_map[num][0].partition(' -- by ')
            title_clean = raw_title.strip()
            authors_list = [a.strip() for a in author_str.split(',') if a.strip()][:8]
            url = rss_map[num][2]
            summary = det['abstract']
        ok, why = labor_signal(title_clean, summary, det['jel'])
        if not ok:
            skipped.append(('NBER', num, title_clean))
            continue
        kept += 1
        dt = dates.get(wp) or ''
        if not dt:
            # 官方页面超时时的回退：用 RePEc 月份，不编造具体日期
            pub = (det.get('pubDate') or '').replace('/', '-')[:7]
            if pub:
                dt = pub[:7]
        p = {'id': key, 'title': title_clean, 'authors': authors_list,
             'date': dt or '2026', 'dateNote': 'NBER WP ' + wp,
             'dateBasis': 'NBER 官方发布日期' if len(dt) == 10 else 'RePEc 月份（官方页面未取到精确日期）',
             'sortKey': dt.replace('-', '') or num,
             'source': 'NBER Working Papers', 'sourceType': '工作论文',
             'url': url, 'pdf': 'https://www.nber.org/system/files/working_papers/' + wp + '/' + wp + '.pdf',
             'abstract': summary, 'matchReason': why,
             'recommended': False, 'pickReason': '', 'replicable': False, 'firstSeen': TODAY}
        p.update(enrich(title_clean, ' '.join(authors_list), summary, det['jel'], key))
        if key in index:
            oldp = index[key]
            for k, v in p.items():
                if k in ('recommended', 'pickReason', 'replicable', 'firstSeen'): continue
                if k == 'abstract' and oldp.get('abstract') and not v: continue
                oldp[k] = v
            refreshed += 1
        else:
            papers.append(p); index[key] = p; added += 1; n += 1
    report['NBER'] = {'catalog': len(nber_list), 'labor_econ': kept, 'new': n, 'skipped': len(nber_list) - kept}
except Exception as e:
    report['NBER'] = 'failed: ' + repr(e)

# ---------- 3. arXiv 劳动相关预印本（补充源） ----------
ns = {'a': 'http://www.w3.org/2005/Atom'}
for cat in ['econ.GN', 'econ.EM']:
    try:
        xml = get('https://export.arxiv.org/api/query?search_query=cat:' + cat + '&sortBy=submittedDate&sortOrder=descending&max_results=60', timeout=25)
        root = ET.fromstring(xml)
        n = 0
        for e in root.findall('a:entry', ns):
            title = re.sub(r'\s+', ' ', (e.findtext('a:title', '', ns) or '')).strip()
            summary = re.sub(r'\s+', ' ', (e.findtext('a:summary', '', ns) or '')).strip()
            aid = (e.findtext('a:id', '', ns) or '').split('/abs/')[-1]
            key = 'arxiv' + re.sub(r'v\d+$', '', aid)
            date = (e.findtext('a:published', '', ns) or e.findtext('a:updated', '', ns) or '')[:10]
            authors = [a.findtext('a:name', '', ns) for a in e.findall('a:author', ns)][:8]
            ok, why = labor_signal(title, summary, '')
            if not ok: continue
            p = {'id': key, 'title': title, 'authors': authors, 'date': date,
                 'dateNote': 'arXiv ' + cat, 'dateBasis': 'arXiv 官方提交日期',
                 'sortKey': date.replace('-', ''), 'source': 'arXiv ' + cat, 'sourceType': '预印本',
                 'url': 'https://arxiv.org/abs/' + aid, 'pdf': 'https://arxiv.org/pdf/' + aid,
                 'abstract': summary[:420], 'matchReason': why,
                 'recommended': False, 'pickReason': '', 'replicable': False, 'firstSeen': TODAY}
            p.update(enrich(title, ' '.join(authors), summary, '', key))
            if key in index:
                oldp = index[key]
                oldp.update({k: v for k, v in p.items() if k not in ('recommended', 'pickReason', 'replicable', 'firstSeen')})
                refreshed += 1
            else:
                papers.append(p); index[key] = p; added += 1; n += 1
        report['arXiv ' + cat] = n
    except Exception as e:
        report['arXiv ' + cat] = 'failed: ' + repr(e)

# ---------- 排序（精选优先，其后按真实发布日期降序，IZA 月份论文按编号降序） ----------
def sort_group(group):
    dated = [p for p in group if len(p['date']) == 10]
    undated = [p for p in group if len(p['date']) != 10]
    dated.sort(key=lambda p: (p['date'], str(p['sortKey'])), reverse=True)
    undated.sort(key=lambda p: p['sortKey'] if isinstance(p['sortKey'], int) else 0, reverse=True)
    return dated + undated
papers = sort_group([p for p in papers if p['recommended']]) + sort_group([p for p in papers if not p['recommended']])

topics = Counter(t for p in papers for t in p['topics'])
methods = Counter(m for p in papers for m in p['methods'])
sources = Counter(p['source'] for p in papers)
cutoff7 = (datetime.date.fromisoformat(TODAY) - datetime.timedelta(days=6)).isoformat()
week7 = [p for p in papers if len(p['date']) == 10 and p['date'] >= cutoff7]
iza_month = [p for p in papers if p['source'] == 'IZA Discussion Papers' and p['date'].startswith(TODAY[:7])]

sources_meta = [
    {'name': 'NBER Working Papers', 'via': 'RePEc 完整目录 + 官方 RSS + 官方发布日期', 'url': 'https://www.nber.org/papers', 'type': '完整目录中全部劳动经济学论文'},
    {'name': 'IZA Discussion Papers', 'via': 'IDEAS/RePEc 完整目录', 'url': 'https://ideas.repec.org/s/iza/izadps.html', 'type': '完整目录中全部劳动经济学论文'},
    {'name': 'arXiv econ.GN', 'via': 'arXiv Atom API', 'url': 'https://export.arxiv.org/', 'type': '劳动相关预印本（补充源）'},
    {'name': 'arXiv econ.EM', 'via': 'arXiv Atom API', 'url': 'https://export.arxiv.org/', 'type': '劳动相关预印本（补充源）'},
    {'name': 'NEP-LAB (RePEc)', 'via': '劳动经济学邮件订阅', 'url': 'https://nep.repec.org/', 'type': '按 JEL J 类每日推送（可按需补充）'},
    {'name': 'JoLE / JHR / ILR Review', 'via': '期刊目录', 'url': 'https://ideas.repec.org/', 'type': '劳动经济学核心期刊（人工补充）'},
]
data['meta'].update({
    'updated': TODAY,
    'generatedAt': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
    'total': len(papers),
    'week7Count': len(week7),
    'week7Start': cutoff7,
    'izaMonthCount': len(iza_month),
    'updateCycle': '每周一 09:00（北京时间）自动更新',
    'sources': sources_meta,
    'lastUpdate': {'added': added, 'updated': refreshed, 'previousTotal': old_count, 'bySource': report},
})
data['taxonomy'] = {
    'topics': [k for k, v in topics.most_common()],
    'methods': [k for k, v in methods.most_common()],
    'jel': ['J00', 'J13', 'J16', 'J22', 'J23', 'J24', 'J26', 'J30', 'J38', 'J49', 'J50', 'J61', 'J64', 'I14', 'I38', 'R21'],
    'topicCounts': dict(topics), 'methodCounts': dict(methods), 'sourceCounts': dict(sources),
}
(BASE / 'data.js').write_text('window.WATCH_DATA = ' + json.dumps(data, ensure_ascii=False, indent=1) + ';\n', encoding='utf-8')
CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding='utf-8')

version = datetime.datetime.now().strftime('%Y%m%d%H%M')
idx = BASE / 'index.html'
s = idx.read_text(encoding='utf-8')
s = re.sub(r'data\.js\?v=\d+', 'data.js?v=' + version, s)
idx.write_text(s, encoding='utf-8')

print('updated:', TODAY, '| total:', len(papers), '| added:', added, '| refreshed:', refreshed)
print('last7days:', len(week7), '(from', cutoff7, ') | IZA this month:', len(iza_month))
print('bySource:', report)
print('sources:', dict(sources))
print('cache-version:', version)
