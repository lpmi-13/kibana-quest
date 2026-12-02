# syntax=docker/dockerfile:1
# Build from services/storefront. The test stage is what `make service-tests` runs.
FROM node:26.13.0-alpine AS build
WORKDIR /src
COPY package.json package-lock.json tsconfig.json ./
RUN npm ci
COPY src ./src
RUN npm run build

FROM build AS test
RUN npm test

FROM node:26.13.0-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production
ARG BAD_RELEASE=0
ARG BAD_PATH=/checkout
ENV BAD_RELEASE=${BAD_RELEASE} BAD_PATH=${BAD_PATH}
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force
COPY --from=build /src/dist ./dist
RUN rm -f dist/*.test.js
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["node", "--max-old-space-size=48", "dist/server.js"]
