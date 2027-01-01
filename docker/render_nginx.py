#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Render /tmp/nginx/nginx.conf from ICC_* environment variables (called by entrypoint.sh)."""
import ipaddress
import os
import re
from urllib.parse import urlparse

E = os.environ.get


def resolver():
    if E("ICC_RESOLVER"):
        return E("ICC_RESOLVER")
    try:
        for line in open("/etc/resolv.conf"):
            p = line.split()
            if len(p) >= 2 and p[0] == "nameserver":
                return f"[{p[1]}]" if ":" in p[1] else p[1]
    except OSError:
        pass
    return "127.0.0.11"


def origin(url):
    u = urlparse(url or "")
    return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else ""


def upstream(url):
    """-> (base url without trailing slash, host header) for a proxy_pass with variables"""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise SystemExit(f"invalid upstream URL: {url!r}")
    return url.rstrip("/"), u.netloc


metrics = E("ICC_METRICS_URL", "").strip()
docs = E("ICC_DOCS_URL", "").strip()
frames = " ".join(x for x in ["'self'", origin(E("ICC_GRAFANA_URL", ""))] + E("ICC_FRAME_SRC", "").split() if x)
def num(name, default):
    """port from env; ignores Docker/Kubernetes link variables such as ICC_PORT=tcp://10.0.0.1:80"""
    v = E(name, "")
    return int(v) if v.isdigit() else default


port = num("ICC_PORT", 8080)
sd_port = num("ICC_SD_PORT", 8081)
api = f"127.0.0.1:{num('ICC_API_PORT', 8090)}"

metrics_block = '    location /api/vm/ { default_type application/json; return 503 \'{"error":"no metrics backend configured (ICC_METRICS_URL)"}\'; }\n'
if metrics:
    base, host = upstream(metrics)
    auth = E("ICC_METRICS_AUTH_HEADER", "")
    metrics_block = f"""    # Prometheus-compatible metrics backend: read-only query API only
    location ~ ^/api/vm/(api/v1/(query|query_range|series|labels|label/[A-Za-z0-9_]+/values))$ {{
        limit_except GET {{ deny all; }}
        set $vm "{base}";
        proxy_pass $vm/$1$is_args$args;
        proxy_set_header Host "{host}";
        proxy_set_header Cookie "";
        proxy_set_header Authorization "{auth}";
        proxy_ssl_server_name on;
        proxy_read_timeout 30s;
    }}
    location /api/vm/ {{ return 403; }}
"""
docs_block = "    location /api/docs/ { return 404; }\n"
if docs:
    base, host = upstream(docs)
    docs_block = f"""    # MkDocs search index of the organisation's documentation (read-only)
    location = /api/docs/search/search_index.json {{
        limit_except GET {{ deny all; }}
        set $docs "{base}";
        proxy_pass $docs/search/search_index.json;
        proxy_set_header Host "{host}";
        proxy_set_header Cookie "";
        proxy_ssl_server_name on;
    }}
    location /api/docs/ {{ return 404; }}
"""

# SCEP for self-service onboarding (iPhone/iPad/Mac): public /scep/<provisioner> -> step-ca, verified with ICC's CA root
scep_block = ""
pki_url, scep_prov = E("ICC_PKI_URL", "").strip(), E("ICC_PKI_SCEP_PROVISIONER", "").strip()
if pki_url and scep_prov and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", scep_prov):
    base, host = upstream(pki_url)
    root = E("ICC_PKI_ROOT_FILE", "")
    verify = f"proxy_ssl_verify on;\n            proxy_ssl_trusted_certificate {root};\n            proxy_ssl_name {urlparse(pki_url).hostname};" if root else ""
    scep_block = f"""        location ~ ^/scep/{re.escape(scep_prov)}(/.*)?$ {{
            auth_request off;
            limit_except GET POST {{ deny all; }}
            set $ca "{base}";
            proxy_pass $ca/scep/{scep_prov}$1$is_args$args;
            proxy_set_header Host "{host}";
            proxy_set_header Cookie "";
            proxy_ssl_server_name on;
            {verify}
            client_max_body_size 64k;
        }}
"""

# nginx drops every inherited add_header in a location that has one of its own, so each location gets the full set
CSP = f"default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-src {frames}; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"


def headers(cache):
    return " ".join(f"add_header {k} {v} always;" for k, v in (
        ("Cache-Control", f'"{cache}"'), ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"),
        ("X-Frame-Options", "SAMEORIGIN"), ("Content-Security-Policy", f'"{CSP}"')))


# behind a reverse proxy / ingress every connection comes from the proxy: take the client's address from X-Forwarded-For,
# but only when the connection comes from a proxy we were told about (anyone else could write that header)
realip = ""
for net in E("ICC_TRUSTED_PROXIES", "").replace(",", " ").split():
    try:
        realip += f"        set_real_ip_from {ipaddress.ip_network(net, strict=False)};\n"
    except ValueError:
        raise SystemExit(f"ICC_TRUSTED_PROXIES: {net!r} is not an IP address or network")
if realip:
    realip += "        real_ip_header X-Forwarded-For;\n        real_ip_recursive on;\n"

conf = f"""# generated by /app/docker/render_nginx.py — do not edit
worker_processes 1;
pid /tmp/nginx/nginx.pid;
error_log /dev/stderr warn;
events {{ worker_connections 512; }}
http {{
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    access_log /dev/stdout;
    client_body_temp_path /tmp/nginx/body;
    proxy_temp_path /tmp/nginx/proxy;
    fastcgi_temp_path /tmp/nginx/fastcgi;
    uwsgi_temp_path /tmp/nginx/uwsgi;
    scgi_temp_path /tmp/nginx/scgi;
    sendfile on;
    server_tokens off;
    gzip on;
    gzip_types text/css application/javascript application/json image/svg+xml;
    resolver {resolver()} valid=30s ipv6=off;

    server {{
        listen {port};
        server_name _;
        root /app/web;

{realip}
        add_header X-Content-Type-Options nosniff always;
        add_header Referrer-Policy same-origin always;
        add_header X-Frame-Options SAMEORIGIN always;
        add_header Content-Security-Policy "{CSP}" always;

        # Everything needs a session (the API checks the icc_s cookie), except the login page and
        # its assets, fonts, the health check and /papi/ (which authenticates itself).
        auth_request /_auth;
        location = /_auth {{
            internal;
            proxy_pass http://{api}/papi/auth;
            proxy_pass_request_body off;
            proxy_set_header Content-Length "";
            proxy_set_header Cookie $http_cookie;
        }}

        # asks the API, so a hung API fails the health check (Kubernetes restarts the pod, Docker marks it unhealthy)
        location = /healthz {{
            auth_request off;
            access_log off;
            proxy_pass http://{api}/papi/livez;
            proxy_connect_timeout 2s;
            proxy_read_timeout 4s;
            proxy_set_header Cookie "";
        }}
        location ~ ^/(login\\.html|login\\.js|app\\.css|logo\\.svg|favicon\\.svg|favicon-32\\.png|apple-touch-icon\\.png)$ {{ auth_request off; {headers("no-cache")} }}
        location /fonts/ {{ auth_request off; {headers("public, max-age=604800")} }}
        # PKI: CA certificates and the CRL are public (written into every certificate as CDP / issuer URL)
        location ~ ^/pki/(root\\.crt|intermediate\\.crt|intermediate\\.crl)$ {{
            auth_request off;
            limit_except GET {{ deny all; }}
            proxy_pass http://{api}/papi/pki/public/$1;
            proxy_set_header Cookie "";
        }}
        # self-service onboarding (BYOD): public page; the one-time link token is checked by the API (/papi/onboard/*)
        location /onboard/ {{
            auth_request off;
            add_header Cache-Control "no-store" always;
            add_header Referrer-Policy no-referrer always;
            add_header X-Content-Type-Options nosniff always;
            add_header X-Frame-Options DENY always;
            add_header Content-Security-Policy "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'" always;
        }}
        location = /onboard {{ auth_request off; return 301 /onboard/$is_args$args; }}
{scep_block}
        location /icons/ {{ {headers("public, max-age=3600")} try_files $uri @repoicons; }}
        location @repoicons {{
            rewrite ^/icons/(.*)$ /papi/icons/$1 break;
            proxy_pass http://{api};
            proxy_set_header Cookie $http_cookie;
        }}
        location / {{
            error_page 401 = /login.html;
            try_files $uri $uri/ /index.html;
            {headers("no-cache")}
        }}

{metrics_block}
{docs_block}
        location /papi/sd/ {{ return 404; }}
        location /papi/ {{
            auth_request off;
            proxy_pass http://{api};
            proxy_http_version 1.1;
            proxy_set_header Connection "";
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto $http_x_forwarded_proto;
            proxy_buffering off;
            proxy_cache off;
            proxy_read_timeout 1h;
            client_max_body_size 2100k;   # docs pages; the API limits every other endpoint to 64 KiB
        }}
    }}

    # Internal listener: blackbox probe targets for the metrics backend (Prometheus http_sd format).
    # Do not expose this port outside the cluster / compose network.
    server {{
        listen {sd_port};
        server_name _;
        location = /sd/probes.json {{ proxy_pass http://{api}/papi/sd/probes; }}
        location = /sd/proxmox.json {{ proxy_pass http://{api}/papi/sd/proxmox; }}
        location = /sd/pki/intermediate.crl {{ proxy_pass http://{api}/papi/pki/public/intermediate.crl; }}
        location /sd/radius/ {{   # RADIUS agents: policy bundle, login events, server certificate (bearer token)
            client_max_body_size 2m;
            proxy_pass http://{api}/papi/sd/radius/;
        }}
        location = /healthz {{ default_type text/plain; return 200 "ok\\n"; }}
        location / {{ return 404; }}
    }}
}}
"""
os.makedirs("/tmp/nginx", exist_ok=True)
with open("/tmp/nginx/nginx.conf", "w") as f:
    f.write(re.sub(r"\n{3,}", "\n\n", conf))
print("nginx.conf rendered: metrics", metrics or "-", "| docs", docs or "-", "| frames", frames)
