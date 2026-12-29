FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY schema.sql ai_summariser.py ingest_worker.py seed_demo.py app.py ./

EXPOSE 8501

CMD ["sh", "-c", "python seed_demo.py && streamlit run app.py --server.port=${PORT:-8501} --server.address=0.0.0.0 --server.headless=true"]
