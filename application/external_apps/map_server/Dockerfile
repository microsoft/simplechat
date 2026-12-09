# Dockerfile (map server)
# Build from the repository root: docker build -f application/external_apps/map_server/Dockerfile .
# The base images match application/single_app/Dockerfile, pinned by digest.
ARG UID=65532
ARG GID=65532

FROM mcr.microsoft.com/azurelinux/base/python:3.12.16-1-azl3.0.20261028@sha256:71a1f5a1821f4c56e45aff52e792ed6c0500631e201cfc140c4c9d22886b29f9 AS builder

ARG UID
ARG GID

COPY docker-customization/pip.conf /etc/pip.conf
COPY docker-customization/custom-ca-certificates/ /etc/pki/ca-trust/source/anchors
RUN update-ca-trust enable \
    && update-ca-trust extract

ENV PYTHONUNBUFFERED=1

RUN set -eux; \
    echo "nonroot:x:${GID}:" >> /etc/group; \
    echo "nonroot:x:${UID}:${GID}:nonroot:/home/nonroot:/bin/bash" >> /etc/passwd; \
    mkdir -p /home/nonroot /app; \
    chown ${UID}:${GID} /home/nonroot /app; \
    chmod 744 /app

WORKDIR /app
COPY application/external_apps/map_server/requirements.txt /tmp/requirements.txt
RUN python3 -m pip install --no-cache-dir -r /tmp/requirements.txt

FROM mcr.microsoft.com/azurelinux/distroless/python:3.12.16-1-azl3.0.20261028@sha256:10bcfa3c563fd05f9b11495551bd36bfe919b4a2f32b68388e1c393bbeea64ac

ARG UID
ARG GID

COPY --from=builder /etc/pki /etc/pki
COPY --from=builder /etc/ssl/certs /etc/ssl/certs
COPY --from=builder /home/nonroot /home/nonroot
COPY --from=builder /etc/passwd /etc/passwd
COPY --from=builder /etc/group /etc/group
COPY --from=builder /usr/lib/python3.12 /usr/lib/python3.12

USER ${UID}:${GID}

COPY --from=builder --chown=${UID}:${GID} /app /app

ENV HOME=/home/nonroot \
    PYTHONIOENCODING=utf-8 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt \
    SSL_CERT_DIR=/etc/ssl/certs \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-bundle.crt

WORKDIR /app
COPY --chown=${UID}:${GID} application/external_apps/map_server/mapserver ./mapserver

EXPOSE 8080
ENTRYPOINT ["python3", "-m", "uvicorn", "mapserver.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--no-server-header"]
