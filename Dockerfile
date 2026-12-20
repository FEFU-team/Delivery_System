FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY delivery/ delivery/
COPY simulator/ simulator/
COPY alembic.ini .
COPY migrations/ migrations/
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "delivery.api:app", "--host", "0.0.0.0", "--port", "8000"]
