FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
RUN pip install --no-cache-dir "psycopg[binary]==3.3.9" "cryptography==46.0.3"
WORKDIR /app
COPY *.py ./
USER nobody
ENV PYTHONDONTWRITEBYTECODE=1
# programa TRAVADO: quem dispara o job não troca o que ele roda (buraco real achado pelo red team)
ENTRYPOINT ["python", "-u", "medico.py"]
CMD []
