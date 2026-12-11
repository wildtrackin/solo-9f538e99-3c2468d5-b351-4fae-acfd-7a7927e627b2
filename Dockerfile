# 1-Wire Search ROM 联调台 image: Python stdlib web console +
# Icarus Verilog (RTL simulation) + Yosys (synthesis).
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OW_HOST=0.0.0.0 \
    OW_PORT=8080 \
    OW_RUN_DIR=/app/build/web_runs

# Standard-speed timing RTL needs iverilog/vvp; synthesis evidence needs yosys.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        iverilog \
        yosys \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && iverilog -V | head -1 \
    && yosys -V | head -1

WORKDIR /app

# Deliverable sources, testbench, golden model, verification scripts and the
# web console.  (build/ verification evidence is copied too; the compose file
# bind-mounts ./build over /app/build so run artifacts persist on the host.)
COPY rtl/ /app/rtl/
COPY sim/ /app/sim/
COPY scripts/ /app/scripts/
COPY web/ /app/web/
COPY synth/ /app/synth/
COPY configs/ /app/configs/
COPY README.md /app/README.md
COPY requirements.txt /app/requirements.txt

RUN mkdir -p /app/build/web_runs /app/build/synth

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=5).status==200 else 1)"

CMD ["python3", "web/server.py"]
