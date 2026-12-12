# Test bench for powercut.py: state writers found on embedded Linux devices.
# Build: docker build -t crashlab prototypes/crashlint/lab
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        strace python3 f2fs-tools sqlite3 openssl ca-certificates \
        mosquitto mosquitto-clients rauc swupdate connman dnsmasq-base \
        chrony systemd dropbear-bin wpasupplicant \
    && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -y --no-install-recommends \
        libubootenv-tool grub-common nodejs npm curl procps \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g --no-fund --no-audit node-red@4 && npm cache clean --force
