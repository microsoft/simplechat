# Create nonroot user/group with a stable UID/GID (choose values consistent with your org)
ARG UID=65532
ARG GID=65532
ARG INSTALL_PLAYWRIGHT_CHROMIUM=true
ARG INSTALL_AUDIO_FFMPEG=true
# Origin of the Flask API for the V2 SPA. Left empty for the default deployment, where
# Flask serves the SPA from the same App Service and every request is same-origin. Set
# only when the SPA is deployed to its own App Service, which also requires
# V2_UI_ALLOWED_ORIGIN on the Flask app so it emits CORS headers and trusts the origin.
ARG V2_UI_API_BASE=""

# ---------------------------------------------------------------------------
# V2 React UI build stage
#
# Compiles application/v2_ui into a static bundle. Kept in its own stage so Node and
# node_modules never reach the runtime image, and so a clean checkout produces the same
# bundle as a developer running `npm run build` locally.
#
# Uses the Azure Linux Node image to stay consistent with the Python stages below and to
# avoid introducing a Docker Hub dependency, which matters for sovereign-cloud builds.
# ---------------------------------------------------------------------------
FROM mcr.microsoft.com/azurelinux/base/nodejs:24.22.3-1-azl3.0.20261116@sha256:1c87a74ac10b0ad7711bcc862fa6a2b13e6a4db96d3a026dbb7fcf8486d57ba3 AS v2uibuilder

ARG V2_UI_API_BASE
ENV VITE_API_BASE=${V2_UI_API_BASE}

WORKDIR /v2_ui

# Manifests are copied first so the dependency layer is only rebuilt when they change.
COPY application/v2_ui/package.json application/v2_ui/package-lock.json* ./
RUN npm ci --no-audit --no-fund

COPY application/v2_ui/ ./

# Vite is configured to emit into ../single_app/static/v2, so the build output lands at
# /single_app/static/v2 relative to this stage's working directory.
RUN npm run build

FROM rust:1.99.1-bookworm@sha256:e6f2cff35d0f309acf8433b4f05878ed77092602c5065cc81801177da0bb3a9c AS onenote-builder

COPY docker-customization/custom-ca-certificates/ /usr/local/share/ca-certificates/
RUN update-ca-certificates
WORKDIR /build
COPY application/single_app/native/onenote_extractor/ ./
COPY LICENSE /onenote-source/wrapper/LICENSE
RUN cargo build --release --locked \
    && mkdir -p /onenote-source/wrapper/.cargo \
    && cargo vendor --locked --versioned-dirs /onenote-source/dependencies > /onenote-source/vendor-config.toml \
    && sed 's|directory = "/onenote-source/dependencies"|directory = "../dependencies"|' /onenote-source/vendor-config.toml > /onenote-source/wrapper/.cargo/config.toml \
    && rm /onenote-source/vendor-config.toml \
    && cp Cargo.toml Cargo.lock /onenote-source/wrapper/ \
    && cp -R src /onenote-source/wrapper/

FROM mcr.microsoft.com/azurelinux/base/python:3.12.16-1-azl3.0.20261028@sha256:71a1f5a1821f4c56e45aff52e792ed6c0500631e201cfc140c4c9d22886b29f9 AS builder

ARG UID
ARG GID
ARG INSTALL_PLAYWRIGHT_CHROMIUM
ARG INSTALL_AUDIO_FFMPEG

# Copy pip.conf into the image for pip configuration
COPY docker-customization/pip.conf /etc/pip.conf
COPY docker-customization/requirements-build.lock.txt /build-assets/requirements-build.lock.txt
COPY docker-customization/install_locked_rpms.py docker-customization/azurelinux-packages.lock.json /build-assets/
ENV PIP_BUILD_CONSTRAINT=/build-assets/requirements-build.lock.txt

# CA
# copy certs to /etc/pki/ca-trust/source/anchors
COPY docker-customization/custom-ca-certificates/ /etc/pki/ca-trust/source/anchors
RUN update-ca-trust enable \
    && update-ca-trust extract

ENV PYTHONUNBUFFERED=1
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

ENV ACCEPT_EULA=Y

RUN set -eux; \
    python3 /build-assets/install_locked_rpms.py --profile common; \
    driver_lib="$(find /opt/microsoft/msodbcsql18/lib64 -name 'libmsodbcsql-*.so*' | sort | tail -n 1)"; \
    test -n "${driver_lib}"; \
    printf '[ODBC Driver 18 for SQL Server]\nDescription=Microsoft ODBC Driver 18 for SQL Server\nDriver=%s\nUsageCount=1\n' "${driver_lib}" > /etc/odbcinst.ini; \
    mkdir -p /odbc-runtime/usr/lib; \
    for lib in /usr/lib64/libodbc* /usr/lib/libodbc* /usr/lib64/libltdl* /usr/lib/libltdl*; do \
        if [ -e "${lib}" ]; then cp -a "${lib}" /odbc-runtime/usr/lib/; fi; \
    done; \
    find /odbc-runtime/usr/lib -maxdepth 1 -name 'libodbc*' | grep -q .; \
    find /odbc-runtime/usr/lib -maxdepth 1 -name 'libltdl*' | grep -q .; \
    tdnf clean all; \
    rm -rf /var/cache/tdnf

RUN set -eux; \
    mkdir -p /playwright-runtime; \
    case "$(printf '%s' "${INSTALL_PLAYWRIGHT_CHROMIUM}" | tr '[:upper:]' '[:lower:]')" in \
        true|1|yes|on) \
            python3 /build-assets/install_locked_rpms.py --profile chromium; \
            fc-cache -f; \
            ;; \
        *) \
            echo "Skipping Chromium runtime package installation because INSTALL_PLAYWRIGHT_CHROMIUM=${INSTALL_PLAYWRIGHT_CHROMIUM}"; \
            ;; \
    esac; \
    tdnf clean all; \
    rm -rf /var/cache/tdnf

RUN set -eux; \
    echo "nonroot:x:${GID}:" >> /etc/group; \
    echo "nonroot:x:${UID}:${GID}:nonroot:/home/nonroot:/bin/bash" >> /etc/passwd; \
    mkdir -p /home/nonroot; \
    chown ${UID}:${GID} /home/nonroot; \
    mkdir -p /app; \
    chown ${UID}:${GID} /app; \
    chmod 744 /app

RUN mkdir -p /app/flask_session && chown -R ${UID}:${GID} /app/flask_session
RUN mkdir /sc-temp-files && chown -R ${UID}:${GID} /sc-temp-files
# Preserve the package-selected unixODBC driver registry path for the distroless runtime.
RUN set -eux; \
    driver_config_path="$(odbcinst -j | while IFS= read -r line; do case "$line" in DRIVERS*) printf '%s\n' "${line##*: }"; break ;; esac; done)"; \
    test -n "${driver_config_path}"; \
    case "${driver_config_path}" in \
        */odbcinst.ini) driver_config_file="${driver_config_path}" ;; \
        *) driver_config_file="${driver_config_path}/odbcinst.ini" ;; \
    esac; \
    driver_config_dir="${driver_config_file%/odbcinst.ini}"; \
    test -f "${driver_config_file}"; \
    mkdir -p /odbc-runtime/usr/lib /odbc-runtime/opt "/odbc-runtime${driver_config_dir}" /odbc-runtime/etc; \
    cp -a "${driver_config_file}" "/odbc-runtime${driver_config_dir}/"; \
    if [ "${driver_config_dir}" != "/etc" ]; then cp -a "${driver_config_file}" /odbc-runtime/etc/; fi; \
    cp -a /opt/microsoft /odbc-runtime/opt/; \
    for lib in /usr/lib64/libodbc.so* /usr/lib/libodbc.so* /usr/lib64/libodbcinst.so* /usr/lib/libodbcinst.so* /usr/lib64/libodbccr.so* /usr/lib/libodbccr.so* /usr/lib64/libltdl.so* /usr/lib/libltdl.so*; do \
        if [ -e "${lib}" ]; then cp -a "${lib}" /odbc-runtime/usr/lib/; fi; \
    done; \
    find /odbc-runtime/usr/lib -maxdepth 1 -name 'libodbc*' | grep -q .; \
    find /odbc-runtime/usr/lib -maxdepth 1 -name 'libltdl*' | grep -q .

WORKDIR /app

# Copy requirements and install them to system
COPY --chown=${UID}:${GID} application/single_app/requirements.txt application/single_app/requirements.lock.txt ./
# Keep the pinned build installer separate from RPM-managed Python packages.
RUN python3 -m pip install --no-cache-dir --target /build-assets/pip pip==26.0.1 \
    && PYTHONPATH=/build-assets/pip python3 -m pip install --no-cache-dir -r requirements.txt

RUN set -eux; \
    mkdir -p /audio-runtime/usr/bin; \
    case "$(printf '%s' "${INSTALL_AUDIO_FFMPEG}" | tr '[:upper:]' '[:lower:]')" in \
        true|1|yes|on) \
            python3 -c "import pathlib, shutil, ffmpeg_binaries as ffmpeg_bin; ffmpeg_bin.init(); target_dir = pathlib.Path('/audio-runtime/usr/bin'); shutil.copy2(ffmpeg_bin.FFMPEG_PATH, target_dir / 'ffmpeg'); shutil.copy2(ffmpeg_bin.FFPROBE_PATH, target_dir / 'ffprobe'); (target_dir / 'ffmpeg').chmod(0o755); (target_dir / 'ffprobe').chmod(0o755)"; \
            ;; \
        *) \
            echo "Skipping FFmpeg runtime package installation because INSTALL_AUDIO_FFMPEG=${INSTALL_AUDIO_FFMPEG}"; \
            ;; \
    esac

# The Node driver needs libatomic even when Chromium is omitted.
RUN set -eux; \
    mkdir -p /playwright-runtime/usr/lib; \
    for lib in /usr/lib64/libatomic.so* /usr/lib/libatomic.so*; do \
        if [ -e "${lib}" ]; then cp -a "${lib}" /playwright-runtime/usr/lib/; fi; \
    done; \
    find /playwright-runtime/usr/lib -maxdepth 1 -name 'libatomic.so*' | grep -q .; \
    tdnf clean all; \
    case "$(printf '%s' "${INSTALL_PLAYWRIGHT_CHROMIUM}" | tr '[:upper:]' '[:lower:]')" in \
        true|1|yes|on) \
            python3 -m playwright install chromium; \
            find /ms-playwright -name chrome_sandbox -exec chown root:root {} \; -exec chmod 4755 {} \;; \
            mkdir -p /playwright-runtime/ms-playwright /playwright-runtime/usr/lib /playwright-runtime/usr/share /playwright-runtime/etc; \
            cp -a /ms-playwright/. /playwright-runtime/ms-playwright/; \
            for lib in /usr/lib64/*.so* /usr/lib/*.so*; do \
                if [ -e "${lib}" ]; then cp -a "${lib}" /playwright-runtime/usr/lib/; fi; \
            done; \
            if [ -d /usr/share/fonts ]; then cp -a /usr/share/fonts /playwright-runtime/usr/share/; fi; \
            if [ -d /usr/share/fontconfig ]; then cp -a /usr/share/fontconfig /playwright-runtime/usr/share/; fi; \
            if [ -d /etc/fonts ]; then cp -a /etc/fonts /playwright-runtime/etc/; fi; \
            ;; \
        *) \
            echo "Skipping Playwright Chromium browser installation because INSTALL_PLAYWRIGHT_CHROMIUM=${INSTALL_PLAYWRIGHT_CHROMIUM}"; \
            ;; \
    esac

# Generate an executable with a Linux shebang, including in Windows build contexts.
COPY docker-customization/simplechat_playwright_node.py /build-assets/
RUN mkdir -p /playwright-launcher \
    && { printf '%s\n' '#!/usr/bin/python3 -I'; cat /build-assets/simplechat_playwright_node.py; } \
        > /playwright-launcher/simplechat-playwright-node \
    && chmod 0755 /playwright-launcher/simplechat-playwright-node

FROM mcr.microsoft.com/azurelinux/distroless/python:3.12.16-1-azl3.0.20261028@sha256:10bcfa3c563fd05f9b11495551bd36bfe919b4a2f32b68388e1c393bbeea64ac

ARG UID
ARG GID

# OneNote extractor notices and corresponding source, required when redistributing the image.
# Nothing may be copied under /app before the chowned copy from the builder below creates it,
# so the non-root runtime user owns its working directory.
COPY --from=onenote-builder /build/THIRD_PARTY_NOTICES.txt /usr/share/simplechat/onenote-extractor/THIRD_PARTY_NOTICES.txt
COPY --from=onenote-builder /build/licenses/ /usr/share/simplechat/onenote-extractor/licenses/
COPY --from=onenote-builder /onenote-source/ /usr/share/simplechat/onenote-extractor/source/

COPY --from=builder /etc/pki /etc/pki
COPY --from=builder /etc/ssl/certs /etc/ssl/certs
COPY --from=builder /home/nonroot /home/nonroot
COPY --from=builder /etc/passwd /etc/passwd
COPY --from=builder /etc/group /etc/group
COPY --from=builder /usr/lib/python3.12 /usr/lib/python3.12
COPY --from=builder /odbc-runtime/ /
COPY --from=builder /playwright-runtime/ /
COPY --from=builder /playwright-launcher/simplechat-playwright-node /usr/local/bin/simplechat-playwright-node
COPY --from=builder /audio-runtime/ /

USER ${UID}:${GID}

COPY --from=builder --chown=${UID}:${GID} /app /app
COPY --from=builder --chown=${UID}:${GID} /sc-temp-files /sc-temp-files

ENV HOME=/home/nonroot \
    LD_LIBRARY_PATH="/usr/lib64:/opt/microsoft/msodbcsql18/lib64" \
    PATH="/usr/bin:/home/nonroot/.local/bin:$PATH" \
    PYTHONIOENCODING=utf-8 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    LD_LIBRARY_PATH=/usr/lib64:/opt/microsoft/msodbcsql18/lib64 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PLAYWRIGHT_NODEJS_PATH=/usr/local/bin/simplechat-playwright-node \
    SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt \
    SSL_CERT_DIR=/etc/ssl/certs \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-bundle.crt
    
WORKDIR /app

# Copy application code and set ownership
COPY --chown=${UID}:${GID} application/single_app ./

# The compiled V2 SPA is copied after the application code so it is not clobbered by the
# copy above. static/v2 is gitignored, so it is absent from the build context and only
# ever arrives from the v2uibuilder stage.
COPY --from=v2uibuilder --chown=${UID}:${GID} /single_app/static/v2 ./static/v2

# The native OneNote extractor is copied after /app already exists with runtime-user
# ownership. The binary itself stays root-owned: the app user can run it but not replace it.
COPY --from=onenote-builder /build/target/release/simplechat-onenote-extractor /app/native/onenote_extractor/bin/simplechat-onenote-extractor

# Expose port
EXPOSE 5000

ENTRYPOINT ["python3", "-m", "gunicorn", "-c", "/app/gunicorn.conf.py", "app:app"]
