FROM python:3.11-slim

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY app.py /app/app.py
COPY auth.py /app/auth.py

RUN mkdir -p /app/data
VOLUME ["/app/data"]
EXPOSE 8793

# v2.1：后端只提供 API，静态页面由 frontend/ 独立服务负责。
CMD ["python", "/app/app.py", "--host", "0.0.0.0", "--port", "8793"]
