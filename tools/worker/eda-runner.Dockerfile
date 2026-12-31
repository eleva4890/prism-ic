# Build via tools/worker/build-eda-runner.sh from a verified prism.toolchain-lock/v1 JSON.
# No credentials, signing keys, ledgers, or persistent runner registrations enter this image.
FROM ubuntu@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS noble
ARG DEBIAN_FRONTEND=noninteractive
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
RUN apt-get -o Acquire::Retries=2 update

FROM noble AS proxy
RUN apt-get install -y --no-install-recommends squid \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*
CMD ["/usr/sbin/squid", "-N", "-f", "/squid.conf"]

FROM noble AS eda-runner
RUN apt-get install -y --no-install-recommends \
    python3.12 python3.12-venv git gh bubblewrap ca-certificates curl zstd xz-utils bzip2 jq \
    libicu74 libssl3t64 liblttng-ust1t64 libkrb5-3 zlib1g libcurl4t64 libunwind8 \
    && groupadd --gid 1100 runner \
    && useradd --uid 1100 --gid 1100 --create-home --home-dir /home/runner --shell /bin/bash runner \
    && useradd --system --no-create-home --shell /usr/sbin/nologin prism-worker \
    && mkdir -p /opt/prism-tools /opt/prism-pdk /opt/prism-runner /opt/prism-python

COPY toolchain.lock.json /tmp/prism-build/toolchain.lock.json
COPY provision-toolchain.sh /tmp/prism-build/provision-toolchain.sh
COPY wheels /tmp/prism-build/wheels
COPY runner.tar.gz /tmp/prism-build/runner.tar.gz

RUN echo "54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f  /tmp/prism-build/runner.tar.gz" | sha256sum -c - \
    && bash /tmp/prism-build/provision-toolchain.sh \
        --lock /tmp/prism-build/toolchain.lock.json \
        --worker-user runner \
        --tools-base /opt/prism-tools \
        --pdk-base /opt/prism-pdk \
        --stage-ci-wheels /tmp/prism-build/wheels \
        --install-deps \
    && /usr/bin/python3.12 -I -m venv /opt/prism-python \
    && printf '%s\n' 'PyYAML==6.0.5 --hash=sha256:16aa9de7f6e3f71936a4bd131b00fe968a35c5964ae7a2af6395c69686860426' > /tmp/prism-build/pyyaml-req.txt \
    && /opt/prism-python/bin/python -I -m pip --isolated install --no-index --find-links /opt/prism-tools/wheels \
        --no-deps --only-binary=:all: --require-hashes -r /tmp/prism-build/pyyaml-req.txt \
    && /opt/prism-python/bin/python -I -c 'import yaml' \
    && /usr/bin/gh --version >/dev/null \
    && chown -R root:root /opt/prism-python \
    && chmod -R a+rX,go-w /opt/prism-python \
    && tar -xzf /tmp/prism-build/runner.tar.gz --no-same-owner -C /opt/prism-runner \
    && test "$(/opt/prism-runner/bin/Runner.Listener --version)" = "2.339.1" \
    && chown -R root:root /opt/prism-runner \
    && chmod -R a+rX,go-w /opt/prism-runner \
    && rm -rf /tmp/prism-build /var/lib/apt/lists/* /tmp/*

RUN cat > /usr/local/bin/prism-eda-runner-entry <<'ENTRY'
#!/usr/bin/env bash
# Single-use disposable JIT runner entrypoint. Reads opaque config from stdin only.
set -euo pipefail
umask 077
[[ $(id -u) -eq 1100 ]]
IFS= read -r config
config=${config%$'\r'}
[[ $config =~ ^[A-Za-z0-9+/=]+$ && ${#config} -gt 0 && ${#config} -lt 100000 ]]
work_dir="$HOME/actions"
rm -rf "$work_dir"
mkdir -m 700 "$work_dir"
cp -a /opt/prism-runner/. "$work_dir/"
cd "$work_dir"
exec ./run.sh --jitconfig "$config"
ENTRY
RUN chmod 0755 /usr/local/bin/prism-eda-runner-entry

USER 1100:1100
ENV HOME=/home/runner PATH=/usr/local/bin:/usr/bin:/bin LC_ALL=C.UTF-8 PRISM_REQUIRE_RUNNER_LOCK=1
ENTRYPOINT ["/usr/local/bin/prism-eda-runner-entry"]
