FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    LAB_CAS_HOST=0.0.0.0 \
    LAB_CAS_PORT=8000 \
    LAB_CAS_DB_PATH=/app/data/reagent_vault.sqlite3 \
    LAB_CAS_POLICY_PATH=/app/configs/cas_lexicon_policy.json

WORKDIR /app

COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests
COPY docs ./docs
COPY README.md pyproject.toml requirements.txt ./

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["python3", "-m", "lab_cas_query.api"]
