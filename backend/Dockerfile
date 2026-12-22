FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
# config.py reads Path(__file__).parents[2] / "VERSION", which is / in this layout.
COPY --from=repo VERSION /VERSION

RUN useradd -m appuser && chown -R appuser /app
USER appuser

EXPOSE 8010
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8010}"]
