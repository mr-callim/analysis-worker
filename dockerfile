FROM python:3.11-slim

WORKDIR /app
RUN pip install --no-cache-dir fastapi uvicorn[standard] polars==1.5.0 requests psutil psycopg[binary]

COPY app.py /app/app.py

ENV PORT=8000
EXPOSE 8000
CMD ["uvicorn", "app:api", "--host", "0.0.0.0", "--port", "8000"]