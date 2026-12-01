FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
    FLASK_DEBUG=false START_WORKERS=true SOCKETIO_ASYNC_MODE=threading DATA_DIR=/data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 5003
# One process only: collectors and schedulers run as threads inside it, so more
# workers would collect everything twice. Threads serve concurrent requests.
CMD ["gunicorn", "-k", "gthread", "-w", "1", "--threads", "8", "--timeout", "300", "-b", "0.0.0.0:5003", "app:app"]
