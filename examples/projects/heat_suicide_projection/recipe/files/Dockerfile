FROM registry.codeocean.com/codeocean/py-r@sha256:405137d58b9589fc24d9374b9a0637a57cfd6020ab707db8d8f854a40def42d3

ARG DEBIAN_FRONTEND=noninteractive
ENV OPENBLAS_CORETYPE=Nehalem OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1

RUN R -s -e 'options(repos = c(CRAN = "https://packagemanager.posit.co/cran/__linux__/jammy/2026-05-04")); \
      install.packages(c("dplyr", "tidyr", "MASS", "ggplot2", "tsModel", "dlnm", "gnm", "splines", "mixmeta", \
        "mvmeta", "purrr", "reshape2", "gridExtra", "cowplot"))' \
    && R -s -e 'install.packages("plm", repos = "https://packagemanager.posit.co/cran/__linux__/jammy/2026-05-04")' \
    && R -s -e 'options(repos = c(CRAN = "https://packagemanager.posit.co/cran/__linux__/jammy/2026-05-04")); \
      remotes::install_github("thomasp85/patchwork@6b1d88ce1da1c5cae3818d984edf80dc0bb3de8c", upgrade = "never")' \
    && R -s -e 'installed <- installed.packages()[, c("Package", "Version", "LibPath")]; \
      write.table(installed[order(installed[, "Package"]), ], "/opt/r-packages.tsv", sep = "\t", quote = FALSE, row.names = FALSE)'
