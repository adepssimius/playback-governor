# The small image. It has every action except ceph-scrub, which needs the
# ceph command: use Dockerfile.ceph for that.
FROM python:3.13-alpine

WORKDIR /src
COPY pyproject.toml README.md ./
COPY playback_governor ./playback_governor
RUN pip install --no-cache-dir . && rm -rf /src

# The default state file is /state/state.json. Mount a volume there.
RUN mkdir /state && chown 65534:65534 /state
USER 65534:65534
WORKDIR /
ENV PYTHONUNBUFFERED=1
EXPOSE 9090
ENTRYPOINT ["playback-governor"]
