# The serverless traffic publisher for Cloud Run, see ../../cloud.py.
#
# The build context is the package directory, tools/python/traffic_server:
#   docker build -f tools/python/traffic_server/deploy/gcp/Dockerfile tools/python/traffic_server
# By tag until a digest is recorded: see "Pinning the base image" in ../gce/README.md, then FROM
# python:3.12-slim@sha256:<digest>.
FROM python:3.12-slim

# Logs line by line as they are written, and no .pyc: the user below cannot write them anyway.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

RUN useradd --system --no-create-home --shell /usr/sbin/nologin traffic

WORKDIR /app
# The modules only: no tests, nothing of deploy/. The standard library is all they need.
COPY *.py /app/traffic_server/

USER traffic
# Cloud Run sets PORT; the buckets come as TRAFFIC_PUBLIC_BUCKET and TRAFFIC_PRIVATE_BUCKET.
CMD ["python3", "-m", "traffic_server", "serve"]
