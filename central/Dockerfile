FROM python:3.13-slim
RUN pip install --no-cache-dir "psycopg[binary]==3.3.9"
WORKDIR /app
COPY app.py .
USER nobody
ENV PORT=8080 PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-u", "app.py"]
