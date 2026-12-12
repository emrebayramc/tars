# TARS backend image. Build: docker build -t tars-backend .
# The base image comes from the ECR Public mirror of Docker Official Images,
# which has no anonymous pull rate limit. Pinned by digest; refresh with
#   docker buildx imagetools inspect public.ecr.aws/docker/library/python:3.12-slim
FROM public.ecr.aws/docker/library/python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    g++ \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY pyproject.toml ./
COPY infra/docker_requirements.py ./infra/docker_requirements.py

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Comma-separated optional dependency groups from pyproject.toml, or "all".
# `voice` is left out because it installs the proprietary-licensed Azure Speech
# SDK. Add it only if you need GenerateNarration, for example:
#   docker build --build-arg TARS_INSTALL_EXTRAS=vector,slack,otel,objective-blob,checkpoint-postgres,voice .
ARG TARS_INSTALL_EXTRAS=vector,slack,otel,objective-blob,checkpoint-postgres
RUN python infra/docker_requirements.py pyproject.toml "$TARS_INSTALL_EXTRAS" /tmp/tars-requirements.txt && \
    pip install --no-cache-dir -r /tmp/tars-requirements.txt

COPY infra/responses_dependencies_smoke.py ./infra/responses_dependencies_smoke.py
RUN python -I infra/responses_dependencies_smoke.py
RUN case ",$TARS_INSTALL_EXTRAS," in \
    *,slack,*|*,all,*) python -c "from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler" ;; \
    esac

COPY README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir --no-build-isolation --no-deps .

RUN pip show tree-sitter-language-pack && \
    pip show tree-sitter && \
    pip show grep-ast && \
    ls /opt/venv/lib/python3.12/site-packages/ | grep -E "^(tree_sitter|grep_ast)" && \
    python -c "import tree_sitter; import tree_sitter_language_pack; import grep_ast.tsl; print('builder smoke OK')"

FROM public.ecr.aws/docker/library/python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ripgrep \
    zsh \
    jq \
    openssh-client \
    ca-certificates \
    libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Headless turns run their tools inside this container. GitHub CLI lets the
# agent read pull requests instead of reviewing a possibly different local checkout.
RUN install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
       | tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null \
    && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
       > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

# Node.js LTS for JavaScript repositories the agent works on, from the official
# tarball checked against the SHA256 published in nodejs.org SHASUMS256.txt.
ARG TARGETARCH
ARG NODE_VERSION=26.15.0
RUN case "$TARGETARCH" in \
      amd64) node_arch=x64; node_sha256=a531f5c08156828506cb0db029ef0ed4c4411482a2961763bcb1408ff2dbc0c0 ;; \
      arm64) node_arch=arm64; node_sha256=7fee839b2ac4e5f1ed4cf56c2e484b317e9ca8e06b7829fa10ba465a98251e67 ;; \
      *) echo "unsupported architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && node_tarball="node-v${NODE_VERSION}-linux-${node_arch}.tar.gz" \
    && curl -fsSLo "/tmp/$node_tarball" "https://nodejs.org/dist/v${NODE_VERSION}/$node_tarball" \
    && echo "$node_sha256  /tmp/$node_tarball" | sha256sum -c - \
    && tar -xzf "/tmp/$node_tarball" -C /usr/local --strip-components=1 --no-same-owner \
       --exclude CHANGELOG.md --exclude LICENSE --exclude README.md \
    && rm "/tmp/$node_tarball"

COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TARS_UI_WORKING_DIR=/data/workspaces \
    TARS_TRANSCRIPTS_DIR=/data/transcripts

# Run as an unprivileged user; it owns only /data (and its home).
RUN useradd --create-home --uid 10001 --shell /usr/bin/zsh tars \
    && mkdir -p /data/workspaces /data/sessions /data/transcripts \
    && chown -R tars:tars /data
ENV TARS_UI_SESSIONS_DIR=/data/sessions

COPY infra/cloud-entrypoint.sh /usr/local/bin/tars-cloud-entrypoint
RUN chmod 0755 /usr/local/bin/tars-cloud-entrypoint

RUN echo "=== runtime venv inspection ===" && \
    ls /opt/venv/lib/python3.12/site-packages/ | grep -E "^(tree_sitter|grep_ast)" && \
    /opt/venv/bin/python -c "import sys; print('python:', sys.executable); print('sys.path:', sys.path)" && \
    /opt/venv/bin/python -c "import tree_sitter; import tree_sitter_language_pack; import grep_ast.tsl; print('runtime smoke OK')" && \
    rg --version >/dev/null && \
    zsh --version >/dev/null && \
    gh --version >/dev/null && \
    node --version >/dev/null

EXPOSE 8787

HEALTHCHECK --interval=10s --timeout=3s --start-period=30s --retries=3 \
    CMD curl -sf http://localhost:8787/api/health/ready || exit 1

STOPSIGNAL SIGTERM

USER 10001:10001
WORKDIR /data

ENTRYPOINT ["/usr/local/bin/tars-cloud-entrypoint"]
CMD ["uvicorn", "tars.server.server:app_factory", \
     "--host", "0.0.0.0", \
     "--port", "8787", \
     "--timeout-graceful-shutdown", "10"]
