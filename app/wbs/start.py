"""Starts the web app. As a Home Assistant add-on, first turns the add-on's options (and the MQTT broker the
Supervisor knows about) into UNSUB_* settings. Anywhere else, .env already set them and this changes nothing."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import ssl
from pathlib import Path

import requests

OPTIONS = Path("/data/options.json")
HA_CA = Path("/data/ha_ca.pem")     # the ha_ca_cert option, written out for requests (see ha_ca_env)
PEM_CERT = re.compile(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", re.S)
IMAGES = "/media/unsubscribird"     # clips and frames: in HA's media folder, out of the add-on's own backup
# CPU priority as an add-on (0 normal, 19 lowest). Home Assistant shares the computer and comes first: embedding,
# training and ffmpeg (which inherits it) only get the CPU it leaves free.
NICE = 15
MEMINFO = Path("/proc/meminfo")
MIN_MEMORY_GIB = 7
LOG = logging.getLogger("unsub.start")

# add-on option -> setting. Empty options are left out, so the defaults in config.py apply.
OPTION_ENV = {
    "site_name": "UNSUB_SITE_NAME",
    "admin_password": "UNSUB_ADMIN_PASSWORD",
    "host": "UNSUB_HOST",
    "public_url": "UNSUB_PUBLIC_URL",
    "allowed_hosts": "UNSUB_ALLOWED_HOSTS",
    "lmstudio_url": "UNSUB_LMSTUDIO_URL",
    "lmstudio_model": "UNSUB_LMSTUDIO_MODEL",
    "ha_url": "UNSUB_HA_URL",
    "bridge_topic": "UNSUB_BRIDGE_TOPIC",
    "ha_id": "UNSUB_HA_ID",
    "feeders": "UNSUB_FEEDERS",
    "portal_url": "UNSUB_PORTAL_URL",
    "portal_key": "UNSUB_PORTAL_KEY",
    "embed_threads": "UNSUB_EMBED_THREADS",
    "detect": "UNSUB_DETECT",
    "mqtt_host": "UNSUB_MQTT_HOST",
    "mqtt_port": "UNSUB_MQTT_PORT",
    "mqtt_user": "UNSUB_MQTT_USER",
    "mqtt_password": "UNSUB_MQTT_PASSWORD",
}
# add-on options that become a file rather than a setting (ha_ca_env)
FILE_OPTIONS = ("ha_ca_cert",)


def environment(options: dict, mqtt: dict) -> dict[str, str]:
    """The settings for an add-on with these options. mqtt is the Supervisor's broker; options override it."""
    env = {"UNSUB_INGRESS": "true", "UNSUB_DATA_DIR": "/data", "UNSUB_IMAGE_DIR": IMAGES,
           "UNSUB_HA_HOST": "homeassistant", "UNSUB_HA_URL": "http://homeassistant:8123",
           "UNSUB_HA_API_URL": "http://supervisor/core/api"}   # with the Supervisor token: reads the temperature sensor
    if mqtt:
        env |= {"UNSUB_MQTT_HOST": str(mqtt.get("host", "")), "UNSUB_MQTT_PORT": str(mqtt.get("port", 1883)),
                "UNSUB_MQTT_USER": str(mqtt.get("username", "")), "UNSUB_MQTT_PASSWORD": str(mqtt.get("password", ""))}
    for option, name in OPTION_ENV.items():
        value = options.get(option)
        if isinstance(value, bool):
            env[name] = "true" if value else "false"
        elif value not in (None, ""):
            env[name] = str(value)
    return env


def ha_ca_env(options: dict, path: Path = HA_CA) -> dict[str, str]:
    """The ha_ca_cert option (PEM text of the CA that signed Home Assistant's certificate) written to `path` for the
    clip downloads, as {"UNSUB_HA_CA_CERT": path}; {} when it is empty or holds no certificate. The options form is a
    one-line box, so a pasted PEM arrives with spaces for line breaks: each certificate is rebuilt from its base64.
    Anything that is not a certificate (a private key pasted by mistake) is never written or logged."""
    text = str(options.get("ha_ca_cert") or "")
    certs = []
    for body in PEM_CERT.findall(text):
        b64 = "".join(body.split())
        try:
            base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            certs = []
            break
        lines = "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))
        certs.append(f"-----BEGIN CERTIFICATE-----\n{lines}\n-----END CERTIFICATE-----\n")
    if certs:
        try:
            ssl.create_default_context(cadata="".join(certs))    # well-formed base64 isn't always a certificate
        except ssl.SSLError:
            certs = []
    if not certs:
        path.unlink(missing_ok=True)
        if text.strip():
            LOG.warning("ha_ca_cert holds no readable certificate (-----BEGIN CERTIFICATE----- ... -----END "
                        "CERTIFICATE-----); clips are fetched with the usual public CAs")
        return {}
    path.write_text("".join(certs))
    return {"UNSUB_HA_CA_CERT": str(path)}


def mqtt_service(token: str) -> dict:
    """The MQTT broker the Supervisor offers (the Mosquitto add-on), or {} without one."""
    try:
        r = requests.get("http://supervisor/services/mqtt", headers={"Authorization": f"Bearer {token}"}, timeout=10)
        return (r.json().get("data") or {}) if r.ok else {}
    except (requests.RequestException, ValueError):
        return {}


def low_memory(meminfo: str) -> str | None:
    """A warning when the computer has less memory than the models need alongside Home Assistant, else None.
    8 GB computers report about 7.6 GiB; in testing, a 4 GB one running Home Assistant ran out with
    this app at 1.6 GB."""
    m = re.search(r"^MemTotal:\s+(\d+) kB", meminfo, re.M)
    gib = int(m.group(1)) / 2**20 if m else None
    if gib is None or gib >= MIN_MEMORY_GIB:
        return None
    return (f"This computer has {gib:.1f} GiB of memory; un-subscribird needs 8 GB. BioCLIP 2 and OWL-ViT use "
            "1.5 GB or more on top of everything else, so the computer may slow to a crawl or run out of memory. "
            "Use a computer with 8 GB or more; with Docker, Home Assistant can stay where it is (see the README).")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        warning = low_memory(MEMINFO.read_text())
    except OSError:
        warning = None
    if warning:
        LOG.warning(warning)
    token = os.environ.get("SUPERVISOR_TOKEN")
    if token and OPTIONS.exists():
        mqtt = mqtt_service(token)
        LOG.info("Home Assistant add-on; MQTT broker %s", "from the Supervisor" if mqtt else "from the options")
        options = json.loads(OPTIONS.read_text())
        os.environ.update(environment(options, mqtt) | ha_ca_env(options))
        os.environ["UNSUB_HA_TOKEN"] = token     # homeassistant_api in config.yaml: read-only use, one sensor
        Path(IMAGES).mkdir(parents=True, exist_ok=True)
        os.nice(NICE)
    # --no-proxy-headers: the address a request comes from is the connection's, whatever X-Forwarded-For says.
    # The login limit and the Home Assistant sidebar check (main.from_ingress) go by it. Uvicorn would otherwise
    # believe that header from anything on this machine, such as a reverse proxy passing a visitor's own on.
    os.execvp("uvicorn", ["uvicorn", "wbs.main:app", "--host", "0.0.0.0", "--port", "8095", "--no-proxy-headers"])


if __name__ == "__main__":
    main()
