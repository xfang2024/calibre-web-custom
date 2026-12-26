# Custom Calibre-Web Automated image for i9
#
# Additions over the pinned upstream image (CWA v4.0.8):
#   1. Custom logo / branding admin page (/admin/branding) and announcement bar
#      (login page + pinned after login); files are stored persistently in
#      /config/custom (host: /mnt/d/calibre/config/custom).
#   2. Simultaneous local + LDAP login: the local password is tried first,
#      then LDAP (when login type "LDAP" is selected). Local accounts keep
#      working even if LDAP is unreachable.
#   3. Optional local account -> LDAP auto-provisioning (/admin/ldap-sync):
#      when enabled, successful local password logins create missing LDAP
#      accounts; manual batch sync creates all missing local accounts.
#      Existing LDAP accounts/passwords are never overwritten.
#   4. SQLite concurrency fix: per-thread CalibreDB/app-DB sessions on pooled,
#      per-connection ATTACH'ed SQLite connections (replaces StaticPool),
#      preventing the main/worker shared-connection deadlock (504 hangs).
#
# Base pinned to the exact image digest that was running on i9 before this
# customisation (crocodilestick/calibre-web-automated:latest = v4.0.8).
FROM crocodilestick/calibre-web-automated@sha256:5e00373854247750cc3e4479b492ae09293ff5e06ed10177f226634d97888679

COPY cps/ /app/calibre-web-automated/cps/

RUN chmod 644 /app/calibre-web-automated/cps/custom_branding.py \
              /app/calibre-web-automated/cps/custom_ldap_sync.py \
              /app/calibre-web-automated/cps/templates/cwa_branding.html \
              /app/calibre-web-automated/cps/templates/cwa_ldap_sync.html

# Bake the Calibre CLI symlinks normally provided at container start by
# DOCKER_MODS=linuxserver/mods:universal-calibre. The CWA image already bundles
# Calibre 9.1.0 in /app/calibre; the LSIO mod-init GitHub fetch can hang
# container startup when GitHub IPs are unreachable, so the mod is removed from
# docker-compose.yml and the /usr/bin symlinks are created here instead.
RUN for b in /app/calibre/*; do \
        name="$(basename "$b")"; \
        if [ -x "$b" ] && [ ! -d "$b" ]; then ln -sf "$b" "/usr/bin/$name"; fi; \
    done \
    && /usr/bin/ebook-convert --version

# Make any remaining container-startup curl calls resilient to unreachable
# GitHub IPs: fail fast on connect and retry.
RUN printf '%s\n' '#!/bin/sh' \
    'exec /usr/bin/curl -4 --connect-timeout 5 --retry 3 --retry-delay 1 --max-time 120 "$@"' \
    > /usr/local/bin/curl && chmod +x /usr/local/bin/curl
