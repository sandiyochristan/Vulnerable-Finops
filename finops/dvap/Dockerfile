FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY upstream/ai-banking-platform/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY upstream/ai-banking-platform/app.py ./app.py
COPY upstream/ai-banking-platform/static ./static
USER 65534:65534
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
