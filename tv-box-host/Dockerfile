FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    REMOTEPLUS_BRIDGE_MODE=1

WORKDIR /app

# Install lightweight server/PWA/TLS dependencies inside Docker
COPY requirements-docker.txt .
RUN pip install --no-cache-dir -r requirements-docker.txt

# Copy server code and web remote assets
COPY main.py server.py bridge_hub.py tls_helper.py discovery.py input_controller.py audio_receiver.py ./
COPY web_remote/ ./web_remote/

# Persistent data dir for apps.json & generated local TLS certificates
RUN mkdir -p /app/data /app/.certs

EXPOSE 8765 8443

CMD ["python", "main.py", "--bridge-mode", "--no-wizard", "--no-qr"]
