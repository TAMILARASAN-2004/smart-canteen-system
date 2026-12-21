FROM python:3.12-slim
ENV TZ=Asia/Kolkata PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -r web && chown -R web static/images
USER web
EXPOSE 8000
CMD ["sh", "-c", "python init_db.py && exec gunicorn -w 2 -b 0.0.0.0:8000 app:app"]
