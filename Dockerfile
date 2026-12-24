FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m botuser && mkdir -p /app/data && chown -R botuser /app
USER botuser
VOLUME ["/app/data"]
HEALTHCHECK --interval=60s --timeout=10s CMD python -c "import app.bot" || exit 1
CMD ["python", "main.py"]
