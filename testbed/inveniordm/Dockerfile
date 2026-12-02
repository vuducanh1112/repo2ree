FROM python:3.12.12-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends libcairo2 libpango-1.0-0 libpangoft2-1.0-0 libmagic1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /opt/inveniordm/requirements.txt
RUN pip install --no-cache-dir --no-deps -r /opt/inveniordm/requirements.txt
COPY invenio.cfg /usr/local/var/instance/invenio.cfg
COPY setup.sh /opt/inveniordm/setup.sh
