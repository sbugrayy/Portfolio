FROM node:22-alpine AS build
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ .
# Site içeriğinin tek kaynağı; build-content.mjs bunu ../backend/data altında arar
COPY backend/data/knowledge.json /backend/data/knowledge.json
# API aynı adresin altında: nginx /api isteklerini klon servisine iletir
ENV VITE_API_URL=/api
RUN npm run build

FROM nginx:1.29-alpine
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
