FROM python:3.11-slim

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
    -i https://mirrors.aliyun.com/pypi/simple/

COPY app /app/app
COPY run.sh /app/run.sh
RUN chmod +x /app/run.sh

VOLUME ["/app/data", "/app/state", "/app/dump"]
EXPOSE 8793

CMD ["/app/run.sh"]
