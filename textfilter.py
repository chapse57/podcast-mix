"""검색 거르기(--filter): 내용을 확인할 수 없는 에피소드, 영어가 아닌 에피소드를 검색 대상에서 뺀다.

RUBRIC.md 공통 기준과 맞춘다: 쇼노트가 링크·홍보뿐이거나 비어 있으면 0, 영어·한국어가 아니면 0.

1) 내용 길이: 쇼노트를 문장으로 나누고, 다음 문장은 통째로 뺀다. 남은 글자 수가 MIN_CONTENT_CHARS 보다
   짧으면 'short'.
   - 링크·이메일·@계정이 든 문장
   - 홍보 말이 든 문장: join our…, watch the full…, follow us…, subscribe, my Instagram / YouTube:, patreon,
     all my links / links:, pre-order, promo code, sponsor, ad choices …
   - 같은 채널 쇼노트에 거의 똑같이 되풀이되는 문장(채널 에피소드의 BOILERPLATE_SHARE 이상에 나옴)
2) 영어 판별: public.episodes.raw(iTunes 정보)에는 언어 칸이 없다(country 는 전부 USA, 스토어 나라일 뿐).
   그래서 제목+남은 쇼노트의 흔한 단어를 센다. 글자 중 라틴 문자가 아닌 것이 많거나(한글·키릴 등),
   스페인어·프랑스어·독일어 흔한 단어(de, la, que, les, und …)가 2개 이상이면서 영어 흔한 단어(the, and …)보다
   많으면 'not_en'. 영어 비율만 보면 'Jim Acosta examines Trump's claims' 같은 짧은 영어 기사체가 걸려서 이렇게 했다.
   한국어 쇼노트도 RUBRIC 상 허용이지만 지금 데이터에 없어서 따로 살리지 않는다(라틴 문자 아님 → not_en).
"""

import re
from collections import Counter, defaultdict

# 규칙을 바꾸면 올린다. eval_runs.filter_version 에 남아, 옛 규칙 검색은 채점 대상에서 빠진다
# 1: 홍보 문구 뒤만 잘라 냄(b83b872)  2: 홍보·링크 문장 통째로, 채널 되풀이 문구 빼기(4b768c5)
VERSION = 2

MIN_CONTENT_CHARS = 80      # 이보다 짧으면 '무슨 내용인지 확인 불가'
MIN_FOREIGN_WORDS = 2
MAX_NON_LATIN_RATIO = 0.3
BOILERPLATE_SHARE = 0.3     # 채널 에피소드의 30% 이상에 나오는 문장은 되풀이 문구
BOILERPLATE_MIN_COUNT = 3

URL_RE = re.compile(r"(https?://|www\.|\S+@\S+\.\S+|\b[\w-]+\.(?:com|net|org|io|co|fm|ly|me|tv|gg|store)\b|@\w+)",
                    re.I)
# join·watch·follow·links·SNS 이름은 홍보로 쓰인 꼴일 때만 잡는다. 낱말만 보면
# 'Join me this week as I give you relationship hacks', 'from doctor to YouTube sensation' 같은 본문이 빠진다
SOCIAL = r"(?:instagram|youtube|tiktok|tik tok|discord|patreon|facebook|twitter|threads|linkedin|substack)"
PROMO_RE = re.compile(
    r"\bjoin (?:our|the|my|us on|us at|now)\b|\bwatch (?:the full|the video|the episode|it on|on|us on|me on)\b|"
    r"\bfollow (?:us|me|along|the show|on)\b|\bfollow \w+ on\b|\bsubscrib\w*|"
    r"\b(?:on|at|my|our|via|follow)\s+(?:the\s+)?" + SOCIAL + r"\b|\b" + SOCIAL + r"\s*[:/@-]|\bpatreon\b|"
    r"\ball (?:my|our|the) links\b|\blinks?\s*[:\-]|\blinks? (?:below|here|in (?:bio|the description|the show notes))\b|"
    r"\blink in bio\b|\bpre.?order\b|\b(?:promo|discount|use|with) code\b|\bsponsor\w*|\bdiscount\b|"
    r"\bfree trial\b|\bsign up\b|\bmerch\b|\bad ?choices\b|\bprivacy (?:policy|info\w*|& opt-out)\b|\badvertis\w*|"
    r"\b(?:acast|omny\w*|megaphone|simplecast|libsyn|spreaker|redcircle)\b|"
    r"\bsupport (?:the|this) (?:show|podcast)\b|\bleave (?:us )?a (?:\w+ )?(?:review|rating)\b|\brate and review\b|"
    r"\breview (?:in|on) (?:itunes|apple|spotify)\b|\b(?:give|giving) us a (?:\w+ )?(?:review|rating)\b|"
    r"\bclick here\b|\blearn more (?:at|about)\b|\bavailable (?:now|wherever)\b|\bget tickets\b|\btour dates\b|"
    r"\binstant access\b|% off\b", re.I)
SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=[.!?][”\"’)])\s+|\n+|\s[|•·–—]\s")
GLUED_URL_RE = re.compile(r"(?<=[.!?”\"’)])(?=(?:https?://|www\.))", re.I)  # 'philanthropist.www.ufc.com'
WORD_RE = re.compile(r"[^\W\d_]+", re.U)

EN_STOPWORDS = set("""
the a an and or but of to in on at for with from by about as into than then so if is are was were be been being
am do does did have has had will would can could should may might must not no it its this that these those
there here what which who whom whose when where why how all any some more most other such only own same very
just also too i me my we our you your he him his she her they them their us one up out over after before
""".split())

# 영어와 겹치는 단어(a, no, me, die, son …)는 뺐다
FOREIGN_STOPWORDS = set("""
de la que el en y los las del por con una es para se lo al su sus como pero más muy está este esta ya sin sobre
también hay fue ser le les des et est une pour dans avec sur pas qui au du ce cette nous vous je il elle sont
der das und ist nicht mit ein eine dem ich sie wir auf für von zu
""".split())


def sentences(description_text):
    text = GLUED_URL_RE.sub(" ", description_text or "")  # 문장 끝에 붙은 링크는 떼어 두 문장으로
    return [s.strip() for s in SENT_SPLIT_RE.split(text) if s and s.strip()]


def sentence_key(sentence):
    """되풀이 문구 비교용: 소문자, 숫자·기호·공백 무시."""
    return " ".join(WORD_RE.findall(sentence.lower()))


def is_promo(sentence):
    return bool(URL_RE.search(sentence) or PROMO_RE.search(sentence))


def clean_content(description_text, boilerplate=frozenset()):
    """홍보 문장·링크 문장·채널 되풀이 문장을 통째로 뺀 쇼노트."""
    kept = [s for s in sentences(description_text)
            if not is_promo(s) and sentence_key(s) not in boilerplate and len(WORD_RE.findall(s)) >= 2]
    return re.sub(r"\s+", " ", " ".join(kept)).strip()


def english_score(text):
    """(라틴 문자 아닌 글자 비율, 영어 흔한 단어 수, 다른 언어 흔한 단어 수)"""
    letters = [c for c in text if c.isalpha()]
    non_latin = sum(1 for c in letters if not ("a" <= c.lower() <= "z" or "À" <= c <= "ɏ"))
    words = [w.lower() for w in WORD_RE.findall(text)]
    return (non_latin / len(letters) if letters else 0.0,
            sum(w in EN_STOPWORDS for w in words), sum(w in FOREIGN_STOPWORDS for w in words))


def filter_reason(title, description_text, boilerplate=frozenset()):
    """검색에서 뺄 이유: None(통과), 'short', 'not_en'."""
    content = clean_content(description_text, boilerplate)
    non_latin, en, foreign = english_score(f"{title or ''} {content}")
    if non_latin > MAX_NON_LATIN_RATIO:
        return "not_en"
    if foreign >= MIN_FOREIGN_WORDS and foreign > en:
        return "not_en"
    if len(content) < MIN_CONTENT_CHARS:
        return "short"
    return None


def channel_boilerplate(descriptions):
    """한 채널의 쇼노트들에서 되풀이되는 문장(sentence_key 집합)."""
    counts = Counter()
    for d in descriptions:
        counts.update({sentence_key(s) for s in sentences(d)})
    need = max(BOILERPLATE_MIN_COUNT, BOILERPLATE_SHARE * len(descriptions))
    return frozenset(k for k, n in counts.items() if k and n >= need)


REASONS = ("short", "not_en")


def excluded_episodes(conn, skip=()):
    """{episode_id: 이유} — 지금 public.episodes 에서 거르기에 걸리는 것.
    skip: 끌 규칙 이름(예: ('short',)) — 그 이유로 걸린 것은 빼지 않는다."""
    bad = set(skip) - set(REASONS)
    if bad:
        raise ValueError(f"모르는 거르기 규칙: {sorted(bad)} (가능: {', '.join(REASONS)})")
    by_show = defaultdict(list)
    for eid, show, title, desc in conn.execute(
            "select episode_id, show_trackid, title, description_text from public.episodes"):
        by_show[show].append((eid, title, desc))
    out = {}
    for rows in by_show.values():
        boiler = channel_boilerplate([d for _, _, d in rows])
        for eid, title, desc in rows:
            reason = filter_reason(title, desc, boiler)
            if reason and reason not in skip:
                out[eid] = reason
    return out
