FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py providers.py ./
COPY data/ ./data/
COPY seeders/build_db.py ./seeders/
# The search index is built here, from the snapshot, so no binary file is ever pushed.
RUN python seeders/build_db.py

EXPOSE 7860

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7860"]
