# syntax=docker/dockerfile:1
# Build from services/orders. The test stage is what `make service-tests` runs.
FROM golang:1.27.3-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o /orders .

FROM build AS test
RUN CGO_ENABLED=0 go vet ./... && CGO_ENABLED=0 go test ./...

# Alpine rather than scratch, so `kubectl exec` can look around during an incident.
FROM alpine:3.23 AS runtime
ARG BAD_RELEASE=0
ENV BAD_RELEASE=${BAD_RELEASE}
COPY --from=build /orders /usr/local/bin/orders
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["/usr/local/bin/orders"]
