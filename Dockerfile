FROM python:3.11.9-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && addgroup --system tripforge \
    && adduser --system --ingroup tripforge --home /app tripforge \
    && chown tripforge:tripforge /app

COPY --chown=tripforge:tripforge . .

RUN sed -i 's/\r$//' /app/entrypoint.sh && chmod +x /app/entrypoint.sh

USER tripforge
EXPOSE 8000
CMD ["/app/entrypoint.sh"]
