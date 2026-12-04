FROM python:3.12-slim
WORKDIR /app
# pg_dump : « Sauvegarder maintenant » (routers/system.py) l'appelle sur la base
# Postgres du NAS ; sans lui toute sauvegarde échouait (« No such file or
# directory: 'pg_dump' »). Le client Debian (17 sous trixie) lit un serveur 16.
# git + openssh-client : la banque des sujets (/data/banque) pousse dans son dépôt
# privé avec une clé de déploiement (services/sujets/bank.py, DEPLOIEMENT_NAS.md §13).
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client curl ca-certificates git openssh-client \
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
# Tectonic (TeX autonome) : figures TikZ de l'assistant Sujets, compilées sur le NAS
# (services.tikzfig).
ARG TECTONIC_VERSION=0.17.0
ENV TECTONIC_CACHE_DIR=/opt/tectonic-cache
RUN arch=$([ "$TARGETARCH" = "arm64" ] && echo aarch64 || echo x86_64) \
    && curl -fsSL "https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%40${TECTONIC_VERSION}/tectonic-${TECTONIC_VERSION}-${arch}-unknown-linux-musl.tar.gz" \
       | tar xz -C /usr/local/bin \
    && tectonic --version
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Paquets TeX de la charte préchargés dans l'image, APRÈS les dépendances Python :
# changer une police ou une image d'app/assets ne refait que ce préchargement.
COPY app/assets ./app/assets
COPY app/services/tikz_warm.py /tmp/tikz_warm.py
RUN python /tmp/tikz_warm.py /usr/local/bin/tectonic /app/app/assets && rm /tmp/tikz_warm.py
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
    MATHPRINT_TIKZ_DIR=/data/tikz \
    CODEX_HOME=/data/codex
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
