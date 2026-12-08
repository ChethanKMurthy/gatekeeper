FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install "pytest==8.4.2" "coverage==7.10.7" \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sandbox \
    && rm -rf /root/.cache

# No package installs at run time: pip is removed from the final image.
RUN pip uninstall -y pip setuptools wheel || true

USER 10001:10001
WORKDIR /work
ENTRYPOINT ["python", "-m", "pytest"]
