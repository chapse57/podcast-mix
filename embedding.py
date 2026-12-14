"""임베딩 모델 목록과, 에피소드를 임베딩할 글 만들기. DB는 모른다(mixdb.py 가 쓴다).

질문/문서 쓰는 법은 각 모델 카드 그대로:
- Qwen3-Embedding-0.6B: 질문에만 지시문(prompt_name="query", 영어 지시문), 문서는 그대로
- multilingual-e5-small: 질문은 "query: ", 문서는 "passage: " 접두어
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HF_CACHE = ROOT / ".hf-cache"  # 모델 파일은 이 폴더에 받는다 (git 제외)

# 설명은 앞 1000자까지. 쇼노트 앞부분이 요약이고 뒤는 광고·링크·후원 문구가 많다.
# 영어 1000자 ≈ 250토큰이라 e5 상한(512토큰) 안에 제목까지 들어가고, CPU 시간도 길이에 비례해 줄어든다.
DOC_MAX_CHARS = 1000
MAX_SEQ_TOKENS = 512

# 쇼 정보를 붙인 글(e5_show): 에피소드 제목 + 쇼노트 앞 1000자 + 'Show: 채널. Genre: 장르.' + 소개글 앞 400자.
# - 쇼노트 1000자는 기존 e5 와 같게 둔다: 바꾸는 것을 쇼 정보 하나로 좁혀야 전후 비교가 된다
# - 소개글은 400자(≈100토큰, 받은 소개글의 중간값 454자라 대부분 첫 문단이 다 들어감). 소개글은 같은 채널
#   에피소드 모두에 똑같이 붙으므로 길게 넣으면 채널 에피소드끼리 벡터가 비슷해져 상위 5를 한 채널이 채우고
#   에피소드별 내용이 묻힌다. 그래서 '어떤 쇼인지' 알 만큼만
# - 쇼 정보는 맨 뒤: 합쳐 ≈ 20 + 250 + 15 + 100 = 385토큰으로 e5 상한 512 안이지만, 넘더라도 잘리는 건 쇼 정보 쪽
# - 소개글은 textfilter.clean_content 로 링크·홍보 문장을 뺀다(남는 게 없으면 원문)
SHOW_DESC_MAX_CHARS = 400


@dataclass(frozen=True)
class ModelSpec:
    key: str
    hf_name: str          # 받는 모델 이름
    table: str
    dim: int
    query_prefix: str = ""
    doc_prefix: str = ""
    query_prompt_name: str | None = None
    with_show: bool = False   # 임베딩 글에 채널 이름·장르·소개글을 붙이는가
    model_id: str = ""        # DB(model 칸)에 남는 이름. 비우면 hf_name. 같은 모델을 다른 글로 쓸 때 구분

    @property
    def name(self):
        """DB 의 벡터 표·eval_runs 에 남는 모델 이름."""
        return self.model_id or self.hf_name


MODELS = {
    "qwen3-0.6b": ModelSpec("qwen3-0.6b", "Qwen/Qwen3-Embedding-0.6B", "emb_qwen3_06b", 1024,
                            query_prompt_name="query"),
    "e5-small": ModelSpec("e5-small", "intfloat/multilingual-e5-small", "emb_e5_small", 384,
                          query_prefix="query: ", doc_prefix="passage: "),
    # 같은 e5 모델, 글에 쇼 정보(채널 이름·장르·소개글)를 붙임. 기존 e5 벡터는 그대로 둔다
    "e5_show": ModelSpec("e5_show", "intfloat/multilingual-e5-small", "emb_e5_show", 384,
                         query_prefix="query: ", doc_prefix="passage: ", with_show=True,
                         model_id="intfloat/multilingual-e5-small+show"),
}


ALIASES = {"e5": "e5-small", "qwen": "qwen3-0.6b", "e5-show": "e5_show"}


def get_spec(name):
    """'e5' / 'qwen' 같은 짧은 이름도 받는다."""
    key = ALIASES.get(name, name)
    if key not in MODELS:
        raise SystemExit(f"모르는 모델: {name} (가능: {', '.join(list(ALIASES) + list(MODELS))})")
    return MODELS[key]


def _clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def doc_text(title, description_text, max_chars=DOC_MAX_CHARS):
    """제목 + 설명 앞부분. 설명은 max_chars 안에서 단어 경계로 자른다."""
    title, desc = _clean(title), _clean(description_text)
    if len(desc) > max_chars:
        cut = desc.rfind(" ", 0, max_chars + 1)
        desc = desc[: cut if cut > max_chars // 2 else max_chars]
    return f"{title}\n{desc}" if desc else title


def _cut(text, max_chars):
    if len(text) > max_chars:
        cut = text.rfind(" ", 0, max_chars + 1)
        text = text[: cut if cut > max_chars // 2 else max_chars]
    return text


def show_text(show_title, genre, show_description, max_chars=SHOW_DESC_MAX_CHARS):
    """'Show: 채널. Genre: 장르. 소개글 앞부분' — 빈 것은 뺀다."""
    import textfilter  # 순환 import 를 피해 여기서
    parts = []
    if _clean(show_title):
        parts.append(f"Show: {_clean(show_title)}.")
    if _clean(genre):
        parts.append(f"Genre: {_clean(genre)}.")
    desc = _clean(show_description)
    if desc:
        parts.append(_cut(_clean(textfilter.clean_content(desc)) or desc, max_chars))
    return " ".join(parts)


def doc_text_show(title, description_text, show_title, genre, show_description):
    """에피소드 글(doc_text) + 줄바꿈 + 쇼 정보(show_text)."""
    base, show = doc_text(title, description_text), show_text(show_title, genre, show_description)
    return f"{base}\n{show}" if show else base


def text_md5(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def load_model(spec):
    import torch  # 무거워서 쓸 때만 불러온다
    from sentence_transformers import SentenceTransformer
    # Qwen 은 기본이 bfloat16 이라 CPU 에서 느리고 정밀도도 떨어진다. CPU 에선 float32 로 올린다
    model = SentenceTransformer(spec.hf_name, cache_folder=str(HF_CACHE), device="cpu",
                                model_kwargs={"dtype": torch.float32})
    model.max_seq_length = MAX_SEQ_TOKENS
    return model


def encode_docs(model, spec, texts, batch_size=16):
    return model.encode([spec.doc_prefix + t for t in texts], batch_size=batch_size,
                        normalize_embeddings=True, convert_to_numpy=True)


def encode_queries(model, spec, questions):
    kwargs = {"prompt_name": spec.query_prompt_name} if spec.query_prompt_name else {}
    return model.encode([spec.query_prefix + q for q in questions], normalize_embeddings=True,
                        convert_to_numpy=True, **kwargs)
