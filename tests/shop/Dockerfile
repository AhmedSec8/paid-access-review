FROM python:3.12-slim
COPY site /site
COPY app.py /app.py
ENV PYTHONPATH=/site PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/app.py"]
