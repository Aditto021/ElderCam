FROM python:3.14-slim-bookworm

ENV PYTHONUNBUFFERED=1
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir torch==2.15.0 torchvision==0.29.2 \
      --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt

COPY eldercam/ eldercam/
COPY web/ web/
RUN useradd --create-home --uid 10001 eldercam \
    && mkdir -p /app/data /app/models \
    && chown eldercam:eldercam /app/data /app/models

USER eldercam
VOLUME ["/app/data", "/app/models"]
EXPOSE 8000
CMD ["python", "-m", "eldercam", "serve"]
