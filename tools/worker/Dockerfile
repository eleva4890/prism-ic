FROM ubuntu@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
ARG WORKER_SHA
LABEL prism.worker=$WORKER_SHA
COPY node /usr/bin/node
COPY isolation.mjs worker.mjs /
USER 65532:65532
ENTRYPOINT ["/usr/bin/node", "--max-old-space-size=128", "--import", "/isolation.mjs", "/worker.mjs"]
