# Gateway image: builds the React app (frontend/) and serves it with nginx, plus the API routes.
# Build from the project root:  docker compose build nginx

# Stage 1: build the React app (same as `npm ci` + `npm run build` on the laptop)
FROM node:20-alpine AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: nginx with the built files and our routes
FROM nginx:1.27-alpine
RUN rm -f /etc/nginx/conf.d/default.conf
COPY docker/nginx/proxy_headers.conf /etc/nginx/proxy_headers.conf
COPY docker/nginx/default.conf /etc/nginx/conf.d/financeflow.conf
COPY --from=frontend /src/dist /usr/share/nginx/html

EXPOSE 80
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/health || exit 1
