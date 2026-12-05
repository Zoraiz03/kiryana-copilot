FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY data data
COPY static static
COPY assets assets
ENV KIRYANA_DB=/data/shop.sqlite3 KIRYANA_PUBLIC=1 PYTHONUNBUFFERED=1
CMD ["sh","-c","mkdir -p /data && exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
