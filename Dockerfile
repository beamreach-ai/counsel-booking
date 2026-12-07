FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    COUNSEL_BOOKING_HOME=/data \
    COUNSEL_BOOKING_PUBLIC=0.0.0.0:8740 \
    COUNSEL_BOOKING_ADMIN=0.0.0.0:8741
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 10001 -m booking && mkdir /data && chown booking /data
COPY counsel_booking ./counsel_booking
USER booking
VOLUME /data
EXPOSE 8740 8741
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8740/healthz', timeout=4)"
CMD ["python", "-m", "counsel_booking"]
