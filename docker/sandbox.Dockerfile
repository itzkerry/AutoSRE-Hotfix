FROM python:3.11-slim

WORKDIR /app

RUN pip install --no-cache-dir pytest==8.1.1

CMD ["pytest", "--tb=short", "-v"]
