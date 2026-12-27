# Built from the top of the repository (see compose.yaml): the fonts, colours and logo are the station's own files.
FROM python:3.15-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY portal/requirements.txt ./
RUN pip install -r requirements.txt && useradd --uid 10001 --no-create-home portal && install -d -o portal -g portal -m 700 /data
COPY portal/birdportal/ birdportal/
COPY app/wbs/static/kids.css app/wbs/static/species-ac.js birdportal/shared/
COPY app/wbs/static/fonts/ birdportal/shared/fonts/
COPY app/wbs/static/brand/ birdportal/shared/brand/
# Set for :edge images only; the version it completes is in birdportal/__init__.py
ARG PORTAL_BUILD=
ENV PORTAL_BUILD=$PORTAL_BUILD
USER portal
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
# No access log: who looked at what is nobody's business.
CMD ["uvicorn", "birdportal.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-server-header"]
