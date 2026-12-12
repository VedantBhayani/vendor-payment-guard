# Public demo image. Governed mode only; every visitor gets a private sandbox database.
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV GUARD_MODE=governed
# Hosts like Render and Hugging Face set PORT; default to 8000 locally.
CMD uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}
