# The viewer (static production build) behind nginx, which also proxies /api and /admin to the API.
# Build context: the repository root (see deploy/compose.yaml and /.dockerignore).

FROM node:24-bookworm-slim AS build
WORKDIR /src/apps/viewer
COPY apps/viewer/package.json apps/viewer/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY apps/viewer/ ./
RUN npm run build

FROM nginx:stable-alpine
# Configuration only; certificates and Django's static files arrive as volumes at run time.
RUN rm -f /etc/nginx/conf.d/default.conf
COPY deploy/nginx/nginx.conf /etc/nginx/nginx.conf
COPY deploy/nginx/security-headers.conf /etc/nginx/security-headers.conf
COPY deploy/nginx/proxy.conf /etc/nginx/proxy.conf
COPY --from=build /src/apps/viewer/dist/ /usr/share/nginx/html/
EXPOSE 443
