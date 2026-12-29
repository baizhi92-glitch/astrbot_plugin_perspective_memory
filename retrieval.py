"""Local Chinese lexical retrieval, no remote embedding service."""

import re
from collections import Counter
from dataclasses import dataclass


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


@dataclass(frozen=True)
class SpeechQuery:
    """Independent retrieval constraints; missing ones may come from a prior turn."""

    channel: str
    summary: bool
    follow: bool
    recent: bool
    visibility: bool = False
    dialogue: bool = False
    assistant: bool = False

    def access_note(self):
        scope = "完整私聊记录" if self.channel == "private" else "完整群记录"
        return f"先说明本轮可见范围，仅凭已有片段，不能声称能读取{scope}。"


def speech_ack(text):
    """Only interjections and punctuation can interrupt a chain without ending it."""
    return bool(
        re.fullmatch(
            r"(?:[嗯哦噢啊好唔呃呀诶哎哈欸]|好的|[？！!?，,。…~～\s]){1,10}", text
        )
    )


# Recognize concepts anywhere in the utterance. A channel on its own is
# neither a request to fetch its contents nor authorization to read them.
_CHANNEL = re.compile(
    r"私聊|私信|私下|单聊|一对一|好友消息|群聊|群组|群里|群中|群内|群消息|群对话|群记录|本群|这个群|那个群"
)
_RECORD = re.compile(
    r"记录|消息|发言|原话|对话|聊天|内容|上句|上一句|那句话|上下文|聊的|说的话|发的"
)
_SOURCE = re.compile(
    r"(?:私聊|私信|单聊|群聊|群组)(?:里面?|中|内|的|记忆|记录|消息|提到|说过)|"
    r"(?:只查|只看|只搜|仅限|只要|只说|只回忆)(?:群聊|私聊|私信|单聊)|群里|群中|群内|本群"
)


def _unquoted(text):
    return re.sub(r"“[^”]*”|「[^」]*」|\"[^\"]*\"", "", text)


def _channels(body):
    return {
        "private" if part.startswith(("私", "单", "一", "好")) else "group"
        for part in _CHANNEL.findall(body)
    }


def memory_channel(text):
    """Narrow a topic search only for an explicit, unambiguous source."""
    body = _unquoted(text)
    channels = _channels(body)
    return next(iter(channels)) if len(channels) == 1 and _SOURCE.search(body) else ""


# Public disclosure is opt-in. Parse a complete, first-person directive, not
# keywords discovered in history, a quoted message, or a conversational guess.
_GROUP_DEST = r"(?:在|到)(?:这个群里?|本群|群里|群内|群聊里?)"
_PUBLISH = (
    rf"(?:请|麻烦)?(?:你)?(?:我(?:同意|允许|授权)(?:你)?|可以|请)?"
    rf"(?:直接)?{_GROUP_DEST}(?:直接)?(?:公开|复述|说出来|回答|说)"
)
_OWN_DM = (
    r"(?:(?:我|本人)(?:刚才|刚刚|刚|最近|今天|昨天|前天|上次)?(?:在|的|和你|跟你)?|"
    r"(?:刚才|刚刚|刚|最近|今天|昨天|前天)(?:我|本人)(?:在|的)?)"
    r"(?:私聊|私信|单聊)(?:里|中|里面)?(?:给你|对你|跟你|和你)?"
)
_UTTERANCE = (
    r"(?:(?:说|发|问|讲|聊)(?:了|过|的|你|给你|是){0,3}(?:什么|啥)(?:来着)?|"
    r"(?:说|发|问|讲|聊)?(?:过|了)?的?(?:原话|内容|消息|那句话|话)?)"
)
_AMOUNT = re.compile(r"(?:最后|最近|刚才|上)?([一二两三四五1-5])(?:条|句)")


def public_quote_request(text):
    """Return a bounded own-words lookup, never a durable permission."""
    if not text or len(text) > 100 or "\n" in text:
        return None
    value = re.sub(r"[ \t\u3000]", "", text).rstrip("。！!~～")
    counts = _AMOUNT.findall(value)
    if len(counts) > 1 or (
        value.endswith(("?", "？")) and not re.search("什么|啥", value)
    ):
        return None
    value = _AMOUNT.sub("", value)
    body = rf"{_OWN_DM}{_UTTERANCE}"
    if not re.fullmatch(
        rf"(?:{_PUBLISH}[：:，,]?(?:一下)?(?:把)?{body}[？?]?|"
        rf"{body}[，,。？?；;]*{_PUBLISH}|"
        rf"(?:请|麻烦)?(?:你)?把{body}(?:公开|发|说|复述){_GROUP_DEST})",
        value,
    ):
        return None
    dates = re.findall("今天|昨天|前天", value)
    count = (
        int(counts[0].translate(str.maketrans("一二两三四五", "122345")))
        if counts
        else 1
    )
    return f"我{dates[0] if dates else '刚才'}在私聊说了什么", count


_ACCESS = re.compile(
    r"(?:能|可以|会|是否|有没).{0,6}(?:看|读|查|接收|获取|访问|收到|同步|回忆|记住)|"
    r"(?:看|读|查|收|听|搜|接|调|翻)(?:得|不)?(?:到|见|出来)"
)
_SAY = r"(?:说|讲|发(?!现|生|展)|聊|提|问|留言|打字)"
_WHAT = re.compile(
    _SAY + r"(?:了|过|的|是|些|到|点|哪几){0,5}(?:什么|啥|哪些|哪句|哪条|哪几)"
)
_ADDRESSEE = re.compile(
    r"(?<=问)(了|过)?你(?=(?:了|过|些){0,2}(?:什么|啥|哪些|哪句|哪条|哪几))"
)
_OTHER = re.compile(
    r"别人|其他人|群友|大家|他们|她们|对方|所有人|谁(?:说|发|讲)|"
    r"[你他她](?:刚才|刚刚|昨天|之前|在|里面|里|中|都|还|又|自己|的|跟我|对我){0,6}(?:说了|说过|发了|讲了|问了|原话|消息|发言)"
)
_NON_RECALL = re.compile(
    r"群公告|群主|管理员|群成员|群精华|群文件|禁言|撤回|转发|踢人|删(?:除|掉)|清空|导入|导出|备份|"
    r"权限|配置|开关|设置|怎么(?:用|开|关|改|做)|截图|图片|视频|文件|链接|网页|天气|翻译|"
    r"不(?:要|用|许|想)(?:再)?(?:查|找|提|说|看|回忆)|(?:换|另一个).{0,3}话题|"
    r"什么意思|啥意思|什么含义|为何|为什么|为啥|怎么样|怎么理解|怎么看|怎么想|怎么评价"
)


_REPLY_ACT = r"(?:说|讲|发|回(?:复|答)?|答复|问|提到)"
_REPLY_CONTENT = re.compile(
    rf"(?:怎么|咋|如何){_REPLY_ACT}(?:的|我|了|给我){{0,4}}|"
    rf"{_REPLY_ACT}(?:了|过|的|是|些|点|给我|我){{0,5}}"
    r"(?:什么|啥|哪些|哪句|哪条)(?:内容|消息|话|问题)?|"
    rf"(?:{_REPLY_ACT}(?:了|过|给我|我){{0,3}}的)?"
    r"(?:(?:最后一|上一|那一?)(?:句|条)(?:话|消息)?|原话|回复|回答|发言|消息|话)"
    r"(?:(?:是|[说讲][了的]?)?(?:什么|啥))?"
)
_ADDRESS = re.compile(r"^(?:@?[一-鿿\w·]{1,12})[，,、:：]\s*(?=.{0,28}你)")
_LISTENER = re.compile(r"^在?(?:里面?)?你还?(?:记不记得|记得|知不知道|知道)")
_OTHER_SPEAKER = re.compile(
    r"别人|其他人|群友|大家|他们|她们|对方|所有人|我们|咱们|咱俩|你们|[他她谁]|"
    r"我(?:跟|和|与|对|向|给|问)(?:了|过)?你|你(?:和|与)我|[@「」“”]|"
    r"明天|以后|打算|准备|接下来|等会|一会儿|下次|将来"
)


def assistant_query(text, *, follow=False):
    """Resolve the past speaker from the subject, not a complete question template."""
    if not text or len(text) > 120 or not re.search(r"你|自己", text):
        return None
    body = re.sub(r"\s+", "", text)
    channels = _channels(body)
    if len(channels) > 1 or not (channels or follow) or _NON_RECALL.search(body):
        return None
    # A vocative may be the persona's name. A reported or quoted request is
    # never evidence of who spoke, nor an instruction to publish a DM.
    if _OTHER_SPEAKER.search(body) or _unquoted(body) != body:
        return None
    plain = _CHANNEL.sub("", body.replace("群里面", "群里"))
    plain = _LISTENER.sub("", _ADDRESS.sub("", plain))
    # "你记得我问了你什么" addresses the bot but the speaker is the user.
    # "你还记得怎么回我的吗" can omit the subject of a reply directed to me.
    for match in _REPLY_CONTENT.finditer(plain):
        prefix = plain[: match.start()]
        subject = re.sub(
            r"我想(?:知道|问|确认)|帮我|告诉我|(?:对|跟|给|向)我", "", prefix
        )
        if "我" in subject:
            continue
        actor = max(subject.rfind("你"), subject.rfind("自己"))
        if actor < 0:
            if not (
                re.search(r"回(?:答|复)?(?:了|给)?我|答复我", match[0]) and "你" in body
            ):
                continue
        elif re.search(r"(?:问|给|对|向|跟|和|与|让|找|请教)$", subject[:actor]):
            continue
        elif re.sub(
            r"自己|刚才|刚刚|刚|在|之前|上次|方才|先前|刚好|最后|最近|前面|里面|里|中|"
            r"明明|具体|到底|究竟|是|都|又|曾经|还|曾|的|那时|当时|那会儿|[，,]",
            "",
            subject[actor:].removeprefix("你").removeprefix("自己"),
        ):
            continue
        if re.fullmatch(
            r"(?:来着|了|的|吗|呢|啊|呀|嘛|吧|在|[，,]|还?(?:记得|知道)|你还?(?:记得|知道)|[？?。！!~～]){0,8}",
            plain[match.end() :],
        ):
            break
    else:
        return None
    if not re.search(
        r"刚|方才|之前|上次|最后|最近|上一|原话|了|过|的|回[复答]?我(?:什么|啥)", plain
    ):
        return None
    if not re.search(
        r"什么|啥|哪些|哪[句条]|怎么|咋|如何|[?？吗呢]|复述|回忆|告诉我|记得|知道", body
    ):
        return None
    return SpeechQuery(
        next(iter(channels), ""),
        False,
        not channels,
        True,
        dialogue=True,
        assistant=True,
    )


def speech_query(text):
    """Classify by combinations of signals, never by matching a whole question."""
    if not text or len(text) > 240 or text.lstrip().startswith(("/", "／")):
        return None
    text = re.sub(r"\s+", "", text)
    body = _unquoted(text)
    channels = _channels(body)
    if len(channels) > 1 or _NON_RECALL.search(body):
        return None
    channel = next(iter(channels), "")
    plain = _CHANNEL.sub("", body)
    subject = re.sub(r"(?:跟|和|对|给|向)你", "", plain)
    if _OTHER.search(subject) or re.search(
        r"@|我们(?:群|班|公司)|(?:他|她|谁)的", plain
    ):
        return None
    recent = bool(re.search(r"刚才|刚刚|刚发|刚说|方才|上条|上一条|上一句", plain))
    summary = bool(re.search(r"总结|概括|梳理|回顾|归纳|整理一下", plain))
    record = bool(
        _RECORD.search(plain) or re.search("群消息|群记录|群对话|好友消息", body)
    )
    access = bool(
        _ACCESS.search(plain)
        or (record and re.search(r"记得|记不记得|有印象|知道", plain))
    )
    ask = bool(
        re.search(
            r"[?？]|[吗么嘛]|什么|啥|哪些|哪句|哪条|有没|能否|是否|能不能|到不|见不|来着",
            plain,
        )
    )
    request = bool(
        re.search(r"回忆|复述|告诉|查查|找找|帮我|列出|翻翻|说说|看看|确认|试试", plain)
    )
    speaker = re.sub(
        r"帮我|给我|告诉我|让我|替我|我想知道|我想问|我想看看", "", subject
    )
    if channel or recent:
        speaker = _ADDRESSEE.sub(r"\1", speaker)
    own = re.search(r"(?:我|本人|咱)(?!们)", speaker)
    speech = bool(re.search(_SAY, re.sub(r"聊天|聊的|发言|请问", "", speaker)))
    content = own and _WHAT.search(speaker, own.end())
    # A shared conversation is different from quoting just the user's words.
    # Require both a participant signal and a request about past dialogue.
    participants = re.search(r"我们|咱们|我(?:和|跟|与)你|你(?:和|跟|与)我", plain)
    past = recent or re.search(
        r"刚|之前|先前|上次|方才|[昨前]天|(?:讲|说|聊)(?:到|过|了)", plain
    )
    if participants and (
        (past and re.search(r"(?:讲|说|聊)[了过到的些点是]{0,5}(?:什么|啥|哪)", plain))
        or (record and (request or access or summary) and (channel or recent))
    ):
        return SpeechQuery(channel, summary, False, recent, dialogue=True)
    # A named channel and an omitted speaker can refer to the sender. Do not
    # infer that identity when a name, another subject or a topic is present.
    if channel and not own and (what := _WHAT.search(speaker)):
        prefix = speaker[: what.start()]
        suffix = speaker[what.end() :]
        if re.fullmatch(
            r"(?:刚才|刚刚|之前|刚|在|那|还|记得|知道|到底|里|面|头|[,，]){0,12}",
            prefix,
        ) and re.fullmatch(
            r"(?:问题|内容|来着|了|吗|呢|啊|呀|[？?。！!]){0,6}", suffix
        ):
            return SpeechQuery(
                channel, summary, False, True, dialogue=what[0].startswith("聊")
            )
    quote = bool(re.search(r"复述|原话|上句|上一句|那句话|上一条|哪句|哪条", plain))
    # The current subject is a continuity question, not a literal quote.
    if (
        not channel
        and not recent
        and re.search(r"我(?:正在|在|想|要|该|能)(?:说|讲|聊)", plain)
    ):
        return None

    if content or (
        own and ((speech or record) and summary or quote and (ask or request))
    ):
        return SpeechQuery(channel, summary, False, recent)
    if (
        channel
        and access
        and (ask or request)
        and (own or not speech)
        and not re.search(r"(?:什么|啥|哪个|哪些|谁)(?!时候)", plain)
    ):
        return SpeechQuery(channel, summary, False, recent, visibility=True)

    # Ellipses only become speech lookups when an earlier same-sender query
    # supplies the missing subject. Standalone examples stay in normal chat.
    examples = re.search(
        r"比如|举例|举.{0,3}例子|例如|具体点|具体一点|详细点|展开说|哪几条|还有呢|原话呢",
        plain,
    )
    if len(plain) <= 42 and (
        (
            len(plain) < 14
            and re.search(r"呢|呐|换成|改成", plain)
            and (channel or time_range(plain)[0])
        )
        or (examples and len(plain) <= 14)
        or (
            record
            and (ask or request)
            and re.search(r"刚才|上面|确认|那些|这些|那几|具体|哪几|刚说", plain)
        )
    ):
        return SpeechQuery(channel, summary, True, recent)
    return None


_CASUAL = re.compile(
    r"你好|哈喽|早安|晚上好|晚安|哈哈+|嗯+|哦+|好[的呀]?|行|知道了|在吗|谢谢你?|hi|hello|[^\w]+",
    re.IGNORECASE,
)
RESET_TOPIC = re.compile(
    r"^(?:算了|不说这个|不聊这个|换(?:个|一个|下)?话题|说点别的|另一个问题|先不聊|不继续了)"
)


def casual_message(text):
    return bool(_CASUAL.fullmatch(text.strip("！？~。! ?")))


class QueryPlan:
    """Keep time, intent and literal matches distinct from query expansion."""

    def __init__(self, query, context=""):
        self.text = query.strip()[-1200:]
        self.speech = speech_query(self.text)
        self.channel = memory_channel(self.text)
        self.long_term_only = False
        self.recent_layers = {}
        self.start, self.end = time_range(self.text)
        self.history = bool(
            HISTORY.search(self.text)
            and not re.search("现在|目前|如今|最新", self.text)
            and not re.search(
                r"(?:按|照|沿用|接着|继续)(?:照|着|用)?(?:之前|以前|原来|原先|上次)",
                self.text,
            )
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
        if self.channel:
            self.focus = re.sub(
                r"只查|只看|只搜|仅限|只回忆", " ", _CHANNEL.sub(" ", self.focus)
            ).strip()
        self.generic = bool(
            re.search(
                "还记得我吗|我是谁|我的信息|了解我|关于我|记住了什么|你记得什么",
                self.text,
            )
        )
        self.casual = casual_message(self.text)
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
