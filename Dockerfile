FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 BUYER_MODE=cloud
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt && python -m pip check
COPY backend/ backend/
COPY frontend/ frontend/
COPY docs/materials/ docs/materials/
COPY tools/build_site.py tools/
CMD ["python", "-m", "backend"]
