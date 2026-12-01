FROM python:3.11-slim
WORKDIR /app
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY src ./src
COPY tests ./tests
COPY sample_data ./sample_data
COPY pyproject.toml ./pyproject.toml
EXPOSE 8000
ENTRYPOINT ["python3", "-m", "labclause.api", "--bind", "0.0.0.0"]
