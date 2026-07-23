FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    RENDER=true \
    PORT=8443 \
    BOT_PARALLEL_WORKERS=6 \
    BOT_CONCURRENT_UPDATES=6 \
    SHOPEE_BROWSER_POOL_SIZE=2 \
    SHOPEE_BROWSER_PAGE_CONCURRENCY=1 \
    SHOPEE_CHECK_CONCURRENCY=2 \
    SHOPEE_WORKER_CONCURRENCY=2

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    gnupg \
    fonts-liberation \
    build-essential \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY package*.json ./
RUN npm install --production

COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt

RUN mkdir -p /ms-playwright \
    && python -m playwright install --with-deps chromium \
    && chmod -R 777 /ms-playwright

COPY . .

RUN chmod +x start.sh

CMD ["./start.sh"]
