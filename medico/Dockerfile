FROM python:3.13-slim
RUN pip install --no-cache-dir "psycopg[binary]==3.3.9" "cryptography==46.0.3"
WORKDIR /app
COPY *.py ./
USER nobody
ENV PYTHONDONTWRITEBYTECODE=1
# programa TRAVADO: quem dispara o job não troca o que ele roda (buraco real achado pelo red team)
ENTRYPOINT ["python", "-u", "medico.py"]
CMD []
