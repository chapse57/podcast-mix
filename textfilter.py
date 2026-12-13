"""검색 거르기(--filter): 내용을 확인할 수 없는 에피소드, 영어가 아닌 에피소드를 검색 대상에서 뺀다.

RUBRIC.md 공통 기준과 맞춘다: 쇼노트가 링크·홍보뿐이거나 비어 있으면 0, 영어·한국어가 아니면 0.

1) 내용 길이: 쇼노트에서 URL·이메일·@계정을 지우고, 홍보 문구가 든 조각을 뺀 나머지 글자 수가
   MIN_CONTENT_CHARS 보다 짧으면 'short'.
2) 영어 판별: public.episodes.raw(iTunes 정보)에는 언어 칸이 없다(country 는 전부 USA, 스토어 나라일 뿐).
   그래서 제목+남은 쇼노트의 흔한 단어를 센다. 글자 중 라틴 문자가 아닌 것이 많거나(한글·키릴 등),
   스페인어·프랑스어·독일어 흔한 단어(de, la, que, les, und …)가 2개 이상이면서 영어 흔한 단어(the, and …)보다
   많으면 'not_en'. 영어 비율만 보면 'Jim Acosta examines Trump's claims' 같은 짧은 영어 기사체가 걸려서 이렇게 했다.
   한국어 쇼노트도 RUBRIC 상 허용이지만 지금 데이터에 없어서 따로 살리지 않는다(라틴 문자 아님 → not_en).
"""

import re

MIN_CONTENT_CHARS = 80      # 이보다 짧으면 '무슨 내용인지 확인 불가'
MIN_FOREIGN_WORDS = 2
MAX_NON_LATIN_RATIO = 0.3

SOCIAL = r"(?:instagram|twitter|tiktok|facebook|youtube|discord|threads)"
URL_RE = re.compile(r"(https?://\S+|www\.\S+|\S+@\S+\.\S+|\b[\w-]+\.(?:com|net|org|io|co|fm|ly|me|tv|gg)(?:/\S*)?\b|@\w+)",
                    re.I)
PROMO_RE = re.compile(
    r"(sponsor|promo code|use code|with code|discount|% off|\boff your\b|free trial|sign up|subscribe|patreon|"
    r"follow (?:us|me|the show)|\b(?:on|at|via)\s+" + SOCIAL + r"\b|" + SOCIAL + r"\s*:|linktree|"
    r"ad choices|privacy (?:policy|info)|advertis|acast|omny|megaphone|simplecast|libsyn|spreaker|"
    r"support (?:the|this) (?:show|podcast)|leave (?:us )?a (?:review|rating)|rate and review|merch|"
    r"click here|learn more at|available (?:now|wherever)|get tickets|tour dates|pre.?order|instant access)", re.I)
SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s*|(?<=[.!?][”\"’)])\s*|\n+|\s[|•·–—]\s")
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


def clean_content(description_text):
    """링크·계정·이메일을 지우고, 조각마다 홍보 문구가 나오는 곳부터 뒤를 잘라 낸 쇼노트.
    (description_text 는 줄바꿈 없이 본문과 홍보가 이어 붙은 경우가 많아, 조각을 통째로 버리면 본문도 같이 사라진다)"""
    text = URL_RE.sub(" ", description_text or "")
    kept = []
    for p in SENT_SPLIT_RE.split(text):
        m = PROMO_RE.search(p)
        p = (p[:m.start()] if m else p).strip()
        if len(WORD_RE.findall(p)) >= 2:  # 'Visit', 'Code:' 같은 토막은 버린다
            kept.append(p)
    return re.sub(r"\s+", " ", " ".join(kept)).strip()


def english_score(text):
    """(라틴 문자 아닌 글자 비율, 영어 흔한 단어 수, 다른 언어 흔한 단어 수)"""
    letters = [c for c in text if c.isalpha()]
    non_latin = sum(1 for c in letters if not ("a" <= c.lower() <= "z" or "À" <= c <= "ɏ"))
    words = [w.lower() for w in WORD_RE.findall(text)]
    return (non_latin / len(letters) if letters else 0.0,
            sum(w in EN_STOPWORDS for w in words), sum(w in FOREIGN_STOPWORDS for w in words))


def filter_reason(title, description_text):
    """검색에서 뺄 이유: None(통과), 'short', 'not_en'."""
    content = clean_content(description_text)
    non_latin, en, foreign = english_score(f"{title or ''} {content}")
    if non_latin > MAX_NON_LATIN_RATIO:
        return "not_en"
    if foreign >= MIN_FOREIGN_WORDS and foreign > en:
        return "not_en"
    if len(content) < MIN_CONTENT_CHARS:
        return "short"
    return None


def excluded_episodes(conn):
    """{episode_id: 이유} — 지금 public.episodes 에서 거르기에 걸리는 것."""
    out = {}
    for eid, title, desc in conn.execute("select episode_id, title, description_text from public.episodes"):
        reason = filter_reason(title, desc)
        if reason:
            out[eid] = reason
    return out
