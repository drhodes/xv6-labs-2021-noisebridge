FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    build-essential \
    gdb-multiarch \
    qemu-system-misc \
    gcc-riscv64-linux-gnu \
    binutils-riscv64-linux-gnu \
    python3 \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Create unprivileged user for running make grade
RUN useradd -m -s /bin/bash grader \
    && mkdir -p /opt/graders /opt/handin /data \
    && chown -R grader:grader /data /opt/handin

COPY graders/ /opt/graders/
COPY grader/server.py /opt/handin/server.py

WORKDIR /opt/handin
USER grader

ENV HANDIN_PORT=8090
ENV HANDIN_DB=/data/handin.sqlite3
ENV GRADERS_DIR=/opt/graders
ENV GRADE_TIMEOUT=120

EXPOSE 8090
CMD ["python3", "/opt/handin/server.py"]
