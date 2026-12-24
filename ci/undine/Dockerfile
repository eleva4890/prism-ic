# Build with an empty context. No runner registration, credentials, PDK, projects or output disks here.
FROM ubuntu@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS noble
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get -o Acquire::Retries=2 update

FROM noble AS qemu
RUN apt-get install -y --no-install-recommends qemu-system-x86 qemu-utils

FROM noble AS proxy
RUN apt-get install -y --no-install-recommends squid

FROM noble AS guest
RUN apt-get install -y --no-install-recommends \
    linux-image-6.8.0-155-generic=6.8.0-155.155 initramfs-tools busybox-static \
    python3.12 python3.12-venv git klayout xschem=3.4.4-1 ca-certificates \
    libicu74 libssl3t64 liblttng-ust1t64 libkrb5-3 zlib1g libcurl4t64 libunwind8 \
    libx11-6 libxrender1 libxt6t64 libxft2 libxext6 libxinerama1 libxpm4 libxrandr2 \
    libxmu6 libgl1 libglu1-mesa libfontconfig1 iproute2 iputils-ping nftables \
    && test -s /boot/vmlinuz
