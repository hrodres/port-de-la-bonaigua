FROM python:3.13-slim

# tzdata: ZoneInfo("Europe/Madrid") en serve.py lo necesita en slim.
# Pillow: opcional en serve.py (solo comprime la foto de cámara);
# sin él el código reenvía la imagen tal cual.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir "Pillow>=10,<13"

WORKDIR /app
COPY serve.py ./serve.py

ENV PORT=8100 \
    BIND=0.0.0.0 \
    BONAIGUA_TZ=Europe/Madrid \
    PYTHONUNBUFFERED=1

EXPOSE 8100
CMD ["python3", "serve.py"]
