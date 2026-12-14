# RAG 서비스(service/, FastAPI) 컨테이너. compose.yaml 의 service 가 이것으로 만든다.
# - 파이썬은 PC .venv 와 같은 3.10
# - requirements.txt 는 Windows 에서 pip freeze 한 것이라 pywin32(Windows 전용)를 빼고 설치한다
# - torch 는 CPU 판을 먼저 깐다(PyPI 기본판은 CUDA 묶음이라 수 GB)
# - e5 모델은 이미지에 넣지 않는다. compose 가 PC 의 .hf-cache 를 /app/.hf-cache 에 읽기 전용으로 잇는다
# - 비밀번호·API 키는 이미지에 넣지 않는다(.dockerignore). 실행할 때 compose 가 env_file·secret 으로 넘긴다
FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN grep -viE '^(pywin32)==' requirements.txt > /tmp/req.txt \
 && TORCH=$(grep -iE '^torch==' /tmp/req.txt | head -n1) \
 && if [ -n "$TORCH" ]; then pip install --index-url https://download.pytorch.org/whl/cpu "$TORCH"; fi \
 && pip install -r /tmp/req.txt \
 && rm /tmp/req.txt

COPY . .

RUN useradd --create-home --uid 1000 app && chown -R app /app
USER app

# 모델은 연결된 .hf-cache 에서만 읽는다(내려받지 않는다)
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    SERVICE_APP=service.app:app \
    SERVICE_PORT=8000

EXPOSE 8000

# DB 비밀번호 파일(두 계정: podcast, podcast_reader)은 compose secret 으로 /run/secrets/db_passwords 에 온다.
# libpq 는 남도 읽을 수 있는 파일을 무시하므로, 자기만 읽는 사본(0600)을 만들어 가리킨다
CMD ["sh", "-c", "if [ -f /run/secrets/db_passwords ]; then install -m 600 /run/secrets/db_passwords /tmp/db_passwords && export PGPASSFILE=/tmp/db_passwords; fi; exec uvicorn \"$SERVICE_APP\" --host 0.0.0.0 --port \"$SERVICE_PORT\""]
