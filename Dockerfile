# ------------------------------------------------------------------
# Ingress Maxfield — web service image
#   docker build -t ingress-maxfield .
#   docker run -d -p 8000:8000 -v maxfield-data:/app/data ingress-maxfield
# ------------------------------------------------------------------
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# gifsicle makes generated plan GIFs smaller; harmless if unused
RUN apt-get update \
    && apt-get install -y --no-install-recommends gifsicle \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY server ./server
COPY serve.py ./

RUN mkdir -p /app/data/jobs

ENV HOST=0.0.0.0 \
    PORT=8000 \
    MAXFIELD_DATA=/app/data

EXPOSE 8000
VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"

CMD ["python", "serve.py"]
