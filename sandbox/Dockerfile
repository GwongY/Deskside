FROM python:3.12-slim

WORKDIR /app
COPY secretary ./secretary
COPY sandbox ./sandbox

RUN pip install --no-cache-dir fastapi uvicorn "pydantic>=2.7.0"

EXPOSE 8080
CMD ["uvicorn", "sandbox.app:app", "--host", "0.0.0.0", "--port", "8080"]
