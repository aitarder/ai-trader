# Imagen del motor (python -m engine.live) para el servidor en la nube. La construye servidor/docker-compose.yml.
# Solo lleva el código: las claves llegan por variables de entorno y el estado vive en carpetas montadas.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Código + dependencias (datos, fuentes de velas e IBKR). Instalación "editable": el motor busca config/ y
# engine_state/ junto al código (/app), así que tiene que ejecutarse desde aquí y no desde site-packages.
COPY . .
RUN pip install -e ".[data,sources,ibkr]" \
    && chmod +x servidor/arrancar_motor.sh

ENTRYPOINT ["servidor/arrancar_motor.sh"]
