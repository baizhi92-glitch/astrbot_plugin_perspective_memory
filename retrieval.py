"""Local Chinese lexical retrieval, no remote embedding service."""

import re
from collections import Counter


def _terms(text: str) -> list[str]:
    out: list[str] = []
    for piece in re.findall(r"[A-Za-z0-9_]+|[\u3400-\u9fff]+", text.lower()):
        if re.fullmatch(r"[\u3400-\u9fff]+", piece):
            out.extend(piece[i : i + 2] for i in range(max(1, len(piece) - 1)))
        else:
            out.append(piece)
    return out


def _score(query: str, text: str) -> float:
    q = _terms(query)
    if not q:
        return 0.0
    d = _terms(text)
    if not d:
        return 0.0
    unique = set(q)
    counts = Counter(d)
    overlap = sum(1 for t in unique if counts[t])
    if not overlap:
        return 0.0
    # BM25-shaped lexical score; exact entities and terms remain auditable.
    score = sum(
        (counts[t] * 2.2) / (counts[t] + 1.2 * (0.25 + 0.75 * len(d) / 160))
        for t in unique
    ) / len(unique)
    phrase = query.strip().lower()
    if len(phrase) > 1 and phrase in text.lower():
        score += 1.0
    return score


def query_terms(text):
    terms = list(dict.fromkeys(_terms(text)))
    # Prioritise the latest part of long companion queries.
    return [
        t[:96]
        for t in terms
        if t
        not in {
            "什么",
            "你是",
            "了吗",
            "记得",
            "之前",
            "这个",
            "那个",
            "我们",
            "怎么",
            "我想",
            "你说",
        }
    ][-48:]


def excerpt(text, query, width=260):
    if len(text) <= width:
        return text
    low = text.lower()
    pos = low.find(query.strip().lower())
    if pos < 0:
        hits = [low.find(term) for term in query_terms(query)]
        pos = next((i for i in hits if i >= 0), 0)
    start = max(0, min(pos - width // 3, len(text) - width))
    return (
        ("…" if start else "")
        + text[start : start + width]
        + ("…" if start + width < len(text) else "")
    )


# Alternate surface forms are query expansions, not inferred facts.
ALIASES = (
    (
        "现居",
        "住在",
        "住哪",
        "搬到",
        "搬去",
        "居住",
        "在哪生活",
        "住址",
        "城市",
        "定居",
        "搬家",
    ),
    ("名字", "怎么称呼", "叫什么", "叫我", "昵称", "称呼", "网名", "名字是", "怎么叫"),
    ("生日", "出生", "诞辰", "生辰", "几月几号生"),
    ("喜欢", "爱吃", "偏好", "最爱", "爱喝", "喜好", "钟爱"),
    ("讨厌", "不喜欢", "反感", "不爱", "忌口", "不要吃"),
    ("过敏", "不能吃", "不耐受", "忌口"),
    ("约定", "答应", "说好", "承诺", "约好", "要做", "待办", "还没做", "提醒"),
    ("项目", "进展", "进度", "计划", "方案", "做到哪", "进行到"),
    ("工作", "职业", "上班", "做什么的", "岗位", "任职"),
    ("习惯", "通常", "经常", "平时", "每天", "作息"),
    ("第一次", "初次", "初遇", "认识", "初见", "最早"),
)
FILLERS = re.compile(
    r"你还记得吗|你还记得|还记得|请问|记不记得|能告诉我|记得|到底|后来呢|现在|之前|曾经|当时|以前|最近|最早|第一次|上次|今天|昨天|前天|明天|后天|本周|上周|下周|这周|上个月|这个月|下个月|上星期|星期几|上个星期|这星期|告诉我|一下|是什么|什么|怎么|为什么|哪里|哪个|在哪|还有|是啥|是谁|说过|咱们|我们|聊过|是不是|么样|[吗呢呀啊嘛吧啦哦]|(?:19|20)\d\d年|\d+月\d+[日号]?"
)
HISTORY = re.compile(
    r"以前|曾经|之前|原先|最初|当时|以前|原来|变过|变化|历史|改口|那时|从前|最早|过去|第一(?:回|次)|后来|怎么变|一开始|旧的|最开始|沿革|变迁"
)
INTENTS = {
    "commitment": r"约定|答应|承诺|说好|约好|待办|没做|要做|未完成|欠我|提醒|还要干",
    "project": r"项目|进展|进度|做到哪|完成了没",
    "relationship": r"关系|家人|朋友|同事|伴侣|亲人",
    "routine": r"习惯|通常|作息|平时|经常",
    "preference": r"喜好|偏好|喜欢|爱吃|爱喝|不爱|讨厌|最爱",
    "milestone": r"第一次|初次|初遇|纪念|初见|重要时刻",
    "procedure": r"步骤|做法|流程|方法",
    "summary": r"聊了什么|说了什么|聊过什么|聊过啥|发生了什么|做了什么|回顾|那天聊|日记",
}


def time_range(query, today=None):
    from calendar import monthrange
    from datetime import date, datetime, timedelta

    today = today or datetime.now().astimezone().date()
    try:
        precise = re.search(
            r"(?:(\d{4})[-年/])?(\d{1,2})[月/-](\d{1,2})(?:日|号)?", query
        )
        if precise:
            year, month, day = precise.groups()
            anchor = date(int(year or today.year), int(month), int(day))
            if (
                not year
                and anchor > today
                and re.search("当时|发生|过去|之前|聊过|那天", query)
            ):
                anchor = anchor.replace(year=anchor.year - 1)
            return (anchor.isoformat(),) * 2
        for name, delta in (
            ("大前天", -3),
            ("前天", -2),
            ("昨天", -1),
            ("昨日", -1),
            ("昨晚", -1),
            ("今天", 0),
            ("今晚", 0),
            ("明天", 1),
            ("后天", 2),
        ):
            if name in query:
                return ((today + timedelta(days=delta)).isoformat(),) * 2
        week = re.search(
            r"(上上|上|下|本|这)个?(?:星期|周)([一二三四五六日天])?", query
        )
        if week:
            start = today + timedelta(
                weeks={"上上": -2, "上": -1, "下": 1}.get(week[1], 0),
                days=-today.weekday(),
            )
            if week[2]:
                return (
                    (
                        start
                        + timedelta(
                            days="一二三四五六日".index(week[2].replace("天", "日"))
                        )
                    ).isoformat(),
                ) * 2
            return start.isoformat(), (start + timedelta(days=6)).isoformat()
        relative_month = re.search(
            r"([上下这本])个?月(?=$|[\s、，。！？,]|的|初|末|底|中|内|以来|之前|之后|发生|聊|说|问|做|去|开|工作|记录|约|看|什么|哪|怎么|几|[一二三四五六七八九十]|\d)",
            query,
        )
        if relative_month:
            year, offset = divmod(
                today.year * 12
                + today.month
                - 1
                + {"上": -1, "下": 1}.get(relative_month[1], 0),
                12,
            )
            num = offset + 1
            return date(year, num, 1).isoformat(), date(
                year, num, monthrange(year, num)[1]
            ).isoformat()
        month = re.search(r"(?:(\d{4})年)?(\d{1,2})月", query)
        if month:
            year, num = int(month[1] or today.year), int(month[2])
            return date(year, num, 1).isoformat(), date(
                year, num, monthrange(year, num)[1]
            ).isoformat()
        yr = re.search(r"(去年|前年|今年|\d{4}年)", query)
        if yr:
            year = (
                int(yr[1][:4])
                if yr[1][0].isdigit()
                else today.year - {"去年": 1, "前年": 2}.get(yr[1], 0)
            )
            return f"{year}-01-01", f"{year}-12-31"
    except ValueError:
        return "invalid", "invalid"
    return "", ""


class QueryPlan:
    """Keep time, intent and literal matches distinct from query expansion."""

    def __init__(self, query, context=""):
        self.text = query.strip()[-1200:]
        self.start, self.end = time_range(self.text)
        self.history = bool(
            HISTORY.search(self.text)
            and not re.search("现在|目前|如今|最新", self.text)
        )
        self.first = bool(re.search("第一次|最初|最早|一开始", self.text))
        self.intents = [
            kind for kind, pattern in INTENTS.items() if re.search(pattern, self.text)
        ]
        self.follow = bool(
            re.search(
                "后来呢|然后呢|接着呢|那件事|那个呢|上次那个|刚才说的|刚刚说的|它呢|这件事",
                self.text,
            )
        )
        self.query = self.text + (" " + context[-140:] if self.follow else "")
        self.focus = FILLERS.sub(" ", self.query).strip()
        self.generic = bool(
            re.search(
                "还记得我吗|我是谁|我的信息|了解我|关于我|记住了什么|你记得什么",
                self.text,
            )
        )
        self.casual = bool(
            re.fullmatch(
                r"你好|哈喽|早安|晚上好|晚安|哈哈+|嗯+|哦+|好[的呀]?|行|知道了|在吗|谢谢你?|hi|hello|[^\w]+",
                self.text.strip("！？~。! ?"),
                re.IGNORECASE,
            )
        )
        self.direct = [
            term for term in query_terms(self.focus) if len(term) > 1 or term.isdigit()
        ]
        self.expand = list(
            dict.fromkeys(
                t
                for group in ALIASES
                if any(v in self.query for v in group)
                for word in group
                for t in _terms(word)
                if len(t) > 1 and t not in self.direct
            )
        )
        self.terms = (self.direct + self.expand)[:76]
        self.terms = [
            t
            for t in self.terms
            if t
            not in {
                "我的",
                "你的",
                "对方",
                "我喜",
                "他喜",
                "她喜",
                "喜欢的",
                "我们",
                "有什",
                "为什",
                "么的",
            }
        ]
        self.residence = (
            any(w in self.query for w in ALIASES[0][:-2])
            and not self.history
            and not self.start
        )
        self.quotes = re.findall(r'[“"「《](.{2,60}?)[”"」》]', self.text)
        remainder = self.focus
        for group in ALIASES:
            for synonym in sorted(group, key=len, reverse=True):
                remainder = remainder.replace(synonym, " ")
        remainder = re.sub(
            r"对方|关于|记忆|提到|用户|哪儿|多少|哪天|哪种|哪一|怎样|情况|到底|去了|当初|是不是|能不能|我|你|她|他|的|了|有|是|不|没|说|想|会|和|给|要|还|去|最|在|那|这|哪|啥|过|都|把|到|聊|[?？吗]",
            " ",
            remainder,
        )
        self.anchors = {t for t in _terms(remainder) if len(t) > 1 and not t.isdigit()}
        self.detail = bool(
            re.search(
                "原话|具体说|当时说|怎么说的|说了什么|原文|哪句话|证据", self.text
            )
        )

    def match(self, text):
        low = text.lower()
        tok = set(_terms(low))
        hit = [t for t in self.direct if t in tok]
        expanded = [t for t in self.expand if t in tok]
        exact = any(p.lower() in low for p in self.quotes) or (
            len(self.focus) > 1 and self.focus.lower() in low
        )
        weight = (
            (1.7 if exact else 0)
            + min(1.0, len(hit) / max(1, len(self.direct)))
            + min(0.5, len(expanded) * 0.16)
        )
        return weight, hit[:6], expanded[:4], exact

    def specific(self, text):
        if not self.anchors:
            return True
        terms = set(_terms(text))
        return bool(self.anchors & terms)
