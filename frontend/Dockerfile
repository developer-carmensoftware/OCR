FROM node:22-slim AS builder

WORKDIR /app
COPY package*.json ./
RUN npm ci --legacy-peer-deps

COPY . .
# The build reads ../VERSION (vite.config.ts) and ../contracts/ (tsc), which is / in this layout.
COPY --from=repo VERSION /VERSION
COPY --from=repo contracts/ /contracts/
RUN npm run build

FROM nginx:alpine
COPY --from=builder /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
