# The React dashboard, built by docker-compose.yml.
#
# Stage 1 builds the static files with Vite. Stage 2 serves them with nginx,
# which also passes /api/... on to the backend container, so the browser
# talks to ONE address and the backend needs no CORS settings.
FROM node:22-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html vite.config.js ./
COPY src ./src
RUN npm run build

# nginx-unprivileged runs as a normal user and listens on 8080.
FROM nginxinc/nginx-unprivileged:alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
EXPOSE 8080
