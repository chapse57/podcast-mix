# RAG 서비스(service/, FastAPI) 컨테이너. compose.yaml 의 service 가 이것으로 만든다.
# - 파이썬은 PC .venv 와 같은 3.10
# - requirements.txt 는 Windows 에서 pip freeze 한 것이라 pywin32(Windows 전용)를 빼고 설치한다
# - pip 을 먼저 올린다. 3.10-slim 의 오래된 pip 은 torch 저장소의 typing_extensions 를 이름이 다르다고 버리고
#   소스로 만들려다 flit_core 가 그 저장소에 없어서 멈췄다(12/15)
# - torch 는 CPU 저장소에서 --no-deps 로 torch 하나만 깐다(PyPI 기본판은 CUDA 묶음이라 수 GB).
#   torch 가 쓰는 것(filelock·sympy·typing_extensions 등)과 나머지는 requirements.txt 로 PyPI 에서
# - 다 깐 뒤 CUDA torch·nvidia·triton 이 딸려 오지 않았는지 확인한다(있으면 빌드 실패)
# - e5 모델은 이미지에 넣지 않는다. compose 가 PC 의 .hf-cache 를 /app/.hf-cache 에 읽기 전용으로 잇는다
# - 비밀번호·API 키는 이미지에 넣지 않는다(.dockerignore). 실행할 때 compose 가 env_file·secret 으로 넘긴다
FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --upgrade pip \
 && TORCH=$(grep -iE '^torch==' requirements.txt | head -n1) \
 && test -n "$TORCH" \
 && grep -viE '^(pywin32|torch)==' requirements.txt > /tmp/req.txt \
 && pip install --no-deps --index-url https://download.pytorch.org/whl/cpu "$TORCH" \
 && pip install -r /tmp/req.txt \
 && rm /tmp/req.txt \
 && if pip list 2>/dev/null | grep -iE '^(nvidia-|triton)'; then echo "CUDA 패키지가 딸려 옴" >&2; exit 1; fi \
 && python -c "import torch, sys; v = torch.__version__; print('torch', v, 'cuda', torch.version.cuda); sys.exit(0 if torch.version.cuda is None and '+cpu' in v else 1)" \
 && pip check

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
