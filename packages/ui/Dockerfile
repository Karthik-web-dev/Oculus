FROM node:22-alpine AS build
WORKDIR /workspace
RUN corepack enable
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY packages/ui/package.json packages/ui/package.json
RUN pnpm install --frozen-lockfile --filter @oculus/ui...
COPY fixtures fixtures
COPY packages/ui packages/ui
RUN pnpm --filter @oculus/ui build

FROM nginx:alpine
COPY packages/ui/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /workspace/packages/ui/dist /usr/share/nginx/html
EXPOSE 80
