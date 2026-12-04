FROM python:3.12-slim
WORKDIR /app
# pg_dump : « Sauvegarder maintenant » (routers/system.py) l'appelle sur la base
# Postgres du NAS ; sans lui toute sauvegarde échouait (« No such file or
# directory: 'pg_dump' »). Le client Debian (17 sous trixie) lit un serveur 16.
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client curl ca-certificates git \
    && rm -rf /var/lib/apt/lists/*
# Codex en ligne de commande (abonnement ChatGPT) : la correction, les appréciations
# et l'assistant Sujets tournent sur le NAS (services.cli_llm). La connexion
# (auth.json) vit dans /data/codex, hors de l'image : `codex login --device-auth`.
ARG CODEX_VERSION=0.174.0
ARG TARGETARCH
RUN arch=$([ "$TARGETARCH" = "arm64" ] && echo aarch64 || echo x86_64) \
    && curl -fsSL "https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-${arch}-unknown-linux-musl.tar.gz" \
       | tar xz -C /usr/local/bin \
    && mv "/usr/local/bin/codex-${arch}-unknown-linux-musl" /usr/local/bin/codex \
    && codex --version
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# La forge (agents/forge) : contrôles, goldfish et relecture de l'assistant Sujets.
# Contexte nommé de la CI (build-contexts: forge=./agents/forge) ; en local :
#   docker build --build-context forge=agents/forge backend
COPY --from=forge . /app/agents/forge
# traçabilité des mises à jour : sha + date injectés par la CI, affichés
# dans Paramètres → Système (routers/system.py)
ARG GIT_SHA=dev
ARG BUILD_TIME=
ENV MATHPRINT_BUILD_SHA=$GIT_SHA \
    MATHPRINT_BUILD_TIME=$BUILD_TIME \
    MATHPRINT_DATA_DIR=/data \
    MATHPRINT_FORGE_DIR=/app/agents/forge \
    CODEX_HOME=/data/codex
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
