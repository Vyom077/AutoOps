---
title: Storefront 502 Bad Gateway after nginx config change pointed at the wrong upstream port
project: demo-target
service: web
category: config
tags: [nginx, 502, bad-gateway, upstream, proxy_pass, config, reverse-proxy]
---

# Storefront 502 Bad Gateway after nginx config change pointed at the wrong upstream port

## Symptoms
- Users saw `502 Bad Gateway` on every `/api/*` request; static pages loaded.
- nginx error log: `connect() failed (111: Connection refused) while connecting to upstream,
  upstream: "http://172.20.0.5:8080/products"`.
- The api itself was healthy and reachable on port 8000 from other containers.

## Root cause
A config cleanup changed `proxy_pass http://api:8000/;` to `http://api:8080/;` (the host-published
port of the web container) in `web/nginx.conf`. Inside the Docker network the api listens on 8000.

## Resolution
- Reverted the `proxy_pass` port and reloaded nginx (`nginx -s reload`); 502s stopped immediately.
- Added a smoke test that requests `/api/products` through nginx after every deploy.

## Lessons
- 502 from nginx while the upstream is healthy = proxy config (host/port/path), not an app bug.
- Container-to-container traffic uses the container port, never the host-published port.
