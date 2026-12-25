# skcorpus runtime: Python plus fastapi, uvicorn, httpx and psycopg, nothing else.
# The app itself (app/skcorpus.py in this role) is not in the image: the
# deploy checks its sha256 and bind-mounts it read-only (README.md).
#
# The same base and package pins as the published skpayment runtime image,
# plus psycopg, so the published skpayment runtime image runs Qdrant-only
# skcorpus unchanged; that is the default until a dedicated tag is published.
# pgvector corpora need psycopg, so they need an image built from here.
# To publish one (amd64), then pin the dated tag by index digest in skc_default_image and in
# src/config/skcorpus/skcorpus.yml.j2:
#   docker build -t smilintux/skcorpus-runtime:py3.11-<yyyymmdd> image/
#   docker push smilintux/skcorpus-runtime:py3.11-<yyyymmdd>
FROM python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017
RUN apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps -r /tmp/requirements.txt && pip check && rm /tmp/requirements.txt \
 && pip uninstall -y setuptools wheel   # build-time only; nothing imports them at runtime
WORKDIR /
