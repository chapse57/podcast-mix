"""RAG 서비스: 한국어 질문 → 영어 검색어(LLM) → 에피소드 검색(e5 + 거르기 v2) → 고르기·한국어 소개(LLM) → 기록.

- pipeline.ask(): 약속 a (PARALLEL.md 2회차)
- llm: LLM 부르는 부분. 진짜 = AnthropicLLM, 시험 = 가짜(같은 json() 하나만 있으면 된다)
- app: FastAPI (POST /ask, GET /health)
"""
