# Base image dikunci per digest: build dapat direproduksi persis.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Salin hanya yang dibutuhkan runtime — bukan seluruh konteks build.
COPY app ./app
COPY main.py .
# Kode read-only untuk user runtime; hanya /app/data yang bisa ditulis.
RUN useradd -m -u 1000 botuser \
 && mkdir -p /app/data \
 && chown -R botuser:botuser /app/data \
 && chmod 700 /app/data \
 && chmod -R a-w /app/app /app/main.py
USER botuser
VOLUME ["/app/data"]
# Sehat = heartbeat cleanup loop segar (<120 detik), bukan sekadar import.
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s \
  CMD python -m app.healthcheck || exit 1
CMD ["python", "main.py"]
