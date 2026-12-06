FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY yumareplay ./yumareplay
RUN pip install --no-cache-dir ".[web]"
COPY static ./static
COPY data/epochs ./data/epochs
COPY data/history ./data/history
COPY data/bonds ./data/bonds
COPY data/clipping_scan.json ./data/clipping_scan.json
COPY numbers.json ./
EXPOSE 8080
CMD ["uvicorn", "yumareplay.web:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
