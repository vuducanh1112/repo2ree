FROM rocker/r-ver:4.4.3@sha256:3dae5d2eeddf74f10e0a81fb6b7ae350295e288000304f438b844b2c1e00fe2c

ADD --checksum=sha256:6b83c1c9b6f2ce6454798b42260bd2ee184551d74debe817b8aaf28b09ac22d0 \
    https://github.com/quarto-dev/quarto-cli/releases/download/v1.8.24/quarto-1.8.24-linux-amd64.tar.gz /tmp/quarto.tar.gz
RUN mkdir /opt/quarto \
    && tar -xzf /tmp/quarto.tar.gz -C /opt/quarto --strip-components=1 \
    && rm /tmp/quarto.tar.gz \
    && ln -s /opt/quarto/bin/quarto /usr/local/bin/quarto

# The system libraries the lock's packages link against, as renv::sysreqs() names them for Ubuntu 24.04,
# from Ubuntu's archive as it is when the image is built: a later build may get newer versions of them.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        cmake gdal-bin libcurl4-openssl-dev libfontconfig1-dev libfreetype6-dev libgdal-dev libgsl0-dev \
        libicu-dev libnode-dev libssl-dev libx11-dev libxml2-dev make pandoc zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

ENV RENV_ACTIVATE_PROJECT=FALSE
COPY renv.lock /opt/renv.lock
RUN R -s -e 'install.packages("renv", repos = "https://packagemanager.posit.co/cran/2025-09-27")' \
    && R -s -e 'renv::restore(lockfile = "/opt/renv.lock", library = .Library.site[1], prompt = FALSE)'
