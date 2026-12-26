# Caddy with the Coraza web application firewall. The OWASP Core Rule Set (4.31) is built into the module.
# Every version is fixed: a new one arrives with an update of this file, never by itself.
FROM caddy:2.11.9-builder-alpine AS build
RUN xcaddy build v2.11.9 --with github.com/corazawaf/coraza-caddy/v2@v2.7.1 --output /caddy

FROM caddy:2.11.9-alpine
COPY --from=build /caddy /usr/bin/caddy
COPY behind-proxy.caddy own-https.caddy site.caddy /etc/caddy/
CMD ["caddy", "run", "--config", "/etc/caddy/behind-proxy.caddy", "--adapter", "caddyfile"]
